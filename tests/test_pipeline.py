"""End-to-end tests for the AI Market Arena CLI pipeline (`--mock`, settlement, drafts, scoreboard)."""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from arena.pipeline import default_repo_root, main, render_x_post


class TestEndToEndPipeline(unittest.TestCase):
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

    def test_five_day_mock_pipeline_populates_all_artifacts(self) -> None:
        exit_code = main(
            [
                "run",
                "--mock",
                "--date",
                "2026-01-09",
                "--seed-days",
                "5",
                "--root",
                str(self.root),
            ]
        )
        self.assertEqual(exit_code, 0)

        packet_files = sorted((self.root / "data" / "packets").glob("*.json"))
        pred_files = sorted((self.root / "predictions").glob("*.json"))
        draft_files = sorted((self.root / "drafts").glob("*-post.txt"))
        scoreboard_path = self.root / "site" / "data" / "scoreboard.json"

        self.assertEqual(len(packet_files), 5)
        self.assertEqual(len(pred_files), 5)
        self.assertEqual(len(draft_files), 5)
        self.assertTrue(scoreboard_path.is_file())

        scoreboard = json.loads(scoreboard_path.read_text(encoding="utf-8"))
        self.assertEqual(scoreboard["mode"], "mock")
        self.assertEqual(scoreboard["summary"]["total_days"], 5)
        self.assertEqual(scoreboard["summary"]["settled_days"], 4)
        self.assertEqual(scoreboard["summary"]["pending_days"], 1)
        self.assertEqual(len(scoreboard["models"]), 4)
        self.assertEqual(len(scoreboard["baselines"]), 3)
        self.assertEqual(len(scoreboard["cumulative_series"]), 4)
        self.assertEqual(len(scoreboard["history"]), 5)

        # Verify prediction file audit fields
        latest_pred = json.loads((self.root / "predictions" / "2026-01-09.json").read_text(encoding="utf-8"))
        self.assertEqual(latest_pred["day_number"], 5)
        self.assertEqual(len(latest_pred["packet_sha256"]), 64)
        self.assertTrue(latest_pred["created_at_utc"].endswith("Z"))
        self.assertEqual(set(latest_pred["predictions"].keys()), {"gemini", "gpt", "grok", "claude"})
        for slot_pred in latest_pred["predictions"].values():
            self.assertIn("model_id", slot_pred)
            self.assertIn(slot_pred["direction"], ("UP", "DOWN"))
            self.assertGreaterEqual(slot_pred["confidence"], 50)
            self.assertLessEqual(slot_pred["confidence"], 100)

        # Verify Brand Coach X draft format on Day 5
        draft_text = (self.root / "drafts" / "2026-01-09-post.txt").read_text(encoding="utf-8")
        lines = draft_text.strip().splitlines()
        self.assertEqual(len(lines), 5)
        self.assertEqual(lines[0], "🏟 AI Market Arena, Day 5")
        self.assertIn("Gemini:", lines[1])
        self.assertIn("GPT:", lines[1])
        self.assertIn("Grok:", lines[1])
        self.assertIn("Claude:", lines[1])
        self.assertTrue(lines[2].startswith("Yesterday: SPY "))
        self.assertTrue(lines[3].startswith("Scoreboard: "))
        self.assertIn('"Always up"', lines[3])
        self.assertEqual(lines[4], "(experiment, not financial advice)")
        self.assertLessEqual(len(draft_text), 280)

        # Verify Day 1 draft handles absence of prior settled day
        day1_lines = (self.root / "drafts" / "2026-01-05-post.txt").read_text(encoding="utf-8").strip().splitlines()
        self.assertEqual(day1_lines[0], "🏟 AI Market Arena, Day 1")
        self.assertIn("Season opener", day1_lines[2])

    def test_settle_and_build_scoreboard_commands(self) -> None:
        self.assertEqual(
            main(["run", "--mock", "--date", "2026-01-05", "--root", str(self.root)]),
            0,
        )
        # Settle Day 1 using mock close for 2026-01-06
        self.assertEqual(
            main(["settle", "--mock", "--date", "2026-01-06", "--root", str(self.root)]),
            0,
        )
        rec = json.loads((self.root / "predictions" / "2026-01-05.json").read_text(encoding="utf-8"))
        self.assertIn(rec["settlement"]["status"], ("SETTLED", "VOID"))

        self.assertEqual(
            main(["build-scoreboard", "--root", str(self.root)]),
            0,
        )
        sb = json.loads((self.root / "site" / "data" / "scoreboard.json").read_text(encoding="utf-8"))
        self.assertEqual(sb["summary"]["pending_days"], 0)

    def test_x_post_template_handles_void_yesterday(self) -> None:
        slots = [
            {"slot": "gemini", "display_name": "Gemini"},
            {"slot": "gpt", "display_name": "GPT"},
            {"slot": "grok", "display_name": "Grok"},
            {"slot": "claude", "display_name": "Claude"},
        ]
        prev_void = {
            "day_number": 1,
            "as_of_date": "2026-01-05",
            "settlement": {"status": "VOID", "actual_pct_change": 0.0, "results": {}},
        }
        curr = {
            "day_number": 2,
            "as_of_date": "2026-01-06",
            "predictions": {
                "gemini": {"direction": "UP", "confidence": 62},
                "gpt": {"direction": "DOWN", "confidence": 55},
                "grok": {"direction": "UP", "confidence": 70},
                "claude": {"direction": "DOWN", "confidence": 58},
            },
        }
        scored = {
            "models": [
                {"display_name": "Grok", "wins": 0},
                {"display_name": "Claude", "wins": 0},
                {"display_name": "Gemini", "wins": 0},
                {"display_name": "GPT", "wins": 0},
            ],
            "baselines": [{"id": "always_up", "wins": 0}],
        }
        post = render_x_post(curr, [prev_void, curr], scored, slots)
        self.assertIn("Yesterday: SPY +0.0% → VOID (flat close)", post)
        self.assertIn("Gemini: ⬆️ 62% · GPT: ⬇️ 55% · Grok: ⬆️ 70% · Claude: ⬇️ 58%", post)


if __name__ == "__main__":
    unittest.main()
