"""Shared Season 1 prompt builder and strict JSON prediction validator."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from arena.data_packet import canonical_json

PROMPT_VERSION = "s1-v1"
REQUIRED_KEYS = frozenset({"direction", "confidence", "reason"})
VALID_DIRECTIONS = frozenset({"UP", "DOWN"})
MIN_CONFIDENCE = 50
MAX_CONFIDENCE = 100
MAX_REASON_LENGTH = 400


class PredictionValidationError(ValueError):
    """Raised when a model's response violates the strict Season 1 JSON contract."""


@dataclass(frozen=True)
class ModelPrediction:
    """Validated prediction returned by a model adapter."""

    direction: str
    confidence: int
    reason: str
    p_up: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "direction": self.direction,
            "confidence": self.confidence,
            "reason": self.reason,
            "p_up": self.p_up,
        }


SYSTEM_PROMPT = (
    "You are participating in AI Market Arena (Season 1), a blind daily prediction "
    "benchmark experiment (not financial advice). You have NO web search and NO "
    "external tools. Base your prediction solely on the frozen market data packet "
    "provided by the user.\n\n"
    "Task: Predict whether SPY's split/dividend-adjusted closing price on the next "
    "trading day will finish UP (higher) or DOWN (lower) relative to the latest "
    "close in the packet.\n\n"
    "Output ONLY a single raw JSON object with NO markdown fences, NO extra keys, "
    "and NO surrounding text:\n"
    '{"direction": "UP" | "DOWN", "confidence": <integer 50..100>, '
    '"reason": "<one concise sentence under 220 chars referencing the packet data>"}'
)


def build_messages(packet: dict[str, Any]) -> list[dict[str, str]]:
    """Build the identical chat message list sent to all 4 models for a given packet."""
    payload = packet.get("payload")
    if not isinstance(payload, dict):
        raise ValueError("Packet is missing canonical 'payload' object")

    as_of_date = payload["as_of_date"]
    next_day = payload["next_trading_day"]
    ticker = payload.get("ticker", "SPY")
    packet_sha256 = packet.get("packet_sha256", "")
    frozen_json = canonical_json(payload)

    user_prompt = (
        f"Benchmark: AI Market Arena Season 1 ({PROMPT_VERSION})\n"
        f"Ticker: {ticker}\n"
        f"As-of close date (4:00 PM ET): {as_of_date}\n"
        f"Target settlement trading day: {next_day}\n"
        f"Packet SHA-256: {packet_sha256}\n\n"
        "Frozen Market Data Packet (canonical JSON):\n"
        f"{frozen_json}\n\n"
        'Return strict JSON only: {"direction": "UP"|"DOWN", "confidence": 50..100, "reason": "..."}'
    )
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user_prompt},
    ]


def prediction_to_p_up(direction: str, confidence: int | float) -> float:
    """Map (direction, confidence in 50..100) to probability of an UP close."""
    if direction == "UP":
        return round(float(confidence) / 100.0, 6)
    if direction == "DOWN":
        return round((100.0 - float(confidence)) / 100.0, 6)
    raise PredictionValidationError(f"Invalid direction: {direction!r}")


def parse_and_validate_prediction(raw_text: str) -> ModelPrediction:
    """Strictly parse and validate a model's JSON prediction response."""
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

    direction = parsed["direction"]
    if not isinstance(direction, str) or direction not in VALID_DIRECTIONS:
        raise PredictionValidationError(
            f"direction must be 'UP' or 'DOWN', got {direction!r}"
        )

    confidence = parsed["confidence"]
    if isinstance(confidence, bool) or not isinstance(confidence, int):
        raise PredictionValidationError(
            f"confidence must be an integer between {MIN_CONFIDENCE} and {MAX_CONFIDENCE}, "
            f"got {confidence!r}"
        )
    if confidence < MIN_CONFIDENCE or confidence > MAX_CONFIDENCE:
        raise PredictionValidationError(
            f"confidence {confidence} out of allowed range [{MIN_CONFIDENCE}, {MAX_CONFIDENCE}]"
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
            f"reason exceeds max length of {MAX_REASON_LENGTH} characters"
        )

    return ModelPrediction(
        direction=direction,
        confidence=confidence,
        reason=reason_clean,
        p_up=prediction_to_p_up(direction, confidence),
    )
