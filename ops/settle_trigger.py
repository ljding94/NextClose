"""One-shot local settlement dispatch. Never invokes a forecast or writes market data."""
from datetime import datetime, time
import json
import subprocess
from zoneinfo import ZoneInfo

REPO = "ljding94/NextClose"
ET = ZoneInfo("America/New_York")


def gh(*args):
    return subprocess.check_output(["/opt/homebrew/bin/gh", *args], text=True, timeout=30)


def read_api(endpoint):
    return json.loads(gh("api", f"repos/{REPO}/{endpoint}"))


def dispatch(now, api=read_api, invoke=gh, dry=False):
    local = now.astimezone(ET)
    if local.weekday() >= 5 or not time(16, 15) <= local.time() < time(16, 30):
        return "Outside settlement window"
    day = local.date().isoformat()
    # Read main, never the local checkout. A holiday has no same-day live record.
    head = api("commits/main")["sha"]
    record = f"predictions/{day}.json"
    tree = api(f"git/trees/{head}?recursive=1")
    if tree.get("truncated"):
        raise RuntimeError("Incomplete GitHub tree")
    if not any(item["path"] == record for item in tree["tree"]):
        return "No forecast for this date"
    import base64
    payload = api(f"contents/{record}?ref={head}")
    row = json.loads(base64.b64decode(payload["content"]))
    if (row.get("trade_date") != day or row.get("mode") != "live" or
            row["settlement"]["status"] != "PENDING" or len(row["predictions"]) != 8):
        return "No complete pending live record"
    runs = api("actions/workflows/daily.yml/runs?branch=main&per_page=100")["workflow_runs"]
    if any(run["status"] != "completed" for run in runs):
        return "Workflow already active"
    if api("commits/main")["sha"] != head:
        return "Main changed during preflight"
    if dry:
        return "Would dispatch settlement"
    return invoke("workflow", "run", "daily.yml", "--repo", REPO, "--ref", "main", "-f", "operation=settle")


if __name__ == "__main__":
    now = datetime.now(ET)
    print(now.isoformat(), dispatch(now))
