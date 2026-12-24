"""Shared NextClose Season 1 prompt builder and strict continuous JSON validator."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Any

from arena.data_packet import canonical_json

PROMPT_VERSION = "s1-v2.2-nextclose"
REQUIRED_KEYS = frozenset({"mu_pct", "sigma_pct", "reason"})
MIN_MU_PCT = -25.0
MAX_MU_PCT = 25.0
MIN_SIGMA_PCT = 0.05
MAX_SIGMA_PCT = 15.0
MAX_REASON_LENGTH = 200


class PredictionValidationError(ValueError):
    """Raised when a model's response violates the strict NextClose JSON contract."""


def normal_cdf(x: float) -> float:
    """Standard normal cumulative distribution function Phi(x)."""
    return 0.5 * (1.0 + math.erf(float(x) / math.sqrt(2.0)))


def normal_pdf(x: float) -> float:
    """Standard normal probability density function phi(x)."""
    return math.exp(-0.5 * float(x) * float(x)) / math.sqrt(2.0 * math.pi)


def derive_directional_fields(mu_pct: float, sigma_pct: float) -> tuple[float, str]:
    """Derive implied_p_up = Phi(mu / sigma) and implied_direction from (mu_pct, sigma_pct)."""
    if sigma_pct <= 0:
        raise PredictionValidationError(f"sigma_pct must be > 0, got {sigma_pct!r}")
    p_up = round(normal_cdf(mu_pct / sigma_pct), 6)
    if mu_pct > 0:
        direction = "UP"
    elif mu_pct < 0:
        direction = "DOWN"
    else:
        direction = "FLAT"
    return p_up, direction


@dataclass(frozen=True)
class ModelPrediction:
    """Validated continuous probabilistic prediction returned by a model adapter."""

    mu_pct: float
    sigma_pct: float
    reason: str
    implied_p_up: float
    implied_direction: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "mu_pct": self.mu_pct,
            "sigma_pct": self.sigma_pct,
            "reason": self.reason,
            "implied_p_up": self.implied_p_up,
            "implied_direction": self.implied_direction,
        }


SYSTEM_PROMPT = (
    "You are participating in NextClose (Season 1), a blind pre-market daily prediction "
    "benchmark experiment (not financial advice). You have NO web search and NO "
    "external tools. Base your forecast solely on the frozen pre-market data packet "
    "provided by the user.\n\n"
    "Your goal is to minimize expected Continuous Ranked Probability Score (CRPS) "
    "for today's SPY return. The lowest mean CRPS across settled trading days wins. "
    "Closest-price wins and direction accuracy are secondary statistics only.\n\n"
    "Task: Forecast today's official Close-to-Close percentage change of SPY "
    "((close_today / close_yesterday - 1) * 100, split/dividend-adjusted close) "
    "as a Gaussian predictive distribution N(mu_pct, sigma_pct^2):\n"
    "- mu_pct: expected SPY Close-to-Close % change (e.g. +0.80 means +0.80%, -0.45 means -0.45%).\n"
    "- sigma_pct: symmetric +/-1-sigma (~68.3% confidence) interval half-width in % points, "
    "so there is roughly a 2/3 probability that today's actual SPY Close-to-Close % change lands "
    "inside [mu_pct - sigma_pct, mu_pct + sigma_pct]. Must satisfy 0.05 <= sigma_pct <= 15.0.\n"
    "CRPS scores the entire Gaussian distribution against the realized return. Choose "
    "mu_pct and sigma_pct together. A narrow forecast that misses by a lot and an "
    "unnecessarily wide forecast both incur penalties. Use the VIX 1-day implied move "
    "and recent realized volatility as anchors. Calibrate uncertainty to the evidence "
    "in the packet, including scheduled events and the length of the session.\n\n"
    "Output ONLY a single raw JSON object with NO markdown fences, NO extra keys, "
    "and NO surrounding text:\n"
    '{"mu_pct": <float>, "sigma_pct": <float>, '
    '"reason": "<one concise plain-English sentence, strictly <= 170 characters, referencing the packet data>"}'
)


