"""End-to-end CLI pipeline for NextClose (Season 1 pre-market + evening scoring loop)."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from arena.adapters import ModelAdapter, MockAdapter, OpenRouterAdapter, SlotConfig
from arena.calendar_utils import latest_trading_day_on_or_before, recent_trading_days
from arena.chart import write_daily_error_bar_chart
from arena.data_packet import (
    DEFAULT_CUTOFF_ET,
    build_daily_packet,
    fetch_spy_history,
    load_packet,
    mock_spy_close_map,
    save_packet,
)
from arena.prompt import PROMPT_VERSION, build_messages
from arena.scoring import score_arena, settle_prediction_record

SCHEMA_VERSION = "2.0"
DISCLAIMER = (
    "NextClose is an experimental blind AI market-forecasting benchmark for research "
    "and evaluation only — not financial advice."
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
    """Load all `predictions/YYYY-MM-DD.json` records sorted chronologically by `trade_date`."""
    if not predictions_dir.is_dir():
        return []
    records: list[dict[str, Any]] = []
    for path in sorted(predictions_dir.glob("*.json")):
        records.append(json.loads(path.read_text(encoding="utf-8")))
    records.sort(key=lambda r: r["trade_date"])
    return records


def save_prediction_record(record: dict[str, Any], predictions_dir: Path) -> Path:
    """Persist a daily prediction record to `predictions/YYYY-MM-DD.json`."""
    predictions_dir.mkdir(parents=True, exist_ok=True)
    out_path = predictions_dir / f"{record['trade_date']}.json"
    out_path.write_text(
        json.dumps(record, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return out_path


def _assign_day_number(trade_date: str, existing_records: Sequence[dict[str, Any]]) -> int:
    dates = sorted({r["trade_date"] for r in existing_records} | {trade_date})
    return dates.index(trade_date) + 1


def _renumber_records(records: list[dict[str, Any]]) -> None:
    records.sort(key=lambda r: r["trade_date"])
    for idx, rec in enumerate(records, start=1):
        rec["day_number"] = idx


def settle_pending_predictions(
    predictions_dir: Path,
    *,
    spy_close_by_date: dict[str, float],
    settled_at_utc: str | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Settle any PENDING records whose `trade_date` has an official close; return `(all, newly_settled)`."""
    records = load_all_predictions(predictions_dir)
    if not records:
        return [], []

    ts = settled_at_utc or utc_now_iso()
    updated_records: list[dict[str, Any]] = []
    newly_settled: list[dict[str, Any]] = []
    for rec in records:
        status = (rec.get("settlement") or {}).get("status", "PENDING")
        td = rec["trade_date"]
        if status == "PENDING" and td in spy_close_by_date:
            settled = settle_prediction_record(rec, spy_close_by_date[td], ts)
            save_prediction_record(settled, predictions_dir)
            updated_records.append(settled)
            newly_settled.append(settled)
        else:
            updated_records.append(rec)
    return updated_records, newly_settled


def render_morning_x_post(
    record: dict[str, Any],
    slots: Sequence[dict[str, Any]],
) -> str:
    """Render ready-to-paste morning (~9:10 AM ET) X draft (`drafts/YYYY-MM-DD-morning.txt`)."""
    day_num = record["day_number"]
    trade_date = record["trade_date"]
    pm_pct = float(record.get("premarket_pct") or 0.0)
    vol_20d = float(record.get("realized_vol_20d_pct") or 0.0)
    preds = record.get("predictions") or {}

    lines = [
        f"NextClose · Day {day_num} ({trade_date}, 9:10 ET)",
        f"Pre-mkt SPY: {pm_pct:+.2f}% (20d vol {vol_20d:.2f}%)",
    ]
    for s_cfg in slots:
        sid = s_cfg["slot"]
        p = preds.get(sid)
        if not p:
            continue
        p_up_pct = round(float(p["implied_p_up"]) * 100)
        lines.append(
            f"{s_cfg['display_name']}: {p['mu_pct']:+.2f}% ± {p['sigma_pct']:.2f}% (p↑ {p_up_pct}%)"
        )
    lines.append("nextclose.ljding.com · experiment, not financial advice")
    return "\n".join(lines) + "\n"


