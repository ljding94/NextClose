"""Single pre-cutoff check, leaving recovery after 09:05 to the Orca monitor."""
from datetime import datetime, time
import sys

from arena.calendar_utils import is_trading_day
from ops.settle_trigger import ET, REPO, gh, read_api


def clock():
    return datetime.now(ET)


def eligible(local):
    return time(9, 2) <= local.time() < time(9, 5) and is_trading_day(local.date())


def dispatch(now=clock, api=read_api, invoke=gh, dry=False):
    local = now().astimezone(ET)
    if not eligible(local):
        return "Outside morning failover window"
    day = local.date().isoformat()
    head = api("commits/main")["sha"]
    tree = api(f"git/trees/{head}?recursive=1")
    if tree.get("truncated"):
        raise RuntimeError("Incomplete GitHub tree")
    frozen = {f"predictions/{day}.json", f"data/packets/{day}.json"}
    if frozen.intersection(item["path"] for item in tree["tree"]):
        return "Forecast or packet already present"
    runs = api("actions/workflows/daily.yml/runs?branch=main&per_page=100")["workflow_runs"]
    for run in runs:
        if run["status"] != "completed":
            return "Workflow already active"
        started = datetime.fromisoformat(run["run_started_at"].replace("Z", "+00:00"))
        if started >= local.replace(hour=8, minute=40, second=0, microsecond=0):
            return "Morning run already attempted, leave review to monitor"
    if api("commits/main")["sha"] != head:
        return "Main changed during preflight"
    end = now().astimezone(ET)
    if not eligible(end) or end.date() != local.date():
        return "Window closed during preflight"
    if dry:
        return "Would dispatch forecast"
    return invoke("workflow", "run", "daily.yml", "--repo", REPO, "--ref", "main",
                  "-f", "operation=forecast", "-f", f"expected_day={day}")


if __name__ == "__main__":
    print(clock().isoformat(), dispatch(dry="--dry-run" in sys.argv))
