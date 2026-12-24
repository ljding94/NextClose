"""Unit tests for 2-decimal chart precision, strict anti-look-ahead replay, and historical news filtering."""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

from PIL import Image

from arena.chart import _fmt_range_2d, _fmt_signed_2d
from arena.pipeline import default_repo_root
from arena.replay import (
    build_historical_replay_packet,
    fetch_historical_market_bundle,
    filter_historical_news_items,
    parse_google_news_rss,
    run_historical_replay,
)


class TestReplayAndChartPrecision(unittest.TestCase):
    def test_chart_two_decimal_formatting_distinguishes_close_estimates(self) -> None:
        self.assertEqual(_fmt_signed_2d(0.15), "+0.15%")
        self.assertEqual(_fmt_signed_2d(0.12), "+0.12%")
        self.assertEqual(_fmt_signed_2d(0.08), "+0.08%")
        self.assertEqual(_fmt_signed_2d(-0.001), "+0.00%")
        self.assertEqual(_fmt_range_2d(0.15, 0.95), "-0.80 to +1.10")

    def test_historical_news_window_filter_strict_zero_lookahead_and_pr_wire_exclusion(self) -> None:
        # Window for 2026-12-17: [2026-12-16 16:00 ET = 21:00Z, 2026-12-17 09:10 ET = 14:10Z]
        w_start = datetime(2026, 12, 16, 21, 0, 0, tzinfo=timezone.utc)
        cutoff = datetime(2026, 12, 17, 14, 10, 0, tzinfo=timezone.utc)

        raw = [
            # Before window (1 second before T-1 16:00 ET) -> REJECT
            {"title": "Too Early Story", "source": "Reuters", "published": "2026-12-16T20:59:59Z", "url": "https://a/1"},
            # After cutoff (1 second after T 09:10 ET) -> REJECT
            {"title": "Post Cutoff Lookahead Story", "source": "CNBC", "published": "2026-12-17T14:10:01Z", "url": "https://a/2"},
            # Missing timestamp -> REJECT
            {"title": "No Timestamp Story", "source": "WSJ", "published": "", "url": "https://a/3"},
            # PR wire inside window -> REJECT
            {"title": "Widget Corp Announces Earnings", "source": "GlobeNewswire", "published": "2026-12-17T12:00:00Z", "url": "https://a/4"},
            {"title": "Another PR Release", "source": "PR Newswire", "published": "2026-12-17T12:05:00Z", "url": "https://a/5"},
            {"title": "Business Wire Promo", "source": "Business Wire", "published": "2026-12-17T12:06:00Z", "url": "https://a/6"},
            # Non-English / non-ASCII title -> REJECT
            {"title": "日本株が急騰 マーケット速報", "source": "Nikkei", "published": "2026-12-17T10:00:00Z", "url": "https://a/7"},
            # Valid lesser-known publisher (newer, but lower priority than Reuters/CNBC)
            {"title": "Small Blog Market Note", "source": "MarketBlog", "published": "2026-12-17T14:05:00Z", "url": "https://a/8"},
            # Valid preferred publishers inside window -> KEEP FIRST
            {"title": "Treasury yields rise ahead of CPI", "source": "CNBC", "published": "2026-12-17T13:30:00Z", "url": "https://a/9"},
            {"title": "Treasury yields rise ahead of CPI!", "source": "Yahoo Finance", "published": "2026-12-17T13:35:00Z", "url": "https://a/10"},  # dup title
            {"title": "S&P 500 futures climb before bell", "source": "Reuters", "published": "2026-12-17T13:00:00Z", "url": "https://a/11"},
        ]
        kept, stats = filter_historical_news_items(raw, window_start_utc=w_start, cutoff_utc=cutoff, max_items=8)

        self.assertEqual(stats["dropped_before_window"], 1)
        self.assertEqual(stats["dropped_after_cutoff"], 1)
        self.assertEqual(stats["dropped_missing_or_invalid_ts"], 1)
        self.assertEqual(stats["dropped_pr_wire"], 3)
        self.assertEqual(stats["dropped_non_english"], 1)
        self.assertEqual(stats["dropped_duplicate"], 1)

        self.assertEqual(len(kept), 3)
        # Reuters prioritized ahead of CNBC ahead of MarketBlog
        self.assertEqual(kept[0]["source"], "Reuters")
        self.assertEqual(kept[1]["source"], "CNBC")
        self.assertEqual(kept[2]["source"], "MarketBlog")

    def test_parse_google_news_rss_extracts_source_and_clean_title(self) -> None:
        xml = """<?xml version="1.0"?><rss version="2.0"><channel>
          <item>
            <title>Treasury yields climb before open - CNBC</title>
            <link>https://news.google.com/articles/1</link>
            <pubDate>Thu, 17 Dec 2026 13:30:00 GMT</pubDate>
            <source url="https://www.cnbc.com">CNBC</source>
          </item>
        </channel></rss>"""
        parsed = parse_google_news_rss(xml)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["title"], "Treasury yields climb before open")
        self.assertEqual(parsed[0]["source"], "CNBC")

    def test_replay_packet_strictly_prevents_lookahead(self) -> None:
        bundle = fetch_historical_market_bundle(date(2026, 12, 10), date(2026, 12, 23), mock=True)
        td = date(2026, 12, 17)
        pkt, actual_close = build_historical_replay_packet(td, bundle)
        payload = pkt["payload"]

        self.assertEqual(payload["trade_date"], "2026-12-17")
        self.assertLess(payload["prior_close_date"], "2026-12-17")
        self.assertTrue(all(bar["date"] < "2026-12-17" for bar in payload["spy_history"]))
        self.assertEqual(payload["spy_premarket"]["premarket_source"], "historical_open_gap_proxy")
        self.assertEqual(payload["headlines"], [])
        self.assertIsNotNone(payload["vix_1d_implied_pct"])
        self.assertGreater(actual_close, 0.0)

    def test_different_model_cache_is_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            (out_dir / "records").mkdir()
            path = out_dir / "records" / "2026-12-10.json"
            original = json.dumps({"predictions": {"gpt": {"model_id": "openai/previous"}}})
            path.write_text(original)
            with self.assertRaisesRegex(ValueError, "different models"):
                run_historical_replay(
                    start_date=date(2026, 12, 10), end_date=date(2026, 12, 10),
                    mock=True, root_dir=default_repo_root(), out_dir=out_dir,
                )
            self.assertEqual(path.read_text(), original)

    def test_retest_reuses_inputs_and_rejects_changed_packets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            args = dict(start_date=date(2026, 12, 10), end_date=date(2026, 12, 11),
                        mock=True, with_news=True, root_dir=default_repo_root())
            source = root / "original"
            original = run_historical_replay(**args, out_dir=source)
            repeated = run_historical_replay(**args, out_dir=root / "new", retest_dir=source)
            for a, b in zip(original["records"], repeated["records"], strict=True):
                self.assertEqual(a["packet_sha256"], b["packet_sha256"])
                self.assertEqual(a["settlement"]["actual_close"], b["settlement"]["actual_close"])
            first = source / "records" / "2026-12-10.json"
            changed = json.loads(first.read_text())
            changed["headlines"][0]["title"] = "Changed headline"
            first.write_text(json.dumps(changed))
            with self.assertRaisesRegex(ValueError, "packet differs"):
                run_historical_replay(**args, out_dir=root / "changed", retest_dir=source)

    def test_paired_mock_ab_replay_generates_comparison_and_png_without_touching_live_slate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config").mkdir(parents=True, exist_ok=True)
            shutil.copy(default_repo_root() / "config" / "models.json", root / "config" / "models.json")
            dir_no = root / "drafts" / "replay-10d"
            dir_yes = root / "drafts" / "replay-10d-news"

            res_no = run_historical_replay(
                start_date=date(2026, 12, 10),
                end_date=date(2026, 12, 23),
                mock=True,
                root_dir=root,
                out_dir=dir_no,
                with_news=False,
            )
            res_yes = run_historical_replay(
                start_date=date(2026, 12, 10),
                end_date=date(2026, 12, 23),
                mock=True,
                root_dir=root,
                out_dir=dir_yes,
                with_news=True,
                compare_dir=dir_no,
            )
            self.assertEqual(len(res_no["records"]), 10)
            self.assertEqual(len(res_yes["records"]), 10)
            self.assertIsNotNone(res_yes["ab_md_path"])
            self.assertIsNotNone(res_yes["ab_png_path"])
            assert res_yes["ab_md_path"] is not None and res_yes["ab_png_path"] is not None
            self.assertTrue(res_yes["ab_md_path"].is_file())
            self.assertTrue(res_yes["ab_png_path"].is_file())
            ab_txt = res_yes["ab_md_path"].read_text(encoding="utf-8")
            self.assertIn("Paired A/B Replay: No-News vs. With-News", ab_txt)
            self.assertIn("2026-12-10", ab_txt)
            self.assertIn("2026-12-17", ab_txt)

            # Live slate directories must remain untouched
            self.assertFalse((root / "predictions").exists())
            self.assertFalse((root / "site").exists())

            for png in (res_yes["cumulative_png"], res_yes["biggest_png"], res_yes["ab_png_path"]):
                with Image.open(png) as im:
                    self.assertEqual(im.size, (1200, 675))


if __name__ == "__main__":
    unittest.main()
