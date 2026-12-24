"""End-to-end tests for NextClose CLI pipeline, morning/evening X drafts, and error-bar SVG charts."""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from arena.pipeline import default_repo_root, main


class TestNextClosePipeline(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "config").mkdir(parents=True, exist_ok=True)
        shutil.copy(
            default_repo_root() / "config" / "models.json",
            self.root / "config" / "models.json",
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_ten_day_mock_pipeline_generates_scoreboard_drafts_and_svg_charts(self) -> None:
        exit_code = main(
            [
                "run",
                "--mock",
                "--date",
                "2026-01-09",
                "--seed-days",
                "10",
                "--root",
                str(self.root),
            ]
        )
        self.assertEqual(exit_code, 0)

        packets = sorted((self.root / "data" / "packets").glob("*.json"))
        preds = sorted((self.root / "predictions").glob("*.json"))
        morning_drafts = sorted((self.root / "drafts").glob("*-morning.txt"))
        evening_drafts = sorted((self.root / "drafts").glob("*-evening.txt"))
        svg_charts = sorted((self.root / "drafts").glob("*-chart.svg"))
        scoreboard_path = self.root / "site" / "data" / "scoreboard.json"

        self.assertEqual(len(packets), 10)
        self.assertEqual(len(preds), 10)
        self.assertEqual(len(morning_drafts), 10)
        self.assertEqual(len(evening_drafts), 9)  # Days 1..9 settled, Day 10 pending
        self.assertEqual(len(svg_charts), 10)
        self.assertTrue(scoreboard_path.is_file())

        sb = json.loads(scoreboard_path.read_text(encoding="utf-8"))
        self.assertEqual(sb["brand_name"], "NextClose")
        self.assertEqual(sb["site_url"], "https://nextclose.ljding.com")
        self.assertEqual(sb["mode"], "mock")
        self.assertEqual(sb["summary"]["total_days"], 10)
        self.assertEqual(sb["summary"]["settled_days"], 9)
        self.assertEqual(sb["summary"]["pending_days"], 1)
        self.assertEqual(len(sb["models"]), 4)
        self.assertEqual(len(sb["baselines"]), 3)
        self.assertEqual(len(sb["cumulative_crps_series"]), 9)
        self.assertEqual(len(sb["history"]), 10)

        # Verify leaderboard is sorted by mean_crps ascending
        crps_vals = [m["mean_crps"] for m in sb["models"]]
        self.assertEqual(crps_vals, sorted(crps_vals))

        # Verify morning X draft format and length <= 280 chars
        morning_txt = (self.root / "drafts" / "2026-01-09-morning.txt").read_text(encoding="utf-8")
        self.assertIn("NextClose · Day 10 (2026-01-09, 9:10 ET)", morning_txt)
        self.assertIn("Pre-mkt SPY:", morning_txt)
        self.assertIn("nextclose.ljding.com", morning_txt)
        self.assertIn("not financial advice", morning_txt)
        self.assertLessEqual(len(morning_txt), 280)

        # Verify evening X draft format and length <= 280 chars
        evening_txt = (self.root / "drafts" / "2026-01-08-evening.txt").read_text(encoding="utf-8")
        self.assertIn("NextClose · Day 9 Close (2026-01-08)", evening_txt)
        self.assertIn("SPY Close-to-Close:", evening_txt)
        self.assertIn("Best today:", evening_txt)
        self.assertIn("CRPS:", evening_txt)
        self.assertIn("Flat ", evening_txt)
        self.assertLessEqual(len(evening_txt), 280)

        # Verify both pending (Day 10) and settled (Day 9) SVG error-bar charts are valid XML
        pending_svg = (self.root / "drafts" / "2026-01-09-chart.svg").read_text(encoding="utf-8")
        ET.fromstring(pending_svg)
        self.assertIn("NextClose · Day 10 (2026-01-09)", pending_svg)
        self.assertIn("Pre-market flat", pending_svg)
        self.assertIn("Awaiting close", pending_svg)

        settled_svg = (self.root / "drafts" / "2026-01-08-chart.svg").read_text(encoding="utf-8")
        ET.fromstring(settled_svg)
        self.assertIn("Actual SPY Close:", settled_svg)
        self.assertIn("CRPS ", settled_svg)

    def test_evening_settle_command_settles_pending_day_and_emits_draft_and_chart(self) -> None:
        self.assertEqual(
            main(["run", "--mock", "--date", "2026-01-05", "--root", str(self.root)]),
            0,
        )
        self.assertEqual(
            main(["settle", "--mock", "--date", "2026-01-05", "--root", str(self.root)]),
            0,
        )
        rec = json.loads((self.root / "predictions" / "2026-01-05.json").read_text(encoding="utf-8"))
        self.assertEqual(rec["settlement"]["status"], "SETTLED")
        self.assertTrue((self.root / "drafts" / "2026-01-05-evening.txt").is_file())
        svg = (self.root / "drafts" / "2026-01-05-chart.svg").read_text(encoding="utf-8")
        ET.fromstring(svg)
        self.assertIn("Actual SPY Close:", svg)

        self.assertEqual(
            main(["build-scoreboard", "--root", str(self.root)]),
            0,
        )
        sb = json.loads((self.root / "site" / "data" / "scoreboard.json").read_text(encoding="utf-8"))
        self.assertEqual(sb["summary"]["settled_days"], 1)
        self.assertEqual(sb["summary"]["pending_days"], 0)


if __name__ == "__main__":
    unittest.main()
