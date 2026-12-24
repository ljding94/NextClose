"""Unit tests for NextClose continuous prompt, strict JSON validation, and adapters."""

from __future__ import annotations

import json
import unittest
from datetime import date
from unittest.mock import patch

from arena.adapters import MockAdapter, OpenRouterAdapter, SlotConfig
from arena.data_packet import build_daily_packet, canonical_json
from arena.prompt import (
    PROMPT_VERSION,
    PredictionValidationError,
    build_messages,
    parse_and_validate_prediction,
)


class _FakeHttpResponse:
    def __init__(self, status_code: int, payload: dict | None = None, text: str = "") -> None:
        self.status_code = status_code
        self._payload = payload or {}
        self.text = text

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}: {self.text}")

    def json(self) -> dict:
        return self._payload


class _FakeHttpSession:
    def __init__(self, responses: list[_FakeHttpResponse]) -> None:
        self.responses = list(responses)
        self.calls: list[dict] = []

    def post(self, url: str, *, headers=None, json=None, timeout=None) -> _FakeHttpResponse:
        self.calls.append({"url": url, "headers": headers, "json": json, "timeout": timeout})
        return self.responses.pop(0)


class TestPromptAndAdapters(unittest.TestCase):
    def test_build_messages_contains_canonical_packet_and_cutoff(self) -> None:
        packet = build_daily_packet(date(2026, 12, 24), mock=True)
        msgs = build_messages(packet)
        self.assertEqual(len(msgs), 2)
        self.assertIn("NextClose", msgs[0]["content"])
        self.assertIn("minimize expected Continuous Ranked Probability Score (CRPS)", msgs[0]["content"])
        self.assertIn("lowest mean CRPS across settled trading days wins", msgs[0]["content"])
        self.assertIn("VIX 1-day implied move", msgs[0]["content"])
        self.assertIn(PROMPT_VERSION, msgs[1]["content"])
        self.assertIn("VIX 1-day implied ±1σ move:", msgs[1]["content"])
        self.assertIn("half_day_1300_et", msgs[1]["content"])
        self.assertIn(packet["packet_sha256"], msgs[1]["content"])
        self.assertIn(packet["payload"]["cutoff_utc"], msgs[1]["content"])
        self.assertIn(canonical_json(packet["payload"]), msgs[1]["content"])

    def test_strict_continuous_json_validation_valid_cases(self) -> None:
        pred_up = parse_and_validate_prediction(
            '{"mu_pct": 0.8, "sigma_pct": 0.65, "reason": "Firm pre-market futures and low VIX support upside."}'
        )
        self.assertAlmostEqual(pred_up.mu_pct, 0.8)
        self.assertAlmostEqual(pred_up.sigma_pct, 0.65)
        self.assertEqual(pred_up.implied_direction, "UP")
        self.assertGreater(pred_up.implied_p_up, 0.85)

        pred_flat = parse_and_validate_prediction(
            '{"mu_pct": 0, "sigma_pct": 0.75, "reason": "Mixed overnight cues point to a balanced session."}'
        )
        self.assertEqual(pred_flat.implied_direction, "FLAT")
        self.assertAlmostEqual(pred_flat.implied_p_up, 0.5)

    def test_strict_continuous_json_validation_rejects_malformed_inputs(self) -> None:
        bad_payloads = [
            "",
            'Sure! {"mu_pct": 0.2, "sigma_pct": 0.7, "reason": "Prose prefix."}',
            '```json\n{"mu_pct": 0.2, "sigma_pct": 0.7, "reason": "Fenced."}\n```',
            json.dumps({"mu_pct": 0.2, "sigma_pct": 0.0, "reason": "Zero sigma."}),
            json.dumps({"mu_pct": 0.2, "sigma_pct": -0.5, "reason": "Negative sigma."}),
            json.dumps({"mu_pct": 0.2, "sigma_pct": 0.04, "reason": "Sigma below min."}),
            json.dumps({"mu_pct": 0.2, "sigma_pct": 15.5, "reason": "Sigma above max."}),
            json.dumps({"mu_pct": 26.0, "sigma_pct": 1.0, "reason": "mu above max."}),
            json.dumps({"mu_pct": -26.0, "sigma_pct": 1.0, "reason": "mu below min."}),
            json.dumps({"mu_pct": True, "sigma_pct": 0.8, "reason": "Bool mu."}),
            json.dumps({"mu_pct": 0.2, "sigma_pct": False, "reason": "Bool sigma."}),
            json.dumps({"mu_pct": "0.2", "sigma_pct": 0.8, "reason": "String mu."}),
            json.dumps({"mu_pct": 0.2, "sigma_pct": 0.8, "reason": "   "}),
            json.dumps({"mu_pct": 0.2, "sigma_pct": 0.8, "reason": "Line1\nLine2"}),
            json.dumps({"mu_pct": 0.2, "sigma_pct": 0.8, "reason": "x" * 201}),
            json.dumps({"mu_pct": 0.2, "sigma_pct": 0.8}),
            json.dumps({"mu_pct": 0.2, "sigma_pct": 0.8, "reason": "Ok.", "extra": 1}),
        ]
        for raw in bad_payloads:
            with self.subTest(raw=raw):
                with self.assertRaises(PredictionValidationError):
                    parse_and_validate_prediction(raw)

    def test_mock_adapter_deterministic(self) -> None:
        packet = build_daily_packet(date(2026, 1, 9), mock=True)
        msgs = build_messages(packet)
        slot = SlotConfig(slot="gemini", display_name="Gemini", model_id="google/gemini-helium")
        adapter = MockAdapter()
        r1 = adapter.predict(slot, msgs, packet)
        r2 = adapter.predict(slot, msgs, packet)
        self.assertEqual(r1.prediction, r2.prediction)
        self.assertGreaterEqual(r1.prediction.sigma_pct, 0.05)
        self.assertLessEqual(len(r1.prediction.reason), 200)

    def test_openrouter_adapter_request_headers_and_400_retry(self) -> None:
        packet = build_daily_packet(date(2026, 1, 9), mock=True)
        msgs = build_messages(packet)
        slot = SlotConfig(
            slot="claude",
            display_name="Claude",
            model_id="anthropic/claude-sonnet-5.6",
            temperature=0.0,
        )
        err_resp = _FakeHttpResponse(400, text="temperature is not supported for this model")
        ok_resp = _FakeHttpResponse(
            200,
            {
                "model": "anthropic/claude-sonnet-5.6",
                "choices": [
                    {
                        "message": {
                            "content": '{"mu_pct":-0.25,"sigma_pct":0.78,"reason":"Higher yields and soft DAX tilt SPY slightly lower."}'
                        }
                    }
                ],
                "usage": {"prompt_tokens": 900, "completion_tokens": 45, "total_tokens": 945},
            },
        )
        sess = _FakeHttpSession([err_resp, ok_resp])
        adapter = OpenRouterAdapter(
            api_key="or-secret-test-key",
            reasoning_effort="low",
            session=sess,  # type: ignore[arg-type]
        )
        result = adapter.predict(slot, msgs, packet)

        self.assertAlmostEqual(result.prediction.mu_pct, -0.25)
        self.assertAlmostEqual(result.prediction.sigma_pct, 0.78)
        self.assertEqual(result.prediction.implied_direction, "DOWN")
        self.assertEqual(len(sess.calls), 2)
        self.assertEqual(sess.calls[0]["headers"]["X-Title"], "NextClose")
        self.assertEqual(sess.calls[0]["headers"]["HTTP-Referer"], "https://nextclose.ljding.com")
        self.assertEqual(sess.calls[0]["json"]["reasoning"], {"effort": "low"})
        self.assertNotIn("temperature", sess.calls[1]["json"])

    def test_openrouter_adapter_requires_key(self) -> None:
        with patch.dict("os.environ", {}, clear=True):
            with self.assertRaises(ValueError):
                OpenRouterAdapter(fallback_env_paths=[])


if __name__ == "__main__":
    unittest.main()
