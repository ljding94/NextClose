"""Decoupled model adapters for NextClose (OpenRouter live + deterministic MockAdapter)."""

from __future__ import annotations

import hashlib
import json
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

import requests

from arena.data_packet import _redact_secret, load_secret_key
from arena.prompt import ModelPrediction, parse_and_validate_prediction

DEFAULT_OPENROUTER_ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"


@dataclass(frozen=True)
class SlotConfig:
    """Configuration for one NextClose contender slot."""

    slot: str
    display_name: str
    model_id: str
    temperature: float = 0.0
    color: str = "#64748B"

    @classmethod
    def from_dict(cls, data: dict[str, Any], default_temperature: float = 0.0) -> "SlotConfig":
        return cls(
            slot=str(data["slot"]),
            display_name=str(data["display_name"]),
            model_id=str(data["model_id"]),
            temperature=float(data.get("temperature", default_temperature)),
            color=str(data.get("color", "#64748B")),
        )


@dataclass(frozen=True)
class AdapterResponse:
    """Auditable response envelope returned by a model adapter."""

    slot: str
    display_name: str
    model_id: str
    raw_model: str
    prediction: ModelPrediction
    latency_ms: int
    usage: dict[str, Any] | None = None


class ModelAdapter(ABC):
    """Abstract interface for invoking a model on the shared NextClose prompt."""

    @abstractmethod
    def predict(
        self,
        slot: SlotConfig,
        messages: list[dict[str, str]],
        packet: dict[str, Any],
    ) -> AdapterResponse:
        """Invoke the model and return a strictly validated continuous prediction."""


class OpenRouterAdapter(ModelAdapter):
    """Live adapter calling OpenRouter's OpenAI-compatible chat completions API."""

    def __init__(
        self,
        api_key: str | None = None,
        *,
        endpoint: str = DEFAULT_OPENROUTER_ENDPOINT,
        max_tokens: int = 2048,
        reasoning_effort: str | None = None,
        timeout_seconds: float = 60.0,
        session: requests.Session | None = None,
        fallback_env_paths: Sequence[Path] | None = None,
    ) -> None:
        resolved_key = api_key or load_secret_key(
            "OPENROUTER_API_KEY", fallback_env_paths=fallback_env_paths
        )
        if not resolved_key:
            raise ValueError(
                "OPENROUTER_API_KEY is required for live mode (set in environment or .env)"
            )
        self._api_key = resolved_key
        self.endpoint = endpoint
        self.max_tokens = int(max_tokens)
        self.reasoning_effort = reasoning_effort
        self.timeout_seconds = float(timeout_seconds)
        self._session = session or requests.Session()

    def predict(
        self,
        slot: SlotConfig,
        messages: list[dict[str, str]],
        packet: dict[str, Any],
    ) -> AdapterResponse:
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://nextclose.ljding.com",
            "X-Title": "NextClose",
        }
        payload: dict[str, Any] = {
            "model": slot.model_id,
            "messages": messages,
            "temperature": slot.temperature,
            "max_tokens": self.max_tokens,
            "response_format": {"type": "json_object"},
        }
        if self.reasoning_effort:
            payload["reasoning"] = {"effort": self.reasoning_effort}

        t0 = time.monotonic()
        try:
            resp = self._session.post(
                self.endpoint,
                headers=headers,
                json=payload,
                timeout=self.timeout_seconds,
            )
            if resp.status_code == 400:
                err_lower = (resp.text or "").lower()
                retry_payload = dict(payload)
                changed = False
                for opt_key in ("response_format", "temperature", "reasoning"):
                    if opt_key in err_lower and opt_key in retry_payload:
                        retry_payload.pop(opt_key)
                        changed = True
                if changed:
                    resp = self._session.post(
                        self.endpoint,
                        headers=headers,
                        json=retry_payload,
                        timeout=self.timeout_seconds,
                    )
            if resp.status_code >= 400:
                body_snippet = _redact_secret((resp.text or "")[:300], self._api_key)
                raise RuntimeError(f"HTTP {resp.status_code}: {body_snippet}")
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:
            safe_msg = _redact_secret(str(exc), self._api_key)
            raise RuntimeError(
                f"OpenRouter request failed for slot '{slot.slot}' ({slot.model_id}): {safe_msg}"
            ) from None

        latency_ms = int((time.monotonic() - t0) * 1000)
        choices = data.get("choices") or []
        if not choices or not isinstance(choices[0], dict):
            raise RuntimeError(f"OpenRouter returned no choices for slot '{slot.slot}'")

        message = choices[0].get("message") or {}
        content = message.get("content")
        if isinstance(content, list):
            content = "".join(
                part.get("text", "") for part in content if isinstance(part, dict)
            )
        if not isinstance(content, str) or not content.strip():
            finish_reason = choices[0].get("finish_reason")
            raise RuntimeError(
                f"OpenRouter returned empty content for slot '{slot.slot}' "
                f"({slot.model_id}, finish_reason={finish_reason!r})"
            )

        prediction = parse_and_validate_prediction(content)
        raw_model = str(data.get("model") or slot.model_id)
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else None
        return AdapterResponse(
            slot=slot.slot,
            display_name=slot.display_name,
            model_id=slot.model_id,
            raw_model=raw_model,
            prediction=prediction,
            latency_ms=latency_ms,
            usage=usage,
        )