def render_evening_x_post(
    record: dict[str, Any],
    scored: dict[str, Any],
    slots: Sequence[dict[str, Any]],
) -> str:
    """Render ready-to-paste evening (~4:15 PM ET) X draft (`drafts/YYYY-MM-DD-evening.txt`)."""
    day_num = record["day_number"]
    trade_date = record["trade_date"]
    pm_pct = float(record.get("premarket_pct") or 0.0)
    st = record.get("settlement") or {}
    actual_pct = float(st.get("actual_pct_change") or 0.0)
    res_map = st.get("results") or {}

    # Find best model of the day (lowest CRPS)
    day_rank = []
    for s_cfg in slots:
        sid = s_cfg["slot"]
        ev = res_map.get(sid)
        if ev and ev.get("crps") is not None:
            day_rank.append((float(ev["crps"]), s_cfg["display_name"], bool(ev.get("in_1sigma"))))
    day_rank.sort(key=lambda item: (item[0], item[1]))

    if day_rank:
        best_crps, best_name, in_band = day_rank[0]
        band_note = "in 1σ" if in_band else "out of 1σ"
        best_line = f"Best today: {best_name} (CRPS {best_crps:.3f}, {band_note})"
    else:
        best_line = "Best today: —"

    # Season CRPS standings + Pre-market flat baseline
    standings_parts: list[str] = []
    for m in scored["models"]:
        val = f"{m['mean_crps']:.3f}" if m["mean_crps"] is not None else "—"
        standings_parts.append(f"{m['display_name']} {val}")
    pm_base = next((b for b in scored["baselines"] if b["id"] == "premarket_flat"), None)
    if pm_base and pm_base.get("mean_crps") is not None:
        standings_parts.append(f"Flat {pm_base['mean_crps']:.3f}")

    lines = [
        f"NextClose · Day {day_num} Close ({trade_date})",
        f"SPY Close-to-Close: {actual_pct:+.2f}% (Pre-mkt {pm_pct:+.2f}%)",
        best_line,
        "CRPS: " + " · ".join(standings_parts),
        "nextclose.ljding.com · experiment, not financial advice",
    ]
    return "\n".join(lines) + "\n"


