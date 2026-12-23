"""Unit tests for frozen data packet determinism, SHA-256, Massive rate spacing, and RSS dedup."""

from __future__ import annotations

import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from arena.data_packet import (
    MASSIVE_BASE_URL,
    MASSIVE_MIN_SPACING_SECONDS,
    MassiveClient,
    build_daily_packet,
    canonical_json,
    compute_packet_sha256,
    deduplicate_headlines,
    fetch_spy_history,
    load_packet,
    load_secret_key,
    parse_rss_headlines,
    save_packet,
    verify_packet_sha256,
)


class _FakeResponse:
    def __init__(self, status_code: int, body: dict | None = None, text: str = "") -> None:
        self.status_code = status_code
        self._body = body or {}
        self.text = text

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}: {self.text}")

    def json(self) -> dict:
        return self._body


class _FakeSession:
    def __init__(self, responses: list[_FakeResponse]) -> None:
        self.responses = list(responses)
        self.calls: list[dict] = []

    def get(self, url: str, *, headers=None, params=None, timeout=None) -> _FakeResponse:
        self.calls.append({"url": url, "headers": headers, "params": params, "timeout": timeout})
        return self.responses.pop(0)


class TestDataPacket(unittest.TestCase):
    def test_packet_sha256_deterministic_and_tamper_evident(self) -> None:
        p1 = build_daily_packet(date(2026, 1, 9), mock=True)
        p2 = build_daily_packet(date(2026, 1, 9), mock=True)
        self.assertEqual(p1["packet_sha256"], p2["packet_sha256"])
        self.assertTrue(verify_packet_sha256(p1))

        # Reordered keys in payload still produce identical canonical hash.
        reordered = dict(reversed(list(p1["payload"].items())))
        self.assertEqual(compute_packet_sha256(reordered), p1["packet_sha256"])
        self.assertEqual(canonical_json(reordered), canonical_json(p1["payload"]))

        # Tampering with any value invalidates SHA-256 verification.
        p1["payload"]["spy_latest"]["close"] += 0.01
        self.assertFalse(verify_packet_sha256(p1))

    def test_save_and_load_packet_roundtrip(self) -> None:
        packet = build_daily_packet(date(2026, 1, 9), mock=True)
        with tempfile.TemporaryDirectory() as tmp:
            path = save_packet(packet, Path(tmp))
            loaded = load_packet(path)
            self.assertEqual(loaded["packet_sha256"], packet["packet_sha256"])
            self.assertEqual(len(loaded["payload"]["spy_history"]), 20)
            self.assertGreaterEqual(len(loaded["payload"]["headlines"]), 5)
            self.assertLessEqual(len(loaded["payload"]["headlines"]), 10)

    def test_mock_spy_series_globally_consistent_across_days(self) -> None:
        p_day1 = build_daily_packet(date(2026, 1, 8), mock=True)
        p_day2 = build_daily_packet(date(2026, 1, 9), mock=True)
        day1_close = p_day1["payload"]["spy_latest"]["close"]
        day2_map = {bar["date"]: bar["close"] for bar in p_day2["payload"]["spy_history"]}
        self.assertEqual(day2_map["2026-01-08"], day1_close)

    def test_massive_client_bearer_utc_labels_and_rate_spacing(self) -> None:
        # 2026-01-05T05:00:00Z -> 1767589200000 ms (UTC date: 2026-01-05)
        # 2026-01-06T05:00:00Z -> 1767675600000 ms (UTC date: 2026-01-06)
        resp1 = _FakeResponse(
            200,
            {"results": [{"t": 1767589200000, "c": 590.12}, {"t": 1767675600000, "c": 592.45}]},
        )
        resp2 = _FakeResponse(200, {"results": [{"t": 1767675600000, "c": 592.45}]})
        sess = _FakeSession([resp1, resp2])

        now = [100.0]
        sleeps: list[float] = []

        def fake_clock() -> float:
            return now[0]

        def fake_sleep(sec: float) -> None:
            sleeps.append(sec)
            now[0] += sec

        client = MassiveClient(
            api_key="super-secret-massive-token",
            session=sess,  # type: ignore[arg-type]
            clock=fake_clock,
            sleeper=fake_sleep,
        )
        bars = client.fetch_daily_adjusted_bars("SPY", date(2026, 1, 1), date(2026, 1, 6))
        self.assertEqual(bars, [{"date": "2026-01-05", "close": 590.12}, {"date": "2026-01-06", "close": 592.45}])
        self.assertEqual(sess.calls[0]["headers"]["Authorization"], "Bearer super-secret-massive-token")
        self.assertTrue(sess.calls[0]["url"].startswith(MASSIVE_BASE_URL))
        self.assertEqual(sess.calls[0]["params"]["adjusted"], "true")

        # Advance only 2.6 seconds before next call -> must sleep remaining 10.0 seconds.
        now[0] += 2.6
        client.fetch_daily_adjusted_bars("SPY", date(2026, 1, 1), date(2026, 1, 6))
        self.assertEqual(len(sleeps), 1)
        self.assertAlmostEqual(sleeps[0], MASSIVE_MIN_SPACING_SECONDS - 2.6, places=4)

    def test_massive_error_never_leaks_secret_key(self) -> None:
        secret = "massive-live-secret-999"
        sess = _FakeSession([_FakeResponse(401, text=f"bad key {secret}")])
        client = MassiveClient(api_key=secret, session=sess)  # type: ignore[arg-type]
        with self.assertRaises(RuntimeError) as ctx:
            client.fetch_daily_adjusted_bars("SPY", date(2026, 1, 1), date(2026, 1, 6))
        self.assertNotIn(secret, str(ctx.exception))
        self.assertIn("[REDACTED]", str(ctx.exception))

    def test_load_secret_key_from_dotenv_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text('export MASSIVE_API_KEY="abc-123"\n', encoding="utf-8")
            with patch.dict("os.environ", {}, clear=True):
                val = load_secret_key("MASSIVE_API_KEY", fallback_env_paths=[env_file])
                self.assertEqual(val, "abc-123")

    def test_fetch_spy_history_graceful_fallback_to_yfinance(self) -> None:
        fake_bars = [{"date": "2026-01-05", "close": 590.0, "pct_change": 0.4}]
        with patch.dict("os.environ", {}, clear=True), patch(
            "arena.data_packet._fetch_spy_via_yfinance", return_value=fake_bars
        ) as yf_mock:
            bars, source = fetch_spy_history(date(2026, 1, 5), fallback_env_paths=[])
            self.assertEqual(source, "yfinance")
            self.assertEqual(bars, fake_bars)
            yf_mock.assert_called_once()

    def test_rss_parsing_and_headline_deduplication(self) -> None:
        rss_xml = """<?xml version="1.0"?>
        <rss version="2.0"><channel>
          <item><title>S&amp;P 500 Rallies Into Close</title><link>https://example.com/1</link><pubDate>Mon</pubDate></item>
          <item><title>S&amp;P 500 rallies into close!</title><link>https://example.com/2</link><pubDate>Mon</pubDate></item>
          <item><title>Treasury Yields Edge Lower</title><link>https://example.com/3</link><pubDate>Mon</pubDate></item>
        </channel></rss>"""
        parsed = parse_rss_headlines(rss_xml, "FeedA")
        deduped = deduplicate_headlines(parsed, max_items=8)
        self.assertEqual(len(deduped), 2)
        self.assertEqual(deduped[0]["title"], "S&P 500 Rallies Into Close")
        self.assertEqual(deduped[1]["title"], "Treasury Yields Edge Lower")


if __name__ == "__main__":
    unittest.main()
