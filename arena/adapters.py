"""Decoupled model adapters (OpenRouter live adapter + deterministic MockAdapter)."""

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
    """Configuration for one AI Market Arena contender slot."""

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
    """Abstract interface for invoking a model on the shared Season 1 prompt."""

    @abstractmethod
    def predict(
        self,
        slot: SlotConfig,
        messages: list[dict[str, str]],
        packet: dict[str, Any],
    ) -> AdapterResponse:
        """Invoke the model and return a strictly validated prediction."""


class OpenRouterAdapter(ModelAdapter):
    """Live adapter calling OpenRouter's OpenAI-compatible chat completions API."""

    def __init__(
        self,
        api_key: str | None = None,
        *,
        endpoint: str = DEFAULT_OPENROUTER_ENDPOINT,
        max_tokens: int = 256,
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
            "X-Title": "AI Market Arena",
        }
        payload: dict[str, Any] = {
            "model": slot.model_id,
            "messages": messages,
            "temperature": slot.temperature,
            "max_tokens": self.max_tokens,
            "response_format": {"type": "json_object"},
        }

        t0 = time.monotonic()
        try:
            resp = self._session.post(
                self.endpoint,
                headers=headers,
                json=payload,
                timeout=self.timeout_seconds,
            )
            # If a provider rejects response_format, retry once without it.
            if resp.status_code == 400 and "response_format" in (resp.text or "").lower():
                payload_no_fmt = {k: v for k, v in payload.items() if k != "response_format"}
                resp = self._session.post(
                    self.endpoint,
                    headers=headers,
                    json=payload_no_fmt,
                    timeout=self.timeout_seconds,
                )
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
            # Handle structured text blocks if a provider returns content parts.
            content = "".join(
                part.get("text", "") for part in content if isinstance(part, dict)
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
    """Deterministic offline adapter for zero-spend testing and dry runs."""

    _STYLES: dict[str, tuple[str, str]] = {
        "gemini": (
            "SPY closed {spy_pct:+.2f}% with VIX at {vix}, favoring steady follow-through on the next session.",
            "SPY closed {spy_pct:+.2f}% with VIX at {vix}, pointing toward modest mean-reversion pressure tomorrow.",
        ),
        "gpt": (
            "Recent 20-day SPY trend ({spy_pct:+.2f}% today) and contained volatility (VIX {vix}) lean constructive.",
            "Macro cross-currents with VIX at {vix} after today's {spy_pct:+.2f}% SPY move tilt risk slightly lower.",
        ),
        "grok": (
            "Momentum into the {as_of} close ({spy_pct:+.2f}%) and firm risk tone support another push higher.",
            "Short-term exhaustion after {spy_pct:+.2f}% SPY action and macro event risk favor a pullback.",
        ),
        "claude": (
            "Balanced breadth around SPY's {spy_pct:+.2f}% session and stable macro yields suggest a mild upward drift.",
            "Cautious positioning ahead of tomorrow's calendar with VIX at {vix} leans toward a softer close.",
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
        spy_latest = payload.get("spy_latest") or {}
        spy_pct = float(spy_latest.get("pct_change") or 0.0)
        as_of = str(payload.get("as_of_date") or "latest")
        vix_val = (payload.get("macro") or {}).get("VIX", {}).get("close")
        vix_str = f"{float(vix_val):.1f}" if vix_val is not None else "n/a"

        digest = hashlib.sha256(f"{slot.slot}:{packet_sha}".encode("utf-8")).digest()
        # Deterministic direction and confidence in [53, 78].
        direction = "UP" if (digest[0] % 100) < 56 else "DOWN"
        confidence = 53 + (digest[1] % 26)

        up_tpl, down_tpl = self._STYLES.get(
            slot.slot,
            (
                "Frozen packet indicators after SPY {spy_pct:+.2f}% lean modestly higher.",
                "Frozen packet indicators after SPY {spy_pct:+.2f}% lean modestly lower.",
            ),
        )
        template = up_tpl if direction == "UP" else down_tpl
        reason = template.format(spy_pct=spy_pct, vix=vix_str, as_of=as_of)

        # Pass through the exact same strict JSON validator as live OpenRouter responses.
        raw_json = json.dumps(
            {"direction": direction, "confidence": confidence, "reason": reason},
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