def build_messages(packet: dict[str, Any]) -> list[dict[str, str]]:
    """Build the identical chat message list sent to all 4 models for a given packet."""
    payload = packet.get("payload")
    if not isinstance(payload, dict):
        raise ValueError("Packet is missing canonical 'payload' object")

    trade_date = payload["trade_date"]
    prior_close_date = payload["prior_close_date"]
    market_session = payload.get("market_session", "regular_1600_et")
    cutoff_et = payload.get("cutoff_et", f"{trade_date} 09:10 ET")
    cutoff_utc = payload.get("cutoff_utc", "")
    ticker = payload.get("ticker", "SPY")
    vix_1d = payload.get("vix_1d_implied_pct")
    vol_20d = payload.get("trailing_20d_vol_pct", payload.get("realized_vol_20d_pct"))
    packet_sha256 = packet.get("packet_sha256", "")
    frozen_json = canonical_json(payload)

    session_desc = (
        "half_day_1300_et (1:00 PM ET early close)"
        if market_session == "half_day_1300_et"
        else f"{market_session} (4:00 PM ET close)"
    )
    vix_line = (
        f"VIX 1-day implied ±1σ move: ±{float(vix_1d):.2f}% (VIX / √252)"
        if vix_1d is not None
        else "VIX 1-day implied ±1σ move: unavailable"
    )
    vol_line = (
        f"Trailing 20-day realized SPY volatility: ±{float(vol_20d):.2f}%"
        if vol_20d is not None
        else "Trailing 20-day realized SPY volatility: unavailable"
    )

    user_prompt = (
        f"Benchmark: NextClose Season 1 ({PROMPT_VERSION})\n"
        f"Ticker: {ticker}\n"
        f"Target session: {trade_date} ({session_desc})\n"
        f"Reference prior close date: {prior_close_date}\n"
        f"Pre-market freeze cutoff: {cutoff_et} ({cutoff_utc})\n"
        f"{vix_line}\n"
        f"{vol_line}\n"
        f"Packet SHA-256: {packet_sha256}\n\n"
        "Frozen Pre-Market Data Packet (canonical JSON):\n"
        f"{frozen_json}\n\n"
        'Return strict JSON only: {"mu_pct": <float>, "sigma_pct": <float>, "reason": "<one sentence <= 170 chars>"}'
    )
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user_prompt},
    ]


def _validate_finite_number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PredictionValidationError(f"{name} must be a finite number, got {value!r}")
    num = float(value)
    if not math.isfinite(num):
        raise PredictionValidationError(f"{name} must be finite, got {value!r}")
    return num


def parse_and_validate_prediction(raw_text: str) -> ModelPrediction:
    """Strictly parse and validate a model's continuous (mu_pct, sigma_pct, reason) JSON."""
    if not isinstance(raw_text, str):
        raise PredictionValidationError("Response content must be a string")

    text = raw_text.strip()
    if not text:
        raise PredictionValidationError("Response content is empty")
    if text.startswith("```") or "```" in text:
        raise PredictionValidationError("Markdown code fences are not permitted; strict JSON only")
    if not (text.startswith("{") and text.endswith("}")):
        raise PredictionValidationError("Response must be a single raw JSON object without extra prose")

    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise PredictionValidationError(f"Response is not valid JSON: {exc.msg}") from exc

    if not isinstance(parsed, dict):
        raise PredictionValidationError("Top-level JSON value must be an object")

    keys = set(parsed.keys())
    missing = REQUIRED_KEYS - keys
    extra = keys - REQUIRED_KEYS
    if missing:
        raise PredictionValidationError(f"Missing required keys: {sorted(missing)}")
    if extra:
        raise PredictionValidationError(f"Unexpected extra keys: {sorted(extra)}")

    mu_pct = round(_validate_finite_number(parsed["mu_pct"], "mu_pct"), 4)
    if mu_pct < MIN_MU_PCT or mu_pct > MAX_MU_PCT:
        raise PredictionValidationError(
            f"mu_pct {mu_pct} out of allowed range [{MIN_MU_PCT}, {MAX_MU_PCT}]"
        )

    sigma_pct = round(_validate_finite_number(parsed["sigma_pct"], "sigma_pct"), 4)
    if sigma_pct < MIN_SIGMA_PCT or sigma_pct > MAX_SIGMA_PCT:
        raise PredictionValidationError(
            f"sigma_pct {sigma_pct} out of allowed range [{MIN_SIGMA_PCT}, {MAX_SIGMA_PCT}]"
        )

    reason = parsed["reason"]
    if not isinstance(reason, str):
        raise PredictionValidationError("reason must be a string")
    reason_clean = reason.strip()
    if not reason_clean:
        raise PredictionValidationError("reason must be a non-empty one-sentence explanation")
    if "\n" in reason_clean or "\r" in reason_clean:
        raise PredictionValidationError("reason must be a single line / single sentence")
    if len(reason_clean) > MAX_REASON_LENGTH:
        raise PredictionValidationError(
            f"reason exceeds max length of {MAX_REASON_LENGTH} characters (got {len(reason_clean)})"
        )

    implied_p_up, implied_direction = derive_directional_fields(mu_pct, sigma_pct)
    return ModelPrediction(
        mu_pct=mu_pct,
        sigma_pct=sigma_pct,
        reason=reason_clean,
        implied_p_up=implied_p_up,
        implied_direction=implied_direction,
    )
