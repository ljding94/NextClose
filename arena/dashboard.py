"""Local NextClose preview. Only static site files and projected market data are served."""
from __future__ import annotations

import json
import math
import tempfile
import time
from datetime import date, datetime
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import requests

from .calendar_utils import is_half_day, is_trading_day, previous_trading_day
from .scoring import baseline_forecasts_for_record, evaluate_single_forecast

ROOT = Path(__file__).resolve().parents[1]
ET = ZoneInfo("America/New_York")
CACHE = {}
LOCK = Lock()


def session(now):
    today = now.date()
    if not is_trading_day(today) or now.hour < 4:
        return previous_trading_day(today), "Market closed"
    if now.hour < 9 or (now.hour == 9 and now.minute < 30):
        return today, "Pre-market"
    if now.hour < (13 if is_half_day(today) else 16):
        return today, "Market open"
    return today, "Market closed"


def bars(interval):
    """Return raw SPY prices, with timestamps in exchange time. Exclude after-hours."""
    response = requests.get(
        "https://query1.finance.yahoo.com/v8/finance/chart/SPY",
        params={"range": "1mo" if interval == "5m" else "2y", "interval": interval,
                "includePrePost": "true" if interval == "5m" else "false"},
        headers={"User-Agent": "Mozilla/5.0"}, timeout=6,
    )
    response.raise_for_status()
    result = response.json()["chart"]["result"][0]
    if result["meta"]["symbol"] != "SPY":
        raise ValueError("Unexpected symbol")
    values = {}
    adjusted = result["indicators"].get("adjclose", [{}])[0].get("adjclose", [])
    for i, (stamp, price) in enumerate(zip(result["timestamp"], result["indicators"]["quote"][0]["close"])):
        if not price or price <= 0 or not math.isfinite(price):
            continue
        when = datetime.fromtimestamp(stamp, ET)
        day = when.date()
        minute = when.hour * 60 + when.minute
        if interval == "5m":
            if not 240 <= minute < (780 if is_half_day(day) else 960):
                continue
            key = (day.isoformat(), minute)
        else:
            key = (day.isoformat(),)
        values[key] = [round(price, 4)]
        if interval == "1d":
            adj = adjusted[i] if i < len(adjusted) else None
            values[key].append(round(adj, 4) if adj and math.isfinite(adj) else round(price, 4))
    if not values:
        raise ValueError("No SPY prices")
    return [[*key, *price] for key, price in sorted(values.items())]


def market():
    with LOCK:
        now = datetime.now(ET)
        day, status = session(now)
        result = {"day": day.isoformat(), "status": status, "stale": []}
        for name, interval in (("intraday", "5m"), ("daily", "1d")):
            expires, data = CACHE.get(name, (0, None))
            if time.monotonic() >= expires:
                try:
                    data = bars(interval)
                    CACHE[name] = time.monotonic() + (300 if status == "Market closed" else 55), data
                except (requests.RequestException, ValueError, KeyError, IndexError, TypeError):
                    result["stale"].append(name)
            result[name] = data or []
        result["halfDays"] = sorted({d for d in [result["day"], *(r[0] for r in result["daily"])]
                                     if is_half_day(date.fromisoformat(d))})
        return result


def replay_additions(rec):
    """Join only matching paid responses from the supplementary flagship run."""
    folder = ROOT / "drafts/replay-flagship-additions"
    manifest = folder / "models.json"
    if rec.get("mode") != "live" or not manifest.is_file():
        return {}
    pins = json.loads(manifest.read_text())
    day = rec["trade_date"]
    if date.fromisoformat(day).isoformat() != day:
        raise ValueError("Invalid replay date")
    additions = {}
    for slot, model in pins.items():
        path = folder / "responses" / f"{day}-{slot}.json"
        if slot in rec["predictions"] or not path.is_file():
            continue
        response = json.loads(path.read_text())
        if (response["slot"] != slot or response["model_id"] != model
                or response["raw_model"] != model or response["mode"] != "live"
                or any(response[key] != rec[key] for key in
                       ("trade_date", "packet_sha256", "prompt_version"))):
            raise ValueError(f"Incompatible replay addition {path.name}")
        additions[slot] = {**response["prediction"], "model_id": model,
                           "max_tokens": response.get("max_tokens", 2048)}
    return additions


