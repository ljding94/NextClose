"""Unit tests for shared Season 1 prompt, strict JSON validation, and model adapters."""

from __future__ import annotations

import json
import unittest
from datetime import date
from unittest.mock import patch

from arena.adapters import MockAdapter, OpenRouterAdapter, SlotConfig
from arena.data_packet import build_daily_packet, canonical_json
from arena.prompt import (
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
    def __init__(self, response: _FakeHttpResponse) -> None:
        self.response = response
        self.last_call: dict | None = None

    def post(self, url: str, *, headers=None, json=None, timeout=None) -> _FakeHttpResponse:
        self.last_call = {"url": url, "headers": headers, "json": json, "timeout": timeout}
        return self.response


class TestPromptAndAdapters(unittest.TestCase):
    def test_build_messages_contains_canonical_packet(self) -> None:
        packet = build_daily_packet(date(2026, 1, 9), mock=True)
        msgs = build_messages(packet)
        self.assertEqual(len(msgs), 2)
        self.assertEqual(msgs[0]["role"], "system")
        self.assertEqual(msgs[1]["role"], "user")
        self.assertIn(packet["packet_sha256"], msgs[1]["content"])
        self.assertIn(canonical_json(packet["payload"]), msgs[1]["content"])

    def test_strict_json_validation_valid_cases(self) -> None:
        pred_up = parse_and_validate_prediction(
            '{"direction": "UP", "confidence": 67, "reason": "SPY trend and stable VIX favor upside."}'
        )
        self.assertEqual(pred_up.direction, "UP")
        self.assertEqual(pred_up.confidence, 67)
        self.assertAlmostEqual(pred_up.p_up, 0.67)

        pred_down = parse_and_validate_prediction(
            '{"direction": "DOWN", "confidence": 58, "reason": "Higher yields weigh on equities."}'
        )
        self.assertEqual(pred_down.direction, "DOWN")
        self.assertEqual(pred_down.confidence, 58)
        self.assertAlmostEqual(pred_down.p_up, 0.42)

    def test_strict_json_validation_rejects_malformed_inputs(self) -> None:
        bad_payloads = [
            "",
            "Sure! {\"direction\": \"UP\", \"confidence\": 60, \"reason\": \"Prose prefix.\"}",
            "```json\n{\"direction\": \"UP\", \"confidence\": 60, \"reason\": \"Fenced.\"}\n```",
            json.dumps({"direction": "FLAT", "confidence": 60, "reason": "Bad direction."}),
            json.dumps({"direction": "up", "confidence": 60, "reason": "Lowercase direction."}),
            json.dumps({"direction": "UP", "confidence": 49, "reason": "Confidence below 50."}),
            json.dumps({"direction": "UP", "confidence": 101, "reason": "Confidence above 100."}),
            json.dumps({"direction": "UP", "confidence": 62.5, "reason": "Float confidence."}),
            json.dumps({"direction": "UP", "confidence": True, "reason": "Bool confidence."}),
            json.dumps({"direction": "UP", "confidence": 60, "reason": "   "}),
            json.dumps({"direction": "UP", "confidence": 60, "reason": "Line1\nLine2"}),
            json.dumps({"direction": "UP", "confidence": 60}),
            json.dumps({"direction": "UP", "confidence": 60, "reason": "Ok.", "extra": 1}),
        ]
        for raw in bad_payloads:
            with self.subTest(raw=raw):
                with self.assertRaises(PredictionValidationError):
                    parse_and_validate_prediction(raw)

    def test_mock_adapter_deterministic(self) -> None:
        packet = build_daily_packet(date(2026, 1, 9), mock=True)
        msgs = build_messages(packet)
        slot = SlotConfig(slot="gemini", display_name="Gemini", model_id="google/gemini-2.5-pro")
        adapter = MockAdapter()
        r1 = adapter.predict(slot, msgs, packet)
        r2 = adapter.predict(slot, msgs, packet)
        self.assertEqual(r1.prediction, r2.prediction)
        self.assertIn(r1.prediction.direction, ("UP", "DOWN"))
        self.assertGreaterEqual(r1.prediction.confidence, 50)
        self.assertLessEqual(r1.prediction.confidence, 100)

    def test_openrouter_adapter_request_and_validation(self) -> None:
        packet = build_daily_packet(date(2026, 1, 9), mock=True)
        msgs = build_messages(packet)
        slot = SlotConfig(
            slot="claude",
            display_name="Claude",
            model_id="anthropic/claude-sonnet-4",
            temperature=0.0,
        )
        fake_resp = _FakeHttpResponse(
            200,
            {
                "model": "anthropic/claude-sonnet-4",
                "choices": [
                    {
                        "message": {
                            "content": '{"direction":"DOWN","confidence":61,"reason":"VIX uptick suggests cautious pullback."}'
                        }
                    }
                ],
                "usage": {"prompt_tokens": 500, "completion_tokens": 30, "total_tokens": 530},
            },
        )
        sess = _FakeHttpSession(fake_resp)
        adapter = OpenRouterAdapter(
            api_key="or-secret-test-key",
            reasoning_effort="low",
            session=sess,  # type: ignore[arg-type]
        )
        result = adapter.predict(slot, msgs, packet)

        self.assertEqual(result.prediction.direction, "DOWN")
        self.assertEqual(result.prediction.confidence, 61)
        self.assertAlmostEqual(result.prediction.p_up, 0.39)
        assert sess.last_call is not None
        self.assertEqual(sess.last_call["headers"]["Authorization"], "Bearer or-secret-test-key")
        self.assertEqual(sess.last_call["json"]["model"], "anthropic/claude-sonnet-4")
        self.assertEqual(sess.last_call["json"]["temperature"], 0.0)
        self.assertEqual(sess.last_call["json"]["reasoning"], {"effort": "low"})
        self.assertEqual(sess.last_call["json"]["messages"], msgs)

    def test_openrouter_adapter_requires_key(self) -> None:
        with patch.dict("os.environ", {}, clear=True):
            with self.assertRaises(ValueError):
                OpenRouterAdapter(fallback_env_paths=[])


if __name__ == "__main__":
    unittest.main()
