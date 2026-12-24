import json
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import requests

from arena import dashboard
from arena.scoring import gaussian_crps


class DashboardTests(unittest.TestCase):
    def test_replay_includes_scored_baseline_without_using_close(self):
        record = {
            "trade_date": "2026-12-23", "prior_spy_close": 728.70,
            "market_session": "regular_1600_et",
            "predictions": {"gpt": {
                "model_id": "openai/historical-version", "mu_pct": 0.1,
                "sigma_pct": 0.9, "reason": "Example", "raw_response": "private",
            }},
            "premarket_source": "historical_open_gap_proxy", "premarket_pct": -0.0261,
            "vix_1d_implied_pct": 1.0929,
            "settlement": {"status": "SETTLED", "actual_close": 734.46, "actual_pct_change": 0.7904},
        }
        with TemporaryDirectory() as root, patch.object(dashboard, "ROOT", Path(root)):
            legacy = Path(root) / "drafts/replay-10d-news/records"
            legacy.mkdir(parents=True)
            (legacy / "2026-12-23.json").write_text(json.dumps(record))
            self.assertEqual(dashboard.replays(), [])
            folder = Path(root) / "drafts/replay-flagship-news/records"
            folder.mkdir(parents=True)
            (folder / "2026-12-23.json").write_text(json.dumps(record))
            row, = dashboard.replays()
        self.assertEqual(row["premarket_source"], "historical_open_gap_proxy")
        self.assertEqual(row["predictions"]["gpt"]["model_id"], "openai/historical-version")
        self.assertNotIn("raw_response", row["predictions"]["gpt"])
        self.assertAlmostEqual(row["predictions"]["gpt"]["crps"], gaussian_crps(0.1, 0.9, 0.7904), places=6)
        self.assertEqual(row["premarket_flat_baseline"], {
            "crps": 0.488044,
            "mu_pct": -0.0261, "sigma_pct": 1.0929, "sigma_source": "vix_1d_implied",
        })

    def test_supplement_requires_same_session_packet_prompt_and_model(self):
        rec = dict(trade_date="2026-12-23", mode="live", packet_sha256="abc",
                   prompt_version="v2", predictions={"gpt": {}})
        response = dict(rec, slot="glm", model_id="z-ai/glm", raw_model="z-ai/glm",
                        prediction={"mu_pct": 0.1}, max_tokens=8192)
        with TemporaryDirectory() as root, patch.object(dashboard, "ROOT", Path(root)):
            folder = Path(root) / "drafts/replay-flagship-additions"
            (folder / "responses").mkdir(parents=True)
            (folder / "models.json").write_text(json.dumps({"glm": "z-ai/glm", "gpt": "old"}))
            path = folder / "responses/2026-12-23-glm.json"
            path.write_text(json.dumps(response))
            (folder / "responses/2026-12-23-gpt.json").write_text("{}")
            self.assertEqual(dashboard.replay_additions(rec), {
                "glm": {"model_id": "z-ai/glm", "mu_pct": 0.1, "max_tokens": 8192}})
            for key in ("trade_date", "mode", "packet_sha256", "prompt_version",
                        "model_id", "raw_model", "slot"):
                path.write_text(json.dumps({**response, key: "different"}))
                with self.subTest(key=key), self.assertRaises(ValueError):
                    dashboard.replay_additions(rec)

    def test_session_clock(self):
        for instant, day, status in (
            ("2026-12-24 03:59", "2026-12-23", "Market closed"),
            ("2026-12-24 04:00", "2026-12-24", "Pre-market"),
            ("2026-12-24 09:30", "2026-12-24", "Market open"),
            ("2026-12-24 13:00", "2026-12-24", "Market closed"),
            ("2026-12-25 12:00", "2026-12-24", "Market closed"),
        ):
            with self.subTest(instant=instant):
                actual_day, actual_status = dashboard.session(datetime.fromisoformat(instant))
                self.assertEqual((actual_day.isoformat(), actual_status), (day, status))

    def test_export_keeps_previous_snapshot_until_the_supplement_is_complete(self):
        record = {
            "trade_date": "2026-12-14", "prior_spy_close": 700, "mode": "live",
            "packet_sha256": "abc", "prompt_version": "v2", "market_session": "regular_1600_et",
            "predictions": {"gpt": {"model_id": "openai/gpt", "mu_pct": 0, "sigma_pct": 1}},
            "settlement": {"status": "SETTLED", "actual_close": 693, "actual_pct_change": -1},
        }
        addition = {
            **record, "slot": "deepseek", "model_id": "deepseek/pro", "raw_model": "deepseek/pro",
            "prediction": {"mu_pct": -0.85, "sigma_pct": 1.55, "reason": "Example"},
            "max_tokens": 8192, "requests": [{"id": "private"}],
        }
        with TemporaryDirectory() as root, patch.object(dashboard, "ROOT", Path(root)):
            dest = Path(root) / "site/data/replays.json"
            source = Path(root) / "drafts/replay-flagship-news/records"
            extra = Path(root) / "drafts/replay-flagship-additions"
            for folder in (dest.parent, source, extra / "responses"):
                folder.mkdir(parents=True)
            dest.write_text("previous")
            (source / "2026-12-14.json").write_text(json.dumps(record))
            pins = {"gpt": "openai/gpt", "deepseek": "deepseek/pro"}
            (extra / "models.json").write_text(json.dumps(pins))
            with self.assertRaisesRegex(ValueError, "Incomplete"):
                dashboard.export_replay()
            self.assertEqual(dest.read_text(), "previous")
            (extra / "responses/2026-12-14-deepseek.json").write_text(json.dumps(addition))
            dashboard.export_replay()
            snapshot = json.loads(dest.read_text())
            self.assertEqual(snapshot, dashboard.replays())
            self.assertNotIn("private", dest.read_text())
            prediction = snapshot[0]["predictions"]["deepseek"]
            self.assertEqual(prediction["max_tokens"], 8192)
            self.assertAlmostEqual(prediction["crps"], gaussian_crps(-0.85, 1.55, -1), places=6)

    @patch("arena.dashboard.requests.get")
    def test_intraday_filter(self, get):
        times = ["03:55", "04:00", "08:55", "09:30", "12:55", "13:00", "18:00"]
        result = {
            "meta": {"symbol": "SPY"},
            "timestamp": [datetime.fromisoformat("2026-12-24 " + t)
                          .replace(tzinfo=dashboard.ET).timestamp() for t in times],
            "indicators": {"quote": [{"close": [10, 11, None, 12, 13, 14, 15]}]},
        }
        get.return_value.json.return_value = {"chart": {"result": [result]}}
        self.assertEqual(dashboard.bars("5m"), [
            ["2026-12-24", 240, 11], ["2026-12-24", 570, 12], ["2026-12-24", 775, 13],
        ])
        self.assertEqual(get.call_args.kwargs["params"]["includePrePost"], "true")

    @patch.dict(dashboard.CACHE, {"daily": (0, [["2026-12-22", 728.7, 728.7]])}, clear=True)
    @patch("arena.dashboard.bars", side_effect=requests.Timeout)
    def test_offline_marks_cached_data(self, _):
        response = dashboard.market()
        self.assertEqual(response["intraday"], [])
        self.assertEqual(response["daily"][0][1], 728.7)
        self.assertEqual(response["stale"], ["intraday", "daily"])
