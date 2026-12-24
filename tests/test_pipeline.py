"""End-to-end tests for NextClose CLI pipeline, Brand Coach v2 X drafts, and PNG charts."""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from arena.pipeline import default_repo_root, main, render_evening_x_post, run_day
from datetime import date
from arena.prompt import derive_directional_fields
from arena.scoring import settle_prediction_record

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
FORBIDDEN_MAIN_POST_TOKENS = ("CRPS", "σ", "sigma", "20d vol", "p↑", "nextclose.ljding.com")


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

    def _assert_valid_png(self, path: Path) -> None:
        self.assertTrue(path.is_file(), f"Missing PNG: {path}")
        raw = path.read_bytes()
        self.assertTrue(raw.startswith(PNG_MAGIC), f"Invalid PNG magic header for {path}")
        with Image.open(path) as img:
            self.assertEqual(img.size, (1200, 675))

    def _assert_no_jargon_or_links(self, text: str, label: str) -> None:
        for token in FORBIDDEN_MAIN_POST_TOKENS:
            self.assertNotIn(token, text, f"{label} must not contain {token!r}")

    def test_morning_forecasts_are_frozen_before_any_repeat_api_call(self):
        day = date(2026, 12, 24)
        path = self.root / "predictions" / f"{day}.json"
        path.parent.mkdir()
        snapshot = '{"mode":"live"}'
        path.write_text(snapshot)
        for mock in (True, False):
            with self.assertRaises(FileExistsError):
                run_day(trade_date=day, mock=mock, root_dir=self.root)
        self.assertEqual(path.read_text(), snapshot)

    def test_ten_day_mock_pipeline_generates_pngs_plain_drafts_and_weekly_recap(self) -> None:
        # 2026-01-05 (Mon) through 2026-01-16 (Fri) = 10 consecutive NYSE trading days (exact Week 1 + Week 2)
        exit_code = main(
            [
                "run",
                "--mock",
                "--date",
                "2026-01-16",
                "--seed-days",
                "10",
                "--root",
                str(self.root),
            ]
        )
        self.assertEqual(exit_code, 0)

        drafts_dir = self.root / "drafts"
        packets = sorted((self.root / "data" / "packets").glob("*.json"))
        preds = sorted((self.root / "predictions").glob("*.json"))
        morning_drafts = sorted(drafts_dir.glob("*-morning.txt"))
        morning_replies = sorted(drafts_dir.glob("*-morning-reply.txt"))
        evening_drafts = sorted(drafts_dir.glob("*-evening.txt"))
        morning_pngs = sorted(drafts_dir.glob("*-morning-chart.png"))
        evening_pngs = sorted(drafts_dir.glob("*-evening-chart.png"))
        scoreboard_path = self.root / "site" / "data" / "scoreboard.json"

        self.assertEqual(len(packets), 10)
        self.assertEqual(len(preds), 10)
        self.assertEqual(len(morning_drafts), 10)
        self.assertEqual(len(morning_replies), 10)
        self.assertEqual(len(evening_drafts), 9)  # Days 1..9 settled, Day 10 pending
        self.assertEqual(len(morning_pngs), 10)
        self.assertEqual(len(evening_pngs), 9)
        self.assertTrue(scoreboard_path.is_file())

        # Validate PNG headers & 1200x675 dimensions
        self._assert_valid_png(drafts_dir / "2026-01-16-morning-chart.png")
        self._assert_valid_png(drafts_dir / "2026-01-15-evening-chart.png")
        self._assert_valid_png(drafts_dir / "week-01-cumulative.png")

        # Validate plain-words morning post (<= 280 chars, no jargon, no link)
        morning_txt = (drafts_dir / "2026-01-16-morning.txt").read_text(encoding="utf-8")
        self.assertIn("NextClose · Day 10 ☀️", morning_txt)
        self.assertIn("Where will the S&P 500 close today? 8 AIs called it before the bell:", morning_txt)
        for slot in json.loads((self.root / "config/models.json").read_text())["slots"]:
            self.assertIn(slot["display_name"] + ":", morning_txt)
        self.assertIn("Pre-market:", morning_txt)
        self.assertIn("Not financial advice", morning_txt)
        self.assertLessEqual(len(morning_txt), 280)
        self._assert_no_jargon_or_links(morning_txt, "morning.txt")

        # Validate morning self-reply contains all reasons + live scoreboard URL
        reply_txt = (drafts_dir / "2026-01-16-morning-reply.txt").read_text(encoding="utf-8")
        self.assertIn("Why they called it:", reply_txt)
        for name in ("Gemini:", "GPT:", "Grok:", "Claude:", "DeepSeek:", "Kimi:", "GLM:", "Meta:"):
            self.assertIn(name, reply_txt)
        self.assertIn("Live scoreboard: nextclose.ljding.com", reply_txt)

        # Validate plain-words evening post (no jargon, no link)
        evening_txt = (drafts_dir / "2026-01-15-evening.txt").read_text(encoding="utf-8")
        self.assertIn("NextClose · Day 9 result 🔔", evening_txt)
        self.assertIn("SPY closed ", evening_txt)
        self.assertIn("😬 Furthest:", evening_txt)
        self.assertIn('Beat "pre-market holds flat":', evening_txt)
        self.assertTrue(
            ("🎯 Closest:" in evening_txt) or ("🎯 Best overall:" in evening_txt),
            evening_txt,
        )
        self._assert_no_jargon_or_links(evening_txt, "evening.txt")

        # Validate auto-generated Week 1 recap (Jan 5..Jan 9 = 5 days)
        week1_txt = (drafts_dir / "week-01-recap.txt").read_text(encoding="utf-8")
        self.assertIn("NextClose · Week 1 📊", week1_txt)
        self.assertIn("SPY this week:", week1_txt)
        self.assertIn("Overall (accuracy + honest ranges):", week1_txt)
        for medal in ("🥇", "🥈", "🥉", "4️⃣"):
            self.assertIn(medal, week1_txt)
        self.assertIn('"Pre-market holds flat": #', week1_txt)
        self.assertIn("🎯 Smallest average miss:", week1_txt)
        self.assertIn("📏 Landed inside its range:", week1_txt)
        self.assertIn("/5 days", week1_txt)
        self.assertIn("😮 Call of the week:", week1_txt)
        self._assert_no_jargon_or_links(week1_txt, "week-01-recap.txt")

        # Verify explicit `weekly --week 1` CLI subcommand works cleanly
        self.assertEqual(
            main(["weekly", "--week", "1", "--root", str(self.root)]),
            0,
        )
        self._assert_valid_png(drafts_dir / "week-01-cumulative.png")

    def test_evening_post_switches_between_closest_and_best_overall(self) -> None:
        slots = [
            {"slot": "gemini", "display_name": "Gemini", "model_id": "g"},
            {"slot": "gpt", "display_name": "GPT", "model_id": "o"},
            {"slot": "grok", "display_name": "Grok", "model_id": "x"},
            {"slot": "claude", "display_name": "Claude", "model_id": "a"},
        ]

        def _build_settled(calls: dict[str, tuple[float, float]], actual_close: float) -> dict:
            preds = {}
            for s in slots:
                mu, sig = calls[s["slot"]]
                p_up, d = derive_directional_fields(mu, sig)
                preds[s["slot"]] = {
                    "model_id": s["model_id"],
                    "display_name": s["display_name"],
                    "mu_pct": mu,
                    "sigma_pct": sig,
                    "implied_p_up": p_up,
                    "implied_direction": d,
                    "reason": "Test reason.",
                }
            rec = {
                "day_number": 3,
                "trade_date": "2026-01-07",
                "prior_spy_close": 100.0,
                "prior_spy_pct_change": 0.2,
                "premarket_pct": 0.1,
                "realized_vol_20d_pct": 0.9,
                "predictions": preds,
                "settlement": {"status": "PENDING"},
            }
            return settle_prediction_record(rec, actual_close, "2026-01-07T21:15:00Z")

        # Case 1: Gemini has smaller point miss (0.05%) but huge sigma (4.0%) -> bad CRPS;
        # GPT has larger point miss (0.15%) but sharp calibrated sigma (0.30%) -> best CRPS!
        rec_diff = _build_settled(
            {
                "gemini": (0.95, 4.00),
                "gpt": (0.86, 0.30),
                "grok": (-0.60, 0.80),
                "claude": (0.20, 0.70),
            },
            actual_close=101.0,  # +1.0%
        )
        post_diff = render_evening_x_post(rec_diff, slots)
        self.assertIn("🎯 Best overall: GPT (called +0.9%, inside its range)", post_diff)
        self.assertIn("😬 Furthest: Grok (called -0.6%)", post_diff)
        self._assert_no_jargon_or_links(post_diff, "evening_best_overall")

        # Case 2: Claude has BOTH smallest point miss AND lowest CRPS, and missed its tight range
        rec_same = _build_settled(
            {
                "gemini": (-0.80, 0.60),
                "gpt": (-0.50, 0.70),
                "grok": (-0.90, 0.60),
                "claude": (0.70, 0.20),  # |1.0 - 0.7| = 0.30 > 0.20 -> missed its range, still best CRPS & closest
            },
            actual_close=101.0,
        )
        post_same = render_evening_x_post(rec_same, slots)
        self.assertIn("🎯 Closest: Claude (called +0.7%, missed its range)", post_same)
        self._assert_no_jargon_or_links(post_same, "evening_closest")

    def test_holiday_and_weekend_skip_zero_api_calls(self) -> None:
        # Christmas Day (2026-12-25) and New Year's Day (2026-01-01) must exit 0 with zero files or API calls
        for closed_date in ("2026-12-25", "2026-01-01", "2026-12-26"):
            for cmd in ("predict", "score"):
                with self.subTest(cmd=cmd, date=closed_date):
                    code = main([cmd, "--live", "--date", closed_date, "--root", str(self.root)])
                    self.assertEqual(code, 0)
        self.assertFalse((self.root / "predictions").exists())
        self.assertFalse((self.root / "data" / "packets").exists())

    def test_half_day_predict_and_score_end_to_end(self) -> None:
        self.assertEqual(
            main(["predict", "--mock", "--date", "2026-12-24", "--root", str(self.root)]),
            0,
        )
        pred = json.loads((self.root / "predictions" / "2026-12-24.json").read_text(encoding="utf-8"))
        self.assertEqual(pred["market_session"], "half_day_1300_et")
        self.assertIsNotNone(pred["vix_1d_implied_pct"])
        self.assertEqual(pred["baseline_sigma_source"], "vix_1d_implied")

        self.assertEqual(
            main(["score", "--mock", "--date", "2026-12-24", "--root", str(self.root)]),
            0,
        )
        settled = json.loads((self.root / "predictions" / "2026-12-24.json").read_text(encoding="utf-8"))
        self.assertEqual(settled["settlement"]["status"], "SETTLED")
        self.assertEqual(
            settled["settlement"]["baseline_results"]["premarket_flat"]["sigma_source"],
            "vix_1d_implied",
        )

    def test_evening_settle_command_emits_png_and_plain_draft(self) -> None:
        self.assertEqual(
            main(["run", "--mock", "--date", "2026-01-09", "--root", str(self.root)]),
            0,
        )
        self.assertEqual(
            main(["settle", "--mock", "--date", "2026-01-09", "--root", str(self.root)]),
            0,
        )
        drafts_dir = self.root / "drafts"
        self._assert_valid_png(drafts_dir / "2026-01-09-morning-chart.png")
        self._assert_valid_png(drafts_dir / "2026-01-09-evening-chart.png")
        # Friday settlement auto-generates Week 1 recap + cumulative PNG
        self.assertTrue((drafts_dir / "week-01-recap.txt").is_file())
        self._assert_valid_png(drafts_dir / "week-01-cumulative.png")


if __name__ == "__main__":
    unittest.main()
