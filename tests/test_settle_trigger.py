import base64
from datetime import datetime
import json
import unittest
from unittest.mock import Mock
from ops.settle_trigger import dispatch, ET


class TriggerTest(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 29, 16, 15, tzinfo=ET)
        self.row = dict(trade_date="2026-12-29", mode="live", predictions=dict.fromkeys("abcdefgh"),
                        settlement={"status": "PENDING"})
        self.runs = []
        self.invoke = Mock()
        self.files = [{"path": "predictions/2026-12-29.json"}]

    def api(self, route):
        if route == "commits/main":
            return {"sha":"abc"}
        if route.startswith("git/trees/"):
            return {"tree":self.files}
        if route.startswith("contents/"):
            return {"content":base64.b64encode(json.dumps(self.row).encode())}
        return {"workflow_runs":self.runs}

    def test_only_settle(self):
        dispatch(self.now, self.api, self.invoke)
        self.invoke.assert_called_once_with("workflow","run","daily.yml","--repo",
                                            "ljding94/NextClose","--ref","main","-f","operation=settle")

    def test_skip(self):
        for now in (self.now.replace(minute=14),self.now.replace(minute=30),self.now.replace(day=27)):
            dispatch(now, self.api, self.invoke)
        dispatch(self.now, self.api, self.invoke, dry=True)
        for state in ("queued","in_progress","waiting"):
            self.runs = [{"status":state}]
            dispatch(self.now, self.api, self.invoke)
        self.runs = []
        self.row["settlement"]["status"] = "SETTLED"
        dispatch(self.now, self.api, self.invoke)
        self.files = []
        dispatch(self.now, self.api, self.invoke)
        self.invoke.assert_not_called()
