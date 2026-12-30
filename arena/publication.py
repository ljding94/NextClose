"""Classify daily jobs by observed exchange time and verify the published results."""
from datetime import datetime, time
import json
import math
import os
from pathlib import Path
import sys
from time import sleep
from zoneinfo import ZoneInfo

from .calendar_utils import is_trading_day

ET = ZoneInfo("America/New_York")


def action(now, requested="auto", expected_day=""):
    if expected_day and expected_day != now.astimezone(ET).date().isoformat():
        raise ValueError("Dispatch date does not match the Eastern session")
    if requested == "check":
        return requested
    local = now.astimezone(ET)
    if not is_trading_day(local.date()):
        return "holiday"
    if requested != "auto":
        return requested
    if time(8, 40) <= local.time() < time(9, 20):
        return "forecast"
    if local.time() >= time(16, 15):
        return "settle"
    return "outside-window"


def report(message):
    print(message)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            print(message + "\n", file=f)


def validate(record, packet, board, models, operation):
    day = record["trade_date"]
    rows = [r for r in board["history"] if r["trade_date"] == day]
    if len(rows) != 1 or rows[0]["mode"] != "live" or record["mode"] != "live":
        raise ValueError(f"Expected one live row for {day}")
    row = rows[0]
    state = record["settlement"]
    if (packet["payload"]["trade_date"] != day or packet["packet_sha256"] != record["packet_sha256"]
            or row["packet_sha256"] != record["packet_sha256"] or row["status"] != state["status"]
            or row["cutoff_utc"] != record["cutoff_utc"] or row["cutoff_utc"] != packet["payload"]["cutoff_utc"]):
        raise ValueError("Inconsistent date, packet, cutoff or settlement")
    if operation == "settle" and row["status"] != "SETTLED":
        raise ValueError(f"{day} remains unsettled")
    if row["status"] == "SETTLED":
        for key in ("actual_close", "actual_pct_change"):
            if not math.isfinite(row[key]) or row[key] != state[key]:
                raise ValueError(f"Invalid {key}")
    for source in (record, row):
        if len(models) != 8 or {k:v["model_id"] for k,v in source["predictions"].items()} != models:
            raise ValueError("Incomplete or incorrect lineup")
    for slot, call in row["predictions"].items():
        if any(call[k] != record["predictions"][slot][k] for k in ("mu_pct","sigma_pct","reason")):
            raise ValueError(f"Changed forecast for {slot}")
        if row["status"] == "SETTLED" and (not math.isfinite(call["crps"]) or
                call["crps"] != state["results"][slot]["crps"]):
            raise ValueError(f"Incorrect score for {slot}")
    return row["status"]


def verify(day, operation):
    import requests
    from .data_packet import load_packet
    path = Path(f"predictions/{day}.json")
    if not path.exists():
        raise RuntimeError(f"Missing live forecast for {day}. Never backfill a missed session.")
    record = json.loads(path.read_text())
    packet = load_packet(Path(f"data/packets/{day}.json"))
    models = {s["slot"]:s["model_id"] for s in json.loads(Path("config/models.json").read_text())["slots"]}
    validate(record, packet, json.loads(Path("site/data/scoreboard.json").read_text()), models, operation)
    for attempt in range(21):
        try:
            response = requests.get("https://nextclose.ljding.com/data/scoreboard.json",
                                    headers={"User-Agent":"NextClose/1.0 (+https://nextclose.ljding.com)"}, timeout=8)
            response.raise_for_status()
            status = validate(record, packet, response.json(), models, operation)
            report(f"Public scoreboard verified for {day}: {status}, eight models, matching frozen inputs.")
            return
        except (OSError, ValueError, KeyError, TypeError) as error:
            if attempt == 20:
                raise RuntimeError("Production did not match GitHub. Check Cloudflare before retrying.") from error
            print(f"Waiting for production: {error}")
            sleep(12)


if __name__ == "__main__":
    if sys.argv[1] == "gate":
        now = datetime.now(ET)
        op = action(now, sys.argv[2], os.getenv("EXPECTED_DAY"))
        run = op in {"forecast", "settle", "check"}
        report(f"{now.isoformat()} · {os.getenv('GITHUB_EVENT_NAME')} · {op}" +
               ("" if run else " · skipped, no publication"))
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            print(f"run={str(run).lower()}\noperation={op}\nday={now.date()}", file=f)
    else:
        verify(sys.argv[1], sys.argv[2])