def build_scoreboard_payload(
    records: Sequence[dict[str, Any]],
    config: dict[str, Any],
    *,
    generated_at_utc: str | None = None,
) -> dict[str, Any]:
    """Assemble the complete `site/data/scoreboard.json` payload for NextClose."""
    slots = config["slots"]
    slot_lookup = {s["slot"]: s for s in slots}
    scored = score_arena(records, slots)
    ordered = sorted(records, key=lambda r: r["trade_date"])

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
        for s_cfg in slots:
            sid = s_cfg["slot"]
            p = (last.get("predictions") or {}).get(sid)
            if not p:
                continue
            ev = res_map.get(sid) or {}
            latest_preds.append(
                {
                    "slot": sid,
                    "display_name": s_cfg["display_name"],
                    "model_id": p.get("model_id", s_cfg["model_id"]),
                    "color": slot_lookup[sid].get("color", "#64748B"),
                    "mu_pct": p["mu_pct"],
                    "sigma_pct": p["sigma_pct"],
                    "implied_p_up": p["implied_p_up"],
                    "implied_direction": p["implied_direction"],
                    "reason": p["reason"],
                    "crps": ev.get("crps"),
                    "abs_error_pct": ev.get("abs_error_pct"),
                    "in_1sigma": ev.get("in_1sigma"),
                    "directional_outcome": ev.get("directional_outcome", "PENDING"),
                }
            )
        latest_block = {
            "day_number": last.get("day_number"),
            "trade_date": last["trade_date"],
            "prior_close_date": last.get("prior_close_date"),
            "cutoff_et": last.get("cutoff_et"),
            "cutoff_utc": last.get("cutoff_utc"),
            "created_at_utc": last.get("created_at_utc"),
            "mode": last.get("mode"),
            "prompt_version": last.get("prompt_version"),
            "packet_path": last.get("packet_path"),
            "packet_sha256": last.get("packet_sha256"),
            "prior_spy_close": last.get("prior_spy_close"),
            "prior_spy_pct_change": last.get("prior_spy_pct_change"),
            "premarket_pct": last.get("premarket_pct"),
            "premarket_source": last.get("premarket_source"),
            "realized_vol_20d_pct": last.get("realized_vol_20d_pct"),
            "status": st.get("status", "PENDING"),
            "actual_close": st.get("actual_close"),
            "actual_pct_change": st.get("actual_pct_change"),
            "actual_direction": st.get("actual_direction"),
            "predictions": latest_preds,
        }

    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at_utc": generated_at_utc or utc_now_iso(),
        "brand_name": config.get("brand_name", "NextClose"),
        "site_url": config.get("site_url", "https://nextclose.ljding.com"),
        "mode": overall_mode,
        "season": config.get("season", 1),
        "season_name": config.get("season_name", "Season 1"),
        "benchmark_ticker": config.get("benchmark_ticker", "SPY"),
        "target_metric": config.get("target_metric", "close_to_close_pct"),
        "settlement_basis": config.get("settlement_basis", "adjusted_close"),
        "morning_cutoff_et": config.get("morning_cutoff_et", DEFAULT_CUTOFF_ET),
        "evening_settle_et": config.get("evening_settle_et", "16:15"),
        "prompt_version": config.get("prompt_version", PROMPT_VERSION),
        "disclaimer": DISCLAIMER,
        "summary": scored["summary"],
        "latest": latest_block,
        "models": scored["models"],
        "baselines": scored["baselines"],
        "cumulative_crps_series": scored["cumulative_crps_series"],
        "history": scored["history"],
        "methodology": {
            "premarket_loop": (
                "Frozen daily pre-market packet locked at 9:10 AM ET (after 8:30 AM ET macro "
                "releases, before the 9:30 AM ET open) with SHA-256 verification and strict "
                "RSS look-ahead filtering (published_utc <= cutoff_utc). Settled after 4:00 PM ET "
                "on SPY adjusted Close-to-Close % change."
            ),
            "continuous_output": (
                "Each model outputs a Gaussian forecast N(mu_pct, sigma_pct^2) where mu_pct is "
                "the expected SPY Close-to-Close % change and sigma_pct is a symmetric +/-1-sigma "
                "(~68.3%) interval half-width. Directional p(UP) = Phi(mu / sigma) is derived."
            ),
            "crps_scoring": (
                "Primary score is closed-form Gaussian CRPS in % points (lower is better). "
                "CRPS Skill Score (CRPSS) = 1 - CRPS_model / CRPS_premarket_flat measures skill "
                "over the pre-market random-walk baseline. Secondary metrics: MAE, +/-1-sigma "
                "coverage (target 68.3%), mean sigma, and derived directional hit rate."
            ),
            "baselines": {
                "premarket_flat": "Primary baseline: mu = pre-market SPY % move, sigma = 20d realized vol (floor 0.20%).",
                "always_up": "Historical drift baseline: mu = +0.04% daily, sigma = 20d realized vol.",
                "same_as_yesterday": "Momentum baseline: mu = yesterday's SPY % change, sigma = 20d realized vol.",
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
    trade_date: date,
    mock: bool,
    root_dir: Path,
    config_path: Path | None = None,
    adapter: ModelAdapter | None = None,
    reuse_existing_packet: bool = False,
) -> dict[str, Any]:
    """Execute morning pre-market NextClose cycle (plus settle any prior pending days)."""
    cfg_path = config_path or (root_dir / "config" / "models.json")
    config = load_models_config(cfg_path)
    slots = [
        SlotConfig.from_dict(s, default_temperature=float(config.get("temperature", 0)))
        for s in config["slots"]
    ]
    cutoff_et = str(config.get("morning_cutoff_et", DEFAULT_CUTOFF_ET))

    packets_dir = root_dir / "data" / "packets"
    predictions_dir = root_dir / "predictions"
    drafts_dir = root_dir / "drafts"
    scoreboard_path = root_dir / "site" / "data" / "scoreboard.json"

    session_date = latest_trading_day_on_or_before(trade_date)
    existing_packet_path = packets_dir / f"{session_date.isoformat()}.json"

    if reuse_existing_packet and existing_packet_path.is_file():
        packet = load_packet(existing_packet_path)
        packet_path = existing_packet_path
    else:
        packet = build_daily_packet(
            session_date, mock=mock, cutoff_et=cutoff_et, base_dir=root_dir
        )
        packet_path = save_packet(packet, packets_dir)

    payload = packet["payload"]
    actual_trade_date = payload["trade_date"]
    packet_sha256 = packet["packet_sha256"]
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
            "mu_pct": resp.prediction.mu_pct,
            "sigma_pct": resp.prediction.sigma_pct,
            "implied_p_up": resp.prediction.implied_p_up,
            "implied_direction": resp.prediction.implied_direction,
            "reason": resp.prediction.reason,
            "latency_ms": resp.latency_ms,
            "usage": resp.usage,
        }

    existing_records = load_all_predictions(predictions_dir)
    day_number = _assign_day_number(actual_trade_date, existing_records)
    prior_bar = payload["spy_prior_close"]
    pm_info = payload["spy_premarket"]

    record: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "brand_name": config.get("brand_name", "NextClose"),
        "season": config.get("season", 1),
        "season_name": config.get("season_name", "Season 1"),
        "day_number": day_number,
        "trade_date": actual_trade_date,
        "prior_close_date": payload["prior_close_date"],
        "cutoff_et": payload["cutoff_et"],
        "cutoff_utc": payload["cutoff_utc"],
        "created_at_utc": now_utc,
        "mode": "mock" if mock else "live",
        "prompt_version": config.get("prompt_version", PROMPT_VERSION),
        "packet_path": str(packet_path.relative_to(root_dir)),
        "packet_sha256": packet_sha256,
        "prior_spy_close": float(prior_bar["close"]),
        "prior_spy_pct_change": prior_bar.get("pct_change"),
        "premarket_pct": float(pm_info["premarket_pct"]),
        "premarket_source": pm_info["premarket_source"],
        "premarket_snapshot_utc": pm_info["snapshot_utc"],
        "realized_vol_20d_pct": float(payload["realized_vol_20d_pct"]),
        "predictions": predictions_map,
        "settlement": {
            "status": "PENDING",
            "prev_close": float(prior_bar["close"]),
            "actual_close": None,
            "actual_pct_change": None,
            "actual_direction": None,
            "settled_at_utc": None,
            "results": {},
            "baseline_results": {},
        },
    }
    prediction_path = save_prediction_record(record, predictions_dir)

    # Settle any prior pending predictions whose trade_date is already in spy_history
    spy_close_map = {bar["date"]: float(bar["close"]) for bar in payload["spy_history"]}
    all_records, newly_settled = settle_pending_predictions(
        predictions_dir,
        spy_close_by_date=spy_close_map,
        settled_at_utc=now_utc,
    )
    _renumber_records(all_records)
    for rec in all_records:
        save_prediction_record(rec, predictions_dir)

    current_record = next(r for r in all_records if r["trade_date"] == actual_trade_date)
    scoreboard = build_scoreboard_payload(all_records, config, generated_at_utc=now_utc)
    write_scoreboard(scoreboard, scoreboard_path)

    # Write morning X draft + morning error-bar SVG chart for today
    drafts_dir.mkdir(parents=True, exist_ok=True)
    morning_draft_path = drafts_dir / f"{actual_trade_date}-morning.txt"
    morning_draft_text = render_morning_x_post(current_record, config["slots"])
    morning_draft_path.write_text(morning_draft_text, encoding="utf-8")
    chart_path = write_daily_error_bar_chart(current_record, config["slots"], drafts_dir)

    # Also write evening X drafts + settled error-bar charts for any newly settled prior days
    evening_paths: list[Path] = []
    for srec in newly_settled:
        refreshed = next(r for r in all_records if r["trade_date"] == srec["trade_date"])
        ev_text = render_evening_x_post(refreshed, scoreboard, config["slots"])
        ev_path = drafts_dir / f"{refreshed['trade_date']}-evening.txt"
        ev_path.write_text(ev_text, encoding="utf-8")
        write_daily_error_bar_chart(refreshed, config["slots"], drafts_dir)
        evening_paths.append(ev_path)

    return {
        "trade_date": actual_trade_date,
        "day_number": current_record["day_number"],
        "packet_path": packet_path,
        "packet_sha256": packet_sha256,
        "prediction_path": prediction_path,
        "scoreboard_path": scoreboard_path,
        "morning_draft_path": morning_draft_path,
        "morning_draft_text": morning_draft_text,
        "evening_draft_paths": evening_paths,
        "chart_path": chart_path,
        "scoreboard": scoreboard,
    }


