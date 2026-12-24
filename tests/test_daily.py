import json
from datetime import datetime
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from arena.adapters import MockAdapter
from arena.daily import scheduled
from arena.data_packet import ET_TZ, build_daily_packet


class TestScheduledRun(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        shutil.copytree(Path(__file__).resolve().parents[1] / "config", self.root / "config")
        self.morning = datetime(2026, 12, 28, 9, 10, tzinfo=ET_TZ)

    def test_holiday_and_late_start(self):
        with patch("arena.daily.clock", return_value=self.morning.replace(day=25)):
            scheduled("forecast", self.root)
        with patch("arena.daily.clock", return_value=self.morning.replace(minute=30)):
            with self.assertRaises(RuntimeError):
                scheduled("forecast", self.root)
        self.assertFalse((self.root / "predictions").exists())

    def test_forecast_then_settle_once(self):
        packet = build_daily_packet(self.morning.date(), mock=True)
        with patch("arena.daily.clock", return_value=self.morning), \
             patch("arena.daily.build_daily_packet", return_value=packet) as fetch, \
             patch("arena.pipeline.OpenRouterAdapter", return_value=MockAdapter()):
            scheduled("forecast", self.root)
            scheduled("forecast", self.root)
            fetch.assert_called_once()
            with self.assertRaises(RuntimeError):
                scheduled("settle", self.root)
        scoreboard = self.root / "site/data/scoreboard.json"
        row = json.loads(scoreboard.read_text())["history"][0]
        self.assertEqual(len(row["predictions"]), 8)
        self.assertEqual(row["status"], "PENDING")
        with patch("arena.daily.clock", return_value=self.morning.replace(hour=16, minute=15)), \
             patch("arena.pipeline.fetch_spy_history", return_value=([{"date": "2026-12-28", "close": 720}], "test")) as fetch:
            scheduled("settle", self.root)
            scheduled("settle", self.root)
            fetch.assert_called_once()
        settled = json.loads(scoreboard.read_text())["history"][0]
        self.assertEqual(settled["status"], "SETTLED")
        self.assertEqual(row["packet_sha256"], settled["packet_sha256"])
        self.assertTrue(all(p["crps"] is not None for p in settled["predictions"].values()))
