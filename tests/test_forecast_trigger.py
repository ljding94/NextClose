from datetime import datetime, timezone
import unittest
from unittest.mock import Mock

from arena.publication import action
from ops.forecast_trigger import dispatch, ET, REPO


class MorningTriggerTest(unittest.TestCase):
    def setUp(self):
        self.local = datetime(2026, 12, 30, 9, 2, tzinfo=ET)
        self.now = Mock(return_value=self.local)
        self.head = Mock(return_value={"sha": "abc"})
        self.tree = {"tree": []}
        self.runs = []
        self.invoke = Mock()

    def api(self, path):
        if path == "commits/main":
            return self.head()
        if path.startswith("git/trees/"):
            return self.tree
        return {"workflow_runs": self.runs}

    def trigger(self, dry=False):
        return dispatch(self.now, self.api, self.invoke, dry)

    def test_only_forecast_with_date(self):
        self.runs = [{"status": "completed", "run_started_at": "2026-12-30T13:39:59Z"}]
        self.assertEqual(self.trigger(True), "Would dispatch forecast")
        self.invoke.assert_not_called()
        self.trigger()
        self.invoke.assert_called_once_with("workflow", "run", "daily.yml", "--repo", REPO,
                                            "--ref", "main", "-f", "operation=forecast",
                                            "-f", "expected_day=2026-12-30")

    def test_exchange_clock(self):
        for local in (self.local.replace(minute=1), self.local.replace(minute=5),
                      self.local.replace(day=25), self.local.replace(day=26)):
            self.now.return_value = local
            self.trigger()
        self.head.assert_not_called()
        self.now.return_value = datetime(2026, 7, 1, 13, 2, tzinfo=timezone.utc)
        self.assertEqual(self.trigger(True), "Would dispatch forecast")
        self.invoke.assert_not_called()

    def test_existing_artifact_or_incomplete_tree(self):
        for directory in ("predictions", "data/packets"):
            self.tree["tree"] = [{"path": f"{directory}/2026-12-30.json"}]
            self.trigger()
        self.tree["truncated"] = True
        with self.assertRaises(RuntimeError):
            self.trigger()
        self.invoke.assert_not_called()

    def test_run_already_seen(self):
        for state in ("queued", "waiting", "in_progress", "completed"):
            self.runs = [{"status": state, "run_started_at": "2026-12-30T13:40:00Z"}]
            self.trigger()
        self.invoke.assert_not_called()

    def test_preflight_races(self):
        self.head.side_effect = [{"sha": "abc"}, {"sha": "def"}]
        self.trigger()
        self.head.side_effect = None
        self.now.side_effect = [self.local, self.local.replace(minute=5)]
        self.trigger()
        self.invoke.assert_not_called()

    def test_stale_workflow_dispatch_rejected(self):
        with self.assertRaises(ValueError):
            action(self.local, "forecast", "2026-12-29")
        self.assertEqual(action(self.local, "forecast", "2026-12-30"), "forecast")

    def test_packaged_morning_agent(self):
        from pathlib import Path
        import plistlib
        import subprocess
        import tempfile
        from unittest.mock import patch
        from ops.install_settle_trigger import install

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            with patch.object(Path, "home", return_value=home), patch("subprocess.run"):
                install(forecast=True)
            plist = home / "Library/LaunchAgents/com.ljding.nextclose.forecast.plist"
            config = plistlib.loads(plist.read_bytes())
            self.assertEqual(config["StartCalendarInterval"], [
                {"Weekday": day, "Hour": 9, "Minute": 2} for day in range(1, 6)
            ])
            # Exercise the isolated bundle without depending on wall time or real gh.
            python, flag, bundle = config["ProgramArguments"]
            probe = (
                "import runpy,sys; m=runpy.run_path(sys.argv[1]); "
                "print(m['dispatch'](lambda:m['datetime'](2026,12,25,9,2,tzinfo=m['ET']),dry=True))"
            )
            output = subprocess.check_output([python, flag, "-c", probe, bundle], text=True, cwd=tmp)
            self.assertIn("Outside morning failover window", output)