def _parse_date_arg(raw: str | None) -> date:
    if not raw:
        return latest_trading_day_on_or_before(date.today())
    return date.fromisoformat(raw)


def build_cli_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m arena.pipeline",
        description="NextClose (Season 1) pre-market SPY probabilistic benchmark pipeline.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    run_p = sub.add_parser("run", help="Run morning pre-market packet, predictions, and drafts.")
    mode_grp = run_p.add_mutually_exclusive_group(required=True)
    mode_grp.add_argument("--mock", action="store_true", help="Run offline deterministic mock pipeline.")
    mode_grp.add_argument("--live", action="store_true", help="Run live pipeline via OpenRouter.")
    run_p.add_argument("--date", dest="trade_date", help="Trading date YYYY-MM-DD (default: latest trading day).")
    run_p.add_argument(
        "--seed-days",
        type=int,
        default=1,
        help="With --mock, simulate N consecutive trading days ending on --date (default: 1).",
    )
    run_p.add_argument("--root", type=Path, default=None, help="Override repository root directory.")
    run_p.add_argument("--config", type=Path, default=None, help="Override path to config/models.json.")

    settle_p = sub.add_parser("settle", help="Evening scoring step: settle predictions, rebuild scoreboard, emit evening draft + chart.")
    settle_p.add_argument("--mock", action="store_true", help="Use deterministic mock SPY closes.")
    settle_p.add_argument("--date", dest="trade_date", help="Settle through trading date YYYY-MM-DD.")
    settle_p.add_argument("--root", type=Path, default=None, help="Override repository root directory.")
    settle_p.add_argument("--config", type=Path, default=None, help="Override path to config/models.json.")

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
        end_date = _parse_date_arg(args.trade_date)
        seed_days = max(1, int(args.seed_days))
        if args.live and seed_days > 1:
            parser.error("--seed-days > 1 is only supported with --mock")

        dates = recent_trading_days(end_date, seed_days) if seed_days > 1 else [end_date]
        last_result: dict[str, Any] | None = None
        for d in dates:
            last_result = run_day(
                trade_date=d,
                mock=bool(args.mock),
                root_dir=root_dir,
                config_path=config_path,
            )
            print(
                f"[Day {last_result['day_number']}] trade_date={last_result['trade_date']} "
                f"sha256={last_result['packet_sha256'][:12]}..."
            )
        if last_result is not None:
            print(f"Scoreboard updated: {last_result['scoreboard_path']}")
            print(f"Morning draft:      {last_result['morning_draft_path']}")
            print(f"Chart SVG:          {last_result['chart_path']}")
            print("\n--- Morning X Draft ---")
            print(last_result["morning_draft_text"].rstrip())
        return 0

    if args.command == "settle":
        as_of = _parse_date_arg(args.trade_date)
        predictions_dir = root_dir / "predictions"
        drafts_dir = root_dir / "drafts"
        records = load_all_predictions(predictions_dir)
        if not records:
            print("No prediction records found to settle.")
            return 0
        earliest = date.fromisoformat(records[0]["trade_date"])
        if args.mock:
            close_map = mock_spy_close_map(earliest, as_of)
        else:
            bars, _ = fetch_spy_history(as_of, lookback_days=60)
            close_map = {b["date"]: float(b["close"]) for b in bars}
        all_records, newly_settled = settle_pending_predictions(
            predictions_dir, spy_close_by_date=close_map
        )
        config = load_models_config(config_path)
        sb = build_scoreboard_payload(all_records, config)
        out = write_scoreboard(sb, root_dir / "site" / "data" / "scoreboard.json")
        drafts_dir.mkdir(parents=True, exist_ok=True)
        for srec in newly_settled:
            ev_text = render_evening_x_post(srec, sb, config["slots"])
            ev_path = drafts_dir / f"{srec['trade_date']}-evening.txt"
            ev_path.write_text(ev_text, encoding="utf-8")
            chart_path = write_daily_error_bar_chart(srec, config["slots"], drafts_dir)
            print(f"Settled {srec['trade_date']}: {ev_path} & {chart_path}")
            print("\n--- Evening X Draft ---")
            print(ev_text.rstrip())
        print(f"Scoreboard written to {out}")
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