def replays(archives=("replay-flagship-news",)):
    """Never expose arbitrary draft files, prompts or API responses."""
    rows = []
    paths = [path for folder in archives
             for path in sorted((ROOT / "drafts" / folder / "records").glob("????-??-??.json"))]
    for path in paths:
        rec = json.loads(path.read_text())
        row = {k: rec[k] for k in ("trade_date", "prior_spy_close", "market_session")}
        row["lineup"] = "Flagships" if path.parents[1].name == "replay-flagship-news" else "Original"
        row["premarket_source"] = rec.get("premarket_source")
        row["prompt_version"] = rec.get("prompt_version")
        baseline = baseline_forecasts_for_record(rec)["premarket_flat"]
        row["premarket_flat_baseline"] = {
            k: baseline[k] for k in ("mu_pct", "sigma_pct", "sigma_source")
        }
        row.update({k: rec["settlement"][k] for k in ("status", "actual_close", "actual_pct_change")})
        additions = replay_additions(rec) if row["lineup"] == "Flagships" else {}
        if additions:
            row["supplemental_slots"] = sorted(additions)
        row["predictions"] = {
            slot: {k: p.get(k) for k in ("mu_pct", "sigma_pct", "reason", "model_id")}
            for slot, p in (rec["predictions"] | additions).items()
        }
        for slot, addition in additions.items():
            row["predictions"][slot]["max_tokens"] = addition["max_tokens"]
        if row["status"] == "SETTLED" and row["actual_pct_change"] is not None:
            for p in [*row["predictions"].values(), row["premarket_flat_baseline"]]:
                p["crps"] = evaluate_single_forecast(
                    p["mu_pct"], p["sigma_pct"], row["actual_pct_change"]
                )["crps"]
        row["mode"] = "mock" if rec.get("mode") == "mock" else "replay"
        rows.append(row)
    return rows


def export_replay():
    """Check the pinned supplement before replacing an existing dashboard snapshot."""
    rows = [r for r in replays() if r["mode"] == "replay" and r["status"] == "SETTLED"]
    if not rows:
        raise ValueError("No settled flagship replay records found.")
    folder = ROOT / "drafts/replay-flagship-additions"
    manifest = folder / "models.json"
    if manifest.is_file():
        pins = json.loads(manifest.read_text())
        dates = {r["trade_date"] for r in rows}
        for path in (folder / "packets").glob("????-??-??.json"):
            if path.stem not in dates:
                raise ValueError(f"Missing settlement for {path.stem}")
        for row in rows:
            models = {k: p["model_id"] for k, p in row["predictions"].items()}
            if models != pins:
                raise ValueError(f"Incomplete or mismatched replay lineup on {row['trade_date']}")
    dest = ROOT / "site/data/replays.json"
    payload = json.dumps(rows, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        staged = Path(tmp) / dest.name
        staged.write_text(payload, encoding="utf-8")
        staged.replace(dest)
    print(f"Exported {len(rows)} flagship sessions to {dest}")


class Dashboard(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT / "site"), **kwargs)

    def do_GET(self):
        path = urlsplit(self.path).path
        if path not in ("/api/market", "/api/replays"):
            return super().do_GET()
        body = json.dumps(market() if path == "/api/market" else replays()).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--export-replay", action="store_true", help="Build the flagship results snapshot for static hosting.")
    if parser.parse_args().export_replay:
        try:
            export_replay()
        except ValueError as error:
            parser.error(str(error))
        raise SystemExit(0)
    with ThreadingHTTPServer(("127.0.0.1", 8765), Dashboard) as server:
        server.serve_forever()
