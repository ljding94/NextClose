"""Time and publication checks for the scheduled NextClose jobs."""
from datetime import datetime, time
import os
from pathlib import Path
import sys
from time import sleep

import requests

from .calendar_utils import is_trading_day, previous_trading_day
from .data_packet import ET_TZ, build_daily_packet, fetch_spy_history, save_packet
from .pipeline import load_all_predictions, load_models_config, main, run_day


def clock():
    return datetime.now(ET_TZ)


def verify_access(today, config):
    headers = {"Authorization": "Bearer " + os.environ["OPENROUTER_API_KEY"]}
    requests.get("https://openrouter.ai/api/v1/auth/key", headers=headers, timeout=15).raise_for_status()
    models = requests.get("https://openrouter.ai/api/v1/models", timeout=20)
    models.raise_for_status()
    missing = {s["model_id"] for s in config["slots"]} - {m["id"] for m in models.json()["data"]}
    if missing:
        raise RuntimeError(f"Unavailable model IDs: {missing}")
    prior = previous_trading_day(today)
    history, source = fetch_spy_history(prior, lookback_days=60)
    if not history or history[-1]["date"] != prior.isoformat():
        raise RuntimeError("Missing prior SPY close")
    print(f"Verified OpenRouter access, eight model IDs and {source} SPY history through {prior}.")


def scheduled(operation, root):
    now = clock()
    day = now.date()
    config = load_models_config(root / "config/models.json")
    expected = {s["slot"]: s["model_id"] for s in config["slots"]}
    if len(expected) != 8 or len(set(expected.values())) != 8:
        raise ValueError("Expected eight distinct pinned models")
    if operation == "check":
        return verify_access(day, config)
    if not is_trading_day(day):
        print(f"Market holiday or weekend on {day}.")
        return
    records = load_all_predictions(root / "predictions")
    if any(r["mode"] != "live" or r["trade_date"] > day.isoformat() for r in records):
        raise ValueError("Unexpected mock or future record in production")
    if operation == "settle":
        if now.time() < time.fromisoformat(config["evening_settle_et"]):
            raise RuntimeError("Too early for settlement")
        if not any(r["settlement"]["status"] == "PENDING" for r in records):
            print("No pending live records.")
            return
        main(["settle", "--live", "--date", str(day), "--root", str(root)])
        pending = [r["trade_date"] for r in load_all_predictions(root / "predictions")
                   if r["settlement"]["status"] == "PENDING"]
        if pending:
            raise RuntimeError(f"SPY close still unavailable for {pending}")
        return
    if operation != "forecast":
        raise ValueError(operation)
    if any(r["trade_date"] == str(day) for r in records):
        print(f"Already recorded {day}.")
        return
    cutoff = datetime.combine(day, time.fromisoformat(config["morning_cutoff_et"]), ET_TZ)
    delay = (cutoff - now).total_seconds()
    if delay > 1800:
        raise RuntimeError("Too early to start the morning job")
    if delay > 0:
        sleep(delay)
    if not cutoff <= clock() < cutoff.replace(minute=20):
        raise RuntimeError("Missed the morning forecast window")
    packet = build_daily_packet(day, mock=False, cutoff_et=config["morning_cutoff_et"], base_dir=root)
    payload = packet["payload"]
    if (payload["prior_close_date"] != str(previous_trading_day(day))
            or datetime.fromisoformat(payload["cutoff_utc"]) != cutoff):
        raise RuntimeError("Wrong session or cutoff in SPY packet")
    if clock() >= cutoff.replace(minute=20):
        raise RuntimeError("Too late to start model requests")
    save_packet(packet, root / "data/packets")
    result = run_day(trade_date=day, mock=False, root_dir=root, reuse_existing_packet=True)
    if clock() >= cutoff.replace(minute=30):
        raise RuntimeError("Forecast completed after the opening bell. Publication blocked.")
    latest = result["scoreboard"]["history"][0]
    if (latest["trade_date"] != str(day) or latest["status"] != "PENDING"
            or {k: p["model_id"] for k, p in latest["predictions"].items()} != expected):
        raise RuntimeError("Incomplete daily forecast")
    print(f"Verified eight forecasts for {day} with packet {packet['packet_sha256']}")


if __name__ == "__main__":
    scheduled(sys.argv[1], Path(__file__).resolve().parents[1])
