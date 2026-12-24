"""Unit tests for 2-decimal chart precision and strict anti-look-ahead historical replay."""

from __future__ import annotations

import shutil
import tempfile
import unittest
from datetime import date
from pathlib import Path

from PIL import Image

from arena.chart import _fmt_range_2d, _fmt_signed_2d
from arena.pipeline import default_repo_root
from arena.replay import (
    build_historical_replay_packet,
    fetch_historical_market_bundle,
    run_historical_replay,
)


class TestReplayAndChartPrecision(unittest.TestCase):
    def test_chart_two_decimal_formatting_distinguishes_close_estimates(self) -> None:
        self.assertEqual(_fmt_signed_2d(0.15), "+0.15%")
        self.assertEqual(_fmt_signed_2d(0.12), "+0.12%")
        self.assertEqual(_fmt_signed_2d(0.08), "+0.08%")
        self.assertEqual(_fmt_signed_2d(-0.001), "+0.00%")
        self.assertEqual(_fmt_range_2d(0.15, 0.95), "-0.80 to +1.10")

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

    def test_mock_replay_end_to_end_isolated_from_live_slate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config").mkdir(parents=True, exist_ok=True)
            shutil.copy(default_repo_root() / "config" / "models.json", root / "config" / "models.json")
            out_dir = root / "drafts" / "replay-10d"

            res = run_historical_replay(
                start_date=date(2026, 12, 10),
                end_date=date(2026, 12, 23),
                mock=True,
                root_dir=root,
                out_dir=out_dir,
            )
            self.assertEqual(len(res["records"]), 10)
            self.assertTrue(res["summary_path"].is_file())
            self.assertTrue(res["cumulative_png"].is_file())
            self.assertTrue(res["biggest_png"].is_file())

            # Verify live slate directories were NOT created or modified
            self.assertFalse((root / "predictions").exists())
            self.assertFalse((root / "site").exists())

            for png in (res["cumulative_png"], res["biggest_png"]):
                with Image.open(png) as im:
                    self.assertEqual(im.size, (1200, 675))


if __name__ == "__main__":
    unittest.main()
