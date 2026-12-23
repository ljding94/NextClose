"""End-to-end CLI pipeline for AI Market Arena (Season 1)."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from arena.adapters import ModelAdapter, MockAdapter, OpenRouterAdapter, SlotConfig
from arena.calendar_utils import latest_trading_day_on_or_before, recent_trading_days
from arena.data_packet import (
    build_daily_packet,
    fetch_spy_history,
    load_packet,
    mock_spy_close_map,
    save_packet,
)
from arena.prompt import PROMPT_VERSION, build_messages
from arena.scoring import score_arena, settle_prediction_record

SCHEMA_VERSION = "1.0"
DISCLAIMER = (
    "AI Market Arena is a blind daily prediction experiment for research and "
    "benchmarking only — not financial advice."
)


def default_repo_root() -> Path:
    """Resolve the repository root directory from this module's location."""
    return Path(__file__).resolve().parent.parent


def utc_now_iso() -> str:
    """Return current UTC time in canonical ISO-8601 format."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_models_config(config_path: Path) -> dict[str, Any]:
    """Load and validate `config/models.json`."""
    data = json.loads(config_path.read_text(encoding="utf-8"))
    if not isinstance(data.get("slots"), list) or not data["slots"]:
        raise ValueError(f"No model slots configured in {config_path}")
    return data


def load_all_predictions(predictions_dir: Path) -> list[dict[str, Any]]:
    """Load all `predictions/YYYY-MM-DD.json` records sorted chronologically by `as_of_date`."""
    if not predictions_dir.is_dir():
        return []
    records: list[dict[str, Any]] = []
    for path in sorted(predictions_dir.glob("*.json")):
        records.append(json.loads(path.read_text(encoding="utf-8")))
    records.sort(key=lambda r: r["as_of_date"])
    return records


def save_prediction_record(record: dict[str, Any], predictions_dir: Path) -> Path:
    """Persist a daily prediction record to `predictions/YYYY-MM-DD.json`."""
    predictions_dir.mkdir(parents=True, exist_ok=True)
    out_path = predictions_dir / f"{record['as_of_date']}.json"
    out_path.write_text(
        json.dumps(record, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return out_path


def _assign_day_number(as_of_date: str, existing_records: Sequence[dict[str, Any]]) -> int:
    """Preserve day_number when re-running an existing date, else assign next sequential day."""
    dates = sorted({r["as_of_date"] for r in existing_records} | {as_of_date})
    return dates.index(as_of_date) + 1


def _renumber_records(records: list[dict[str, Any]]) -> None:
    """Ensure sequential 1-based `day_number` in chronological `as_of_date` order."""
    records.sort(key=lambda r: r["as_of_date"])
    for idx, rec in enumerate(records, start=1):
        rec["day_number"] = idx


def settle_pending_predictions(
    predictions_dir: Path,
    *,
    spy_close_by_date: dict[str, float],
    settled_at_utc: str | None = None,
) -> list[dict[str, Any]]:
    """Settle any PENDING prediction records whose `target_date` has an available close."""
    records = load_all_predictions(predictions_dir)
    if not records:
        return []

    ts = settled_at_utc or utc_now_iso()
    updated_records: list[dict[str, Any]] = []
    for rec in records:
        status = (rec.get("settlement") or {}).get("status", "PENDING")
        target = rec["target_date"]
        if status == "PENDING" and target in spy_close_by_date:
            settled = settle_prediction_record(rec, spy_close_by_date[target], ts)
            save_prediction_record(settled, predictions_dir)
            updated_records.append(settled)
        else:
            updated_records.append(rec)
    return updated_records


def format_winner_names(names: Sequence[str]) -> str:
    """Format winner list cleanly for X post template: 'A', 'A & B', or 'A, B & C'."""
    if not names:
        return "No winners"
    if len(names) == 1:
        return f"{names[0]} +1"
    if len(names) == 2:
        return f"{names[0]} & {names[1]} +1"
    return f"{', '.join(names[:-1])} & {names[-1]} +1"


def render_x_post(
    current_record: dict[str, Any],
    all_records: Sequence[dict[str, Any]],
    scored: dict[str, Any],
    slots: Sequence[dict[str, Any]],
) -> str:
    """Render Brand Coach's Season 1 daily X post template."""
    day_num = current_record["day_number"]
    preds = current_record.get("predictions") or {}

    # Line 2: Model calls in canonical slot order
    call_parts: list[str] = []
    for slot_cfg in slots:
        sid = slot_cfg["slot"]
        display = slot_cfg["display_name"]
        pred = preds.get(sid)
        if not pred:
            continue
        arrow = "⬆️" if pred["direction"] == "UP" else "⬇️"
        call_parts.append(f"{display}: {arrow} {pred['confidence']}%")
    calls_line = " · ".join(call_parts)

    # Line 3: Most recent settled or VOID prior trading day
    prior_settled = [
        r
        for r in sorted(all_records, key=lambda x: x["as_of_date"])
        if r["as_of_date"] < current_record["as_of_date"]
        and (r.get("settlement") or {}).get("status") in ("SETTLED", "VOID")
    ]
    if not prior_settled:
        yesterday_line = "Yesterday: Season opener — awaiting first close"
    else:
        prev = prior_settled[-1]
        st = prev["settlement"]
        pct = float(st.get("actual_pct_change") or 0.0)
        if st["status"] == "VOID":
            yesterday_line = "Yesterday: SPY +0.0% → VOID (flat close)"
        else:
            winners = [
                slot_cfg["display_name"]
                for slot_cfg in slots
                if (st.get("results") or {}).get(slot_cfg["slot"], {}).get("correct") is True
            ]
            yesterday_line = f"Yesterday: SPY {pct:+.1f}% → {format_winner_names(winners)}"

    # Line 4: Ranked scoreboard + Always up baseline
    model_parts = [f"{m['display_name']} {m['wins']}" for m in scored["models"]]
    always_up = next(
        (b for b in scored["baselines"] if b["id"] == "always_up"),
        {"wins": 0},
    )
    model_parts.append(f'"Always up" {always_up["wins"]}')
    scoreboard_line = "Scoreboard: " + " · ".join(model_parts)

    lines = [
        f"🏟 AI Market Arena, Day {day_num}",
        calls_line,
        yesterday_line,
        scoreboard_line,
        "(experiment, not financial advice)",
    ]
    return "\n".join(lines) + "\n"


