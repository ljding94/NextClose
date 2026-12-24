"""Unit tests for NextClose pre-market data packet, SHA-256, Massive rate spacing, and strict RSS look-ahead guard."""

from __future__ import annotations

import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import patch

from arena.calendar_utils import is_half_day, is_holiday, market_session_type
from arena.data_packet import (
    MASSIVE_BASE_URL,
    MASSIVE_MIN_SPACING_SECONDS,
    MassiveClient,
    build_daily_packet,
    canonical_json,
    compute_cutoff_utc,
    compute_packet_sha256,
    compute_realized_vol_20d,
    compute_vix_1d_implied,
    fetch_spy_history,
    filter_and_deduplicate_headlines,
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
    def test_cutoff_utc_handles_est_and_edt(self) -> None:
        # January is EST (UTC-5): 09:10 ET -> 14:10 UTC
        lbl_winter, dt_winter = compute_cutoff_utc(date(2026, 1, 9), "09:10")
        self.assertEqual(lbl_winter, "2026-01-09 09:10 ET")
        self.assertEqual(dt_winter, datetime(2026, 1, 9, 14, 10, tzinfo=timezone.utc))

        # July is EDT (UTC-4): 09:10 ET -> 13:10 UTC
        lbl_summer, dt_summer = compute_cutoff_utc(date(2026, 7, 9), "09:10")
        self.assertEqual(lbl_summer, "2026-07-09 09:10 ET")
        self.assertEqual(dt_summer, datetime(2026, 7, 9, 13, 10, tzinfo=timezone.utc))

    def test_packet_sha256_deterministic_and_complete_nextclose_fields(self) -> None:
        p1 = build_daily_packet(date(2026, 1, 9), mock=True)
        p2 = build_daily_packet(date(2026, 1, 9), mock=True)
        self.assertEqual(p1["packet_sha256"], p2["packet_sha256"])
        self.assertTrue(verify_packet_sha256(p1))

        payload = p1["payload"]
        self.assertEqual(payload["brand"], "NextClose")
        self.assertEqual(payload["trade_date"], "2026-01-09")
        self.assertEqual(payload["prior_close_date"], "2026-01-08")
        self.assertEqual(payload["cutoff_utc"], "2026-01-09T14:10:00Z")
        self.assertEqual(len(payload["spy_history"]), 20)
        self.assertIn("premarket_pct", payload["spy_premarket"])
        self.assertIn("premarket_source", payload["spy_premarket"])
        self.assertIn("snapshot_utc", payload["spy_premarket"])
        self.assertEqual(set(payload["international"].keys()), {"N225", "GDAXI"})
        self.assertEqual(set(payload["premarket_etfs"].keys()), {"QQQ", "IWM", "TLT"})
        self.assertEqual(set(payload["macro"].keys()), {"VIX", "TNX", "DXY", "WTI", "BTC"})

        # Reordered keys still yield identical canonical hash
        reordered = dict(reversed(list(payload.items())))
        self.assertEqual(compute_packet_sha256(reordered), p1["packet_sha256"])
        self.assertEqual(canonical_json(reordered), canonical_json(payload))

        # Tampering invalidates SHA-256
        p1["payload"]["spy_premarket"]["premarket_pct"] += 0.05
        self.assertFalse(verify_packet_sha256(p1))

    def test_save_and_load_packet_roundtrip(self) -> None:
        packet = build_daily_packet(date(2026, 1, 9), mock=True)
        with tempfile.TemporaryDirectory() as tmp:
            path = save_packet(packet, Path(tmp))
            loaded = load_packet(path)
            self.assertEqual(loaded["packet_sha256"], packet["packet_sha256"])
            self.assertGreaterEqual(len(loaded["payload"]["headlines"]), 5)
            self.assertLessEqual(len(loaded["payload"]["headlines"]), 10)

    def test_strict_rss_lookahead_guard_drops_post_cutoff_and_missing_timestamps(self) -> None:
        cutoff = datetime(2026, 1, 9, 14, 10, 0, tzinfo=timezone.utc)
        rss_xml = """<?xml version="1.0"?>
        <rss version="2.0"><channel>
          <item>
            <title>Valid 8:30 AM ET Payrolls Release</title>
            <link>https://example.com/1</link>
            <pubDate>Fri, 09 Jan 2026 13:30:00 GMT</pubDate>
          </item>
          <item>
            <title>Valid Exact Cutoff Headline</title>
            <link>https://example.com/2</link>
            <pubDate>Fri, 09 Jan 2026 09:10:00 -0500</pubDate>
          </item>
          <item>
            <title>Valid Exact Cutoff Headline!</title>
            <link>https://example.com/2-dup</link>
            <pubDate>Fri, 09 Jan 2026 14:10:00 GMT</pubDate>
          </item>
          <item>
            <title>LOOKAHEAD 1 Second After Cutoff</title>
            <link>https://example.com/3</link>
            <pubDate>Fri, 09 Jan 2026 14:10:01 GMT</pubDate>
          </item>
          <item>
            <title>LOOKAHEAD Afternoon Market Close Story</title>
            <link>https://example.com/4</link>
            <pubDate>Fri, 09 Jan 2026 21:05:00 GMT</pubDate>
          </item>
          <item>
            <title>Missing Timestamp Story</title>
            <link>https://example.com/5</link>
          </item>
          <item>
            <title>Naive Timestamp Without TZ</title>
            <link>https://example.com/6</link>
            <pubDate>2026-01-09T12:00:00</pubDate>
          </item>
        </channel></rss>"""
        parsed = parse_rss_headlines(rss_xml, "TestFeed")
        kept, dropped = filter_and_deduplicate_headlines(parsed, cutoff_utc=cutoff, max_items=8)

        titles = [h["title"] for h in kept]
        self.assertEqual(len(kept), 2)
        self.assertEqual(dropped, 4)  # 2 post-cutoff + 1 missing + 1 naive
        self.assertIn("Valid 8:30 AM ET Payrolls Release", titles)
        self.assertIn("Valid Exact Cutoff Headline", titles)
        for h in kept:
            self.assertLessEqual(h["published_utc"], "2026-01-09T14:10:00Z")

    def test_realized_vol_20d_floor_and_vix_1d_implied_and_half_day_flags(self) -> None:
        flat_bars = [{"date": f"2026-01-{i:02d}", "close": 600.0, "pct_change": 0.0} for i in range(1, 10)]
        self.assertEqual(compute_realized_vol_20d(flat_bars), 0.20)

        # VIX 1-day implied move: 15.68 / sqrt(252) = 0.9877%
        self.assertAlmostEqual(compute_vix_1d_implied(15.68), 0.9877, places=4)
        self.assertIsNone(compute_vix_1d_implied(None))
        self.assertIsNone(compute_vix_1d_implied(0.0))

        # NYSE holiday and half-day session flags
        self.assertTrue(is_holiday(date(2026, 12, 25)))
        self.assertTrue(is_holiday(date(2026, 1, 1)))
        self.assertEqual(market_session_type(date(2026, 12, 25)), "closed_holiday")
        self.assertTrue(is_half_day(date(2026, 12, 24)))
        self.assertEqual(market_session_type(date(2026, 12, 24)), "half_day_1300_et")
        self.assertEqual(market_session_type(date(2026, 1, 9)), "regular_1600_et")

        # Packet for 2026-12-24 includes half_day_1300_et and vix_1d_implied_pct
        pkt = build_daily_packet(date(2026, 12, 24), mock=True)
        self.assertEqual(pkt["payload"]["market_session"], "half_day_1300_et")
        self.assertIsNotNone(pkt["payload"]["vix_1d_implied_pct"])
        self.assertEqual(
            pkt["payload"]["macro"]["VIX"]["vix_1d_implied_pct"],
            pkt["payload"]["vix_1d_implied_pct"],
        )

    def test_massive_client_bearer_utc_labels_and_rate_spacing(self) -> None:
        resp1 = _FakeResponse(
            200,
            {"results": [{"t": 1767589200000, "c": 590.12}, {"t": 1767675600000, "c": 592.45}]},
        )
        resp2 = _FakeResponse(200, {"results": [{"t": 1767675600000, "c": 592.45}]})
        sess = _FakeSession([resp1, resp2])

        now = [100.0]
        sleeps: list[float] = []

        client = MassiveClient(
            api_key="super-secret-massive-token",
            session=sess,  # type: ignore[arg-type]
            clock=lambda: now[0],
            sleeper=lambda s: (sleeps.append(s), now.__setitem__(0, now[0] + s)),
        )
        bars = client.fetch_daily_adjusted_bars("SPY", date(2026, 1, 1), date(2026, 1, 6))
        self.assertEqual(bars, [{"date": "2026-01-05", "close": 590.12}, {"date": "2026-01-06", "close": 592.45}])
        self.assertEqual(sess.calls[0]["headers"]["Authorization"], "Bearer super-secret-massive-token")
        self.assertTrue(sess.calls[0]["url"].startswith(MASSIVE_BASE_URL))

        now[0] += 2.6
        client.fetch_daily_adjusted_bars("SPY", date(2026, 1, 1), date(2026, 1, 6))
        self.assertEqual(len(sleeps), 1)
        self.assertAlmostEqual(sleeps[0], MASSIVE_MIN_SPACING_SECONDS - 2.6, places=4)

    def test_massive_error_redacts_secret_and_yfinance_fallback(self) -> None:
        secret = "massive-live-secret-999"
        sess = _FakeSession([_FakeResponse(401, text=f"bad key {secret}")])
        client = MassiveClient(api_key=secret, session=sess)  # type: ignore[arg-type]
        with self.assertRaises(RuntimeError) as ctx:
            client.fetch_daily_adjusted_bars("SPY", date(2026, 1, 1), date(2026, 1, 6))
        self.assertNotIn(secret, str(ctx.exception))
        self.assertIn("[REDACTED]", str(ctx.exception))

        fake_bars = [{"date": "2026-01-05", "close": 590.0, "pct_change": 0.4}]
        with patch.dict("os.environ", {}, clear=True), patch(
            "arena.data_packet._fetch_spy_via_yfinance", return_value=fake_bars
        ):
            bars, source = fetch_spy_history(date(2026, 1, 5), fallback_env_paths=[])
            self.assertEqual(source, "yfinance")
            self.assertEqual(bars, fake_bars)

        # Freshness merge: when Massive EOD lags by 1 day, newer Yahoo close bar is merged cleanly
        stale_sess = _FakeSession(
            [_FakeResponse(200, {"results": [{"t": 1767589200000, "c": 590.0}]})]
        )
        stale_client = MassiveClient(api_key="k", session=stale_sess)  # type: ignore[arg-type]
        yf_fresher = [
            {"date": "2026-01-05", "close": 590.0, "pct_change": None},
            {"date": "2026-01-06", "close": 595.9, "pct_change": 1.0},
        ]
        with patch("arena.data_packet._fetch_spy_via_yfinance", return_value=yf_fresher):
            bars, source = fetch_spy_history(date(2026, 1, 6), massive_client=stale_client)
            self.assertEqual(source, "massive+yfinance")
            self.assertEqual(bars[-1]["date"], "2026-01-06")
            self.assertEqual(bars[-1]["close"], 595.9)

    def test_load_secret_key_from_dotenv_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text('export MASSIVE_API_KEY="abc-123"\n', encoding="utf-8")
            with patch.dict("os.environ", {}, clear=True):
                self.assertEqual(load_secret_key("MASSIVE_API_KEY", fallback_env_paths=[env_file]), "abc-123")


if __name__ == "__main__":
    unittest.main()