class MockAdapter(ModelAdapter):
    """Deterministic offline continuous adapter for zero-spend testing and dry runs."""

    _SLOT_PROFILE: dict[str, tuple[float, float]] = {
        # (mu_bias, sigma_multiplier) so each contender has a distinct calibration profile
        "gemini": (0.08, 0.92),
        "gpt": (0.02, 0.88),
        "grok": (-0.06, 1.08),
        "claude": (0.00, 0.98),
    }

    _STYLES: dict[str, tuple[str, str]] = {
        "gemini": (
            "Pre-market SPY {pm:+.2f}% and VIX {vix} favor modest follow-through into the 4:00 PM ET close.",
            "Pre-market SPY {pm:+.2f}% with VIX {vix} points toward mild intraday fade before the close.",
        ),
        "gpt": (
            "Anchored near {pm:+.2f}% pre-market with {vol:.2f}% recent volatility; risk tone supports slight upside.",
            "Pre-market {pm:+.2f}% and macro cross-currents (VIX {vix}) keep bias slightly negative.",
        ),
        "grok": (
            "Overnight tape ({pm:+.2f}% pre-market) and balanced breadth lean higher despite {vol:.2f}% swings.",
            "Early positioning after {pm:+.2f}% pre-market and VIX {vix} skews toward a softer cash close.",
        ),
        "claude": (
            "Pre-market SPY {pm:+.2f}% and contained VIX ({vix}) support a calibrated upward close-to-close drift.",
            "Cautious pre-market setup ({pm:+.2f}%, VIX {vix}) argues for a modest pullback into close.",
        ),
    }

    def predict(
        self,
        slot: SlotConfig,
        messages: list[dict[str, str]],
        packet: dict[str, Any],
    ) -> AdapterResponse:
        packet_sha = str(packet.get("packet_sha256") or "")
        payload = packet.get("payload") or {}
        pm_pct = float((payload.get("spy_premarket") or {}).get("premarket_pct") or 0.0)
        vol_20d = float(payload.get("realized_vol_20d_pct") or 0.90)
        vix_val = (payload.get("macro") or {}).get("VIX", {}).get("close")
        vix_str = f"{float(vix_val):.1f}" if vix_val is not None else "n/a"

        digest = hashlib.sha256(f"{slot.slot}:{packet_sha}".encode("utf-8")).digest()
        u1 = int.from_bytes(digest[0:4], "big") / float(1 << 32)
        u2 = int.from_bytes(digest[4:8], "big") / float(1 << 32)

        bias, sig_mult = self._SLOT_PROFILE.get(slot.slot, (0.0, 1.0))
        mu_pct = round(pm_pct + bias + (u1 - 0.5) * 0.95, 2)
        sigma_pct = round(max(0.25, min(2.40, vol_20d * sig_mult * (0.82 + 0.36 * u2))), 2)

        up_tpl, down_tpl = self._STYLES.get(
            slot.slot,
            (
                "Pre-market SPY {pm:+.2f}% and {vol:.2f}% recent volatility lean modestly higher.",
                "Pre-market SPY {pm:+.2f}% and {vol:.2f}% recent volatility lean modestly lower.",
            ),
        )
        template = up_tpl if mu_pct >= 0 else down_tpl
        reason = template.format(pm=pm_pct, vol=vol_20d, vix=vix_str)[:200]

        raw_json = json.dumps(
            {"mu_pct": mu_pct, "sigma_pct": sigma_pct, "reason": reason},
            ensure_ascii=False,
        )
        prediction = parse_and_validate_prediction(raw_json)
        return AdapterResponse(
            slot=slot.slot,
            display_name=slot.display_name,
            model_id=slot.model_id,
            raw_model=f"mock:{slot.model_id}",
            prediction=prediction,
            latency_ms=1,
            usage={"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        )