def build_scoreboard_payload(
    records: Sequence[dict[str, Any]],
    config: dict[str, Any],
    *,
    generated_at_utc: str | None = None,
) -> dict[str, Any]:
    """Assemble the complete `site/data/scoreboard.json` payload."""
    slots = config["slots"]
    slot_lookup = {s["slot"]: s for s in slots}
    scored = score_arena(records, slots)
    ordered = sorted(records, key=lambda r: r["as_of_date"])

    modes = {r.get("mode", "mock") for r in ordered}
    if not modes:
        overall_mode = "mock"
    elif len(modes) == 1:
        overall_mode = next(iter(modes))
    else:
        overall_mode = "mixed"

    latest_block: dict[str, Any] | None = None
    if ordered:
        last = ordered[-1]
        st = last.get("settlement") or {"status": "PENDING"}
        res_map = st.get("results") or {}
        latest_preds: list[dict[str, Any]] = []
        for slot_cfg in slots:
            sid = slot_cfg["slot"]
            p = (last.get("predictions") or {}).get(sid)
            if not p:
                continue
            r = res_map.get(sid) or {}
            latest_preds.append(
                {
                    "slot": sid,
                    "display_name": slot_cfg["display_name"],
                    "model_id": p.get("model_id", slot_cfg["model_id"]),
                    "color": slot_lookup[sid].get("color", "#64748B"),
                    "direction": p["direction"],
                    "confidence": p["confidence"],
                    "p_up": p["p_up"],
                    "reason": p["reason"],
                    "outcome": r.get("outcome", "PENDING"),
                    "correct": r.get("correct"),
                    "brier": r.get("brier"),
                }
            )
        latest_block = {
            "day_number": last.get("day_number"),
            "as_of_date": last["as_of_date"],
            "target_date": last["target_date"],
            "created_at_utc": last.get("created_at_utc"),
            "mode": last.get("mode"),
            "prompt_version": last.get("prompt_version"),
            "packet_path": last.get("packet_path"),
            "packet_sha256": last.get("packet_sha256"),
            "as_of_spy_close": last.get("as_of_spy_close"),
            "as_of_spy_pct_change": last.get("as_of_spy_pct_change"),
            "status": st.get("status", "PENDING"),
            "actual_close": st.get("actual_close"),
            "actual_pct_change": st.get("actual_pct_change"),
            "actual_direction": st.get("actual_direction"),
            "predictions": latest_preds,
        }

    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at_utc": generated_at_utc or utc_now_iso(),
        "mode": overall_mode,
        "season": config.get("season", 1),
        "season_name": config.get("season_name", "Season 1"),
        "benchmark_ticker": config.get("benchmark_ticker", "SPY"),
        "settlement_basis": config.get("settlement_basis", "adjusted_close"),
        "decision_cutoff_et": config.get("decision_cutoff_et", "16:00"),
        "prompt_version": config.get("prompt_version", PROMPT_VERSION),
        "disclaimer": DISCLAIMER,
        "summary": scored["summary"],
        "latest": latest_block,
        "models": scored["models"],
        "baselines": scored["baselines"],
        "cumulative_series": scored["cumulative_series"],
        "history": scored["history"],
        "methodology": {
            "blind_packet": (
                "All four models receive the exact same canonical JSON market packet "
                "frozen after the 4:00 PM ET close, verified by SHA-256 checksum, "
                "with temperature=0 and no web search."
            ),
            "settlement": (
                "Settled on SPY split/dividend-adjusted closing price: close_t > close_{t-1} "
                "is UP, close_t < close_{t-1} is DOWN, exact 0.00% change is VOID and "
                "excluded from all denominators and streaks."
            ),
            "brier": (
                "Confidence c in [50, 100] maps to p_up = c/100 if UP else (100 - c)/100. "
                "Brier Score = mean((p_up - y)^2) where lower is better (0.25 = coin flip). "
                "Brier Skill Score (BSS) = 1 - BS / (p_bar * (1 - p_bar)) vs. empirical up-day base rate."
            ),
            "baselines": {
                "always_up": "Predicts UP every day with p_up = 1.0.",
                "same_as_today": "Momentum baseline predicting tomorrow matches today's SPY direction.",
                "coin_flip": "Analytical 50/50 benchmark with p_up = 0.50 (exact Brier = 0.25).",
            },
        },
    }


def write_scoreboard(scoreboard: dict[str, Any], scoreboard_path: Path) -> Path:
    """Write `site/data/scoreboard.json`."""
    scoreboard_path.parent.mkdir(parents=True, exist_ok=True)
    scoreboard_path.write_text(
        json.dumps(scoreboard, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return scoreboard_path


def run_day(
    *,
    as_of: date,
    mock: bool,
    root_dir: Path,
    config_path: Path | None = None,
    adapter: ModelAdapter | None = None,
    reuse_existing_packet: bool = False,
) -> dict[str, Any]:
    """Execute one full Arena day: packet -> 4 models -> settle prior -> scoreboard -> draft."""
    cfg_path = config_path or (root_dir / "config" / "models.json")
    config = load_models_config(cfg_path)
    slots = [
        SlotConfig.from_dict(s, default_temperature=float(config.get("temperature", 0)))
        for s in config["slots"]
    ]

    packets_dir = root_dir / "data" / "packets"
    predictions_dir = root_dir / "predictions"
    drafts_dir = root_dir / "drafts"
    scoreboard_path = root_dir / "site" / "data" / "scoreboard.json"

    trading_day = latest_trading_day_on_or_before(as_of)
    existing_packet_path = packets_dir / f"{trading_day.isoformat()}.json"

    if reuse_existing_packet and existing_packet_path.is_file():
        packet = load_packet(existing_packet_path)
        packet_path = existing_packet_path
    else:
        packet = build_daily_packet(trading_day, mock=mock, base_dir=root_dir)
        packet_path = save_packet(packet, packets_dir)

    payload = packet["payload"]
    actual_as_of_date = payload["as_of_date"]
    target_date = payload["next_trading_day"]
    packet_sha256 = packet["packet_sha256"]

    # Build the exact same message list once and share across all 4 models.
    messages = build_messages(packet)

    active_adapter: ModelAdapter
    if adapter is not None:
        active_adapter = adapter
    elif mock:
        active_adapter = MockAdapter()
    else:
        active_adapter = OpenRouterAdapter(
            endpoint=str(config.get("openrouter_endpoint", "https://openrouter.ai/api/v1/chat/completions")),
            max_tokens=int(config.get("max_tokens", 2048)),
            reasoning_effort=config.get("reasoning_effort"),
            timeout_seconds=float(config.get("timeout_seconds", 60)),
        )

    now_utc = utc_now_iso()
    predictions_map: dict[str, dict[str, Any]] = {}
    for slot in slots:
        resp = active_adapter.predict(slot, messages, packet)
        predictions_map[slot.slot] = {
            "model_id": resp.model_id,
            "display_name": resp.display_name,
            "raw_model": resp.raw_model,
            "direction": resp.prediction.direction,
            "confidence": resp.prediction.confidence,
            "p_up": resp.prediction.p_up,
            "reason": resp.prediction.reason,
            "latency_ms": resp.latency_ms,
            "usage": resp.usage,
        }

    existing_records = load_all_predictions(predictions_dir)
    day_number = _assign_day_number(actual_as_of_date, existing_records)
    spy_latest = payload["spy_latest"]

    record: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "season": config.get("season", 1),
        "season_name": config.get("season_name", "Season 1"),
        "day_number": day_number,
        "as_of_date": actual_as_of_date,
        "target_date": target_date,
        "created_at_utc": now_utc,
        "mode": "mock" if mock else "live",
        "prompt_version": config.get("prompt_version", PROMPT_VERSION),
        "packet_path": str(packet_path.relative_to(root_dir)),
        "packet_sha256": packet_sha256,
        "as_of_spy_close": float(spy_latest["close"]),
        "as_of_spy_pct_change": spy_latest.get("pct_change"),
        "predictions": predictions_map,
        "settlement": {
            "status": "PENDING",
            "prev_close": float(spy_latest["close"]),
            "actual_close": None,
            "actual_pct_change": None,
            "actual_direction": None,
            "settled_at_utc": None,
            "results": {},
        },
    }
    prediction_path = save_prediction_record(record, predictions_dir)

    # Settle any prior pending predictions whose target_date is in the packet's SPY history.
    spy_close_map = {bar["date"]: float(bar["close"]) for bar in payload["spy_history"]}
    all_records = settle_pending_predictions(
        predictions_dir,
        spy_close_by_date=spy_close_map,
        settled_at_utc=now_utc,
    )
    _renumber_records(all_records)
    for rec in all_records:
        save_prediction_record(rec, predictions_dir)

    # Reload current record after any renumbering/settlement.
    current_record = next(r for r in all_records if r["as_of_date"] == actual_as_of_date)

    scoreboard = build_scoreboard_payload(all_records, config, generated_at_utc=now_utc)
    write_scoreboard(scoreboard, scoreboard_path)

    # Generate Brand Coach X draft post.
    drafts_dir.mkdir(parents=True, exist_ok=True)
    draft_path = drafts_dir / f"{actual_as_of_date}-post.txt"
    draft_text = render_x_post(
        current_record=current_record,
        all_records=all_records,
        scored=scoreboard,
        slots=config["slots"],
    )
    draft_path.write_text(draft_text, encoding="utf-8")

    return {
        "as_of_date": actual_as_of_date,
        "target_date": target_date,
        "day_number": current_record["day_number"],
        "packet_path": packet_path,
        "packet_sha256": packet_sha256,
        "prediction_path": prediction_path,
        "scoreboard_path": scoreboard_path,
        "draft_path": draft_path,
        "draft_text": draft_text,
        "scoreboard": scoreboard,
    }


def _parse_date_arg(raw: str | None) -> date:
    if not raw:
        return latest_trading_day_on_or_before(date.today())
    return date.fromisoformat(raw)


def build_cli_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m arena.pipeline",
        description="AI Market Arena (Season 1) daily blind SPY prediction pipeline.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # `run`
    run_p = sub.add_parser("run", help="Run daily data packet, predictions, settlement, and drafts.")
    mode_grp = run_p.add_mutually_exclusive_group(required=True)
    mode_grp.add_argument("--mock", action="store_true", help="Run offline deterministic mock pipeline.")
    mode_grp.add_argument("--live", action="store_true", help="Run live pipeline via OpenRouter.")
    run_p.add_argument("--date", dest="as_of_date", help="Trading date YYYY-MM-DD (default: latest trading day).")
    run_p.add_argument(
        "--seed-days",
        type=int,
        default=1,
        help="With --mock, simulate N consecutive trading days ending on --date (default: 1).",
    )
    run_p.add_argument("--root", type=Path, default=None, help="Override repository root directory.")
    run_p.add_argument("--config", type=Path, default=None, help="Override path to config/models.json.")

    # `settle`
    settle_p = sub.add_parser("settle", help="Settle pending predictions and rebuild scoreboard.")
    settle_p.add_argument("--mock", action="store_true", help="Use deterministic mock SPY closes.")
    settle_p.add_argument("--date", dest="as_of_date", help="Settle through trading date YYYY-MM-DD.")
    settle_p.add_argument("--root", type=Path, default=None, help="Override repository root directory.")
    settle_p.add_argument("--config", type=Path, default=None, help="Override path to config/models.json.")

    # `build-scoreboard`
    sb_p = sub.add_parser("build-scoreboard", help="Rebuild site/data/scoreboard.json from predictions/.")
    sb_p.add_argument("--root", type=Path, default=None, help="Override repository root directory.")
    sb_p.add_argument("--config", type=Path, default=None, help="Override path to config/models.json.")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_cli_parser()
    args = parser.parse_args(argv)
    root_dir = (args.root or default_repo_root()).resolve()
    config_path = args.config or (root_dir / "config" / "models.json")

    if args.command == "run":
        end_date = _parse_date_arg(args.as_of_date)
        seed_days = max(1, int(args.seed_days))
        if args.live and seed_days > 1:
            parser.error("--seed-days > 1 is only supported with --mock")

        dates = recent_trading_days(end_date, seed_days) if seed_days > 1 else [end_date]
        last_result: dict[str, Any] | None = None
        for d in dates:
            last_result = run_day(
                as_of=d,
                mock=bool(args.mock),
                root_dir=root_dir,
                config_path=config_path,
            )
            print(
                f"[Day {last_result['day_number']}] as_of={last_result['as_of_date']} "
                f"target={last_result['target_date']} sha256={last_result['packet_sha256'][:12]}..."
            )
        if last_result is not None:
            print(f"Scoreboard updated: {last_result['scoreboard_path']}")
            print(f"Draft written:      {last_result['draft_path']}")
            print("\n--- Draft X Post ---")
            print(last_result["draft_text"].rstrip())
        return 0

    if args.command == "settle":
        as_of = _parse_date_arg(args.as_of_date)
        predictions_dir = root_dir / "predictions"
        records = load_all_predictions(predictions_dir)
        if not records:
            print("No prediction records found to settle.")
            return 0
        earliest = date.fromisoformat(records[0]["as_of_date"])
        if args.mock:
            close_map = mock_spy_close_map(earliest, as_of)
        else:
            bars, _ = fetch_spy_history(as_of, lookback_days=60)
            close_map = {b["date"]: float(b["close"]) for b in bars}
        settled = settle_pending_predictions(predictions_dir, spy_close_by_date=close_map)
        config = load_models_config(config_path)
        sb = build_scoreboard_payload(settled, config)
        out = write_scoreboard(sb, root_dir / "site" / "data" / "scoreboard.json")
        print(f"Settled check complete. Scoreboard written to {out}")
        return 0

    if args.command == "build-scoreboard":
        config = load_models_config(config_path)
        records = load_all_predictions(root_dir / "predictions")
        sb = build_scoreboard_payload(records, config)
        out = write_scoreboard(sb, root_dir / "site" / "data" / "scoreboard.json")
        print(f"Scoreboard rebuilt: {out} ({len(records)} days)")
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
