"""End-to-end CLI pipeline for NextClose (Season 1 pre-market + evening + weekly loop)."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from arena.adapters import ModelAdapter, MockAdapter, OpenRouterAdapter, SlotConfig
from arena.calendar_utils import (
    is_holiday,
    latest_trading_day_on_or_before,
    recent_trading_days,
)
from arena.chart import (
    write_evening_chart_png,
    write_morning_chart_png,
    write_weekly_cumulative_png,
)
from arena.data_packet import (
    DEFAULT_CUTOFF_ET,
    ET_TZ,
    build_daily_packet,
    fetch_spy_history,
    load_packet,
    mock_spy_close_map,
    save_packet,
)
from arena.prompt import PROMPT_VERSION, build_messages
from arena.scoring import (
    baseline_forecasts_for_record,
    evaluate_single_forecast,
    resolve_baseline_sigma,
    score_arena,
    settle_prediction_record,
)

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
    """Settle any PENDING records whose `trade_date` has an official close."""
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


# ---------------------------------------------------------------------------
# Brand Coach v2 Plain-Words X Draft Renderers (Zero Jargon / No Main Links)
# ---------------------------------------------------------------------------


def _fmt_signed_1d(val: float, *, include_pct: bool = True) -> str:
    rounded = round(float(val), 1)
    if abs(rounded) < 1e-9:
        rounded = 0.0
    return f"{rounded:+.1f}%" if include_pct else f"{rounded:+.1f}"


def render_morning_x_post(
    record: dict[str, Any],
    slots: Sequence[dict[str, Any]],
) -> str:
    """Render plain-words morning X post (`drafts/YYYY-MM-DD-morning.txt`, <= 280 chars)."""
    day_num = record["day_number"]
    pm_pct = float(record.get("premarket_pct") or 0.0)
    preds = record.get("predictions") or {}

    lines = [
        f"NextClose · Day {day_num} ☀️",
        f"Where will the S&P 500 close today? {len(preds)} AIs called it before the bell:",
        "",
    ]
    for s_cfg in slots:
        sid = s_cfg["slot"]
        p = preds.get(sid)
        if not p:
            continue
        mu = float(p["mu_pct"])
        if len(preds) > 4:
            lines.append(f"{s_cfg['display_name']}: {_fmt_signed_1d(mu)}")
            continue
        sigma = float(p["sigma_pct"])
        lo = _fmt_signed_1d(mu - sigma, include_pct=False)
        hi = _fmt_signed_1d(mu + sigma, include_pct=False)
        lines.append(
            f"{s_cfg['display_name']}: {_fmt_signed_1d(mu)} (range {lo} to {hi})"
        )
    lines.append(f"Pre-market: {_fmt_signed_1d(pm_pct)}")
    lines.append("")
    lines.append("Not financial advice")
    return "\n".join(lines) + "\n"


def render_morning_reply_x_post(
    record: dict[str, Any],
    slots: Sequence[dict[str, Any]],
) -> str:
    """Render morning self-reply with all one-sentence reasons and live scoreboard URL."""
    preds = record.get("predictions") or {}
    lines = ["Why they called it:"]
    for s_cfg in slots:
        sid = s_cfg["slot"]
        p = preds.get(sid)
        if not p:
            continue
        reason = str(p.get("reason") or "").strip().strip('"')
        lines.append(f'{s_cfg["display_name"]}: "{reason}"')
    lines.append("Live scoreboard: nextclose.ljding.com")
    return "\n".join(lines) + "\n"


def render_evening_x_post(
    record: dict[str, Any],
    slots: Sequence[dict[str, Any]],
) -> str:
    """Render plain-words evening quote-post ranked strictly on today's single-day CRPS."""
    day_num = record["day_number"]
    pm_pct = float(record.get("premarket_pct") or 0.0)
    st = record.get("settlement") or {}
    actual_pct = float(st.get("actual_pct_change") or 0.0)
    preds = record.get("predictions") or {}
    res_map = st.get("results") or {}
    b_res_map = st.get("baseline_results") or {}

    # Compute/read today's single-day CRPS and point-estimate error for each model
    day_models: list[dict[str, Any]] = []
    for s_cfg in slots:
        sid = s_cfg["slot"]
        p = preds.get(sid)
        if not p:
            continue
        ev = res_map.get(sid)
        if not ev or ev.get("crps") is None:
            ev = evaluate_single_forecast(p["mu_pct"], p["sigma_pct"], actual_pct)
        day_models.append(
            {
                "slot": sid,
                "display_name": s_cfg["display_name"],
                "mu_pct": float(p["mu_pct"]),
                "crps": float(ev["crps"]),
                "abs_error_pct": float(ev["abs_error_pct"]),
                "in_1sigma": bool(ev["in_1sigma"]),
            }
        )

    if not day_models:
        raise ValueError(f"No model predictions available for evening post on {record['trade_date']}")

    # Rank strictly by today's single-day CRPS (lowest = best, highest = furthest)
    by_crps = sorted(day_models, key=lambda m: (m["crps"], m["abs_error_pct"], m["display_name"]))
    best = by_crps[0]
    furthest = by_crps[-1]

    # If best single-day CRPS model differs from smallest point-estimate error, use "Best overall"
    min_abs_err = min(m["abs_error_pct"] for m in day_models)
    best_is_closest_point = abs(best["abs_error_pct"] - min_abs_err) <= 1e-9
    top_label = "Closest" if best_is_closest_point else "Best overall"
    range_phrase = "inside its range" if best["in_1sigma"] else "missed its range"

    # Today's single-day pre-market holds flat CRPS
    pm_ev = b_res_map.get("premarket_flat")
    if pm_ev and pm_ev.get("crps") is not None:
        pm_crps = float(pm_ev["crps"])
    else:
        pm_b = baseline_forecasts_for_record(record)["premarket_flat"]
        pm_crps = float(evaluate_single_forecast(pm_b["mu_pct"], pm_b["sigma_pct"], actual_pct)["crps"])

    beat_count = sum(1 for m in day_models if m["crps"] < pm_crps)

    lines = [
        f"NextClose · Day {day_num} result 🔔",
        f"SPY closed {_fmt_signed_1d(actual_pct)} (pre-market was {_fmt_signed_1d(pm_pct)})",
        "",
        f"🎯 {top_label}: {best['display_name']} (called {_fmt_signed_1d(best['mu_pct'])}, {range_phrase})",
        f"😬 Furthest: {furthest['display_name']} (called {_fmt_signed_1d(furthest['mu_pct'])})",
        f'Beat "pre-market holds flat": {beat_count} of {len(day_models)} AIs',
    ]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Weekly Recap Aggregation & Rendering (`drafts/week-NN-recap.txt` + PNG)
# ---------------------------------------------------------------------------


def group_settled_weeks(records: Sequence[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Group settled prediction records chronologically by ISO calendar week."""
    settled = sorted(
        [r for r in records if (r.get("settlement") or {}).get("status") == "SETTLED"],
        key=lambda r: r["trade_date"],
    )
    groups: list[list[dict[str, Any]]] = []
    last_key: tuple[int, int] | None = None
    for rec in settled:
        iso = date.fromisoformat(rec["trade_date"]).isocalendar()
        key = (iso.year, iso.week)
        if key != last_key:
            groups.append([rec])
            last_key = key
        else:
            groups[-1].append(rec)
    return groups


def build_weekly_summary(
    week_records: Sequence[dict[str, Any]],
    slots: Sequence[dict[str, Any]],
    week_number: int,
) -> dict[str, Any]:
    """Compute weekly CRPS standings, baseline rank, MAE, range hits, and Call of the Week."""
    ordered = sorted(week_records, key=lambda r: r["trade_date"])
    if not ordered:
        raise ValueError(f"No settled records available for week {week_number}")

    scored = score_arena(ordered, slots)
    n_days = len(ordered)

    # Compounded SPY weekly Close-to-Close return
    first_prev_close = float(ordered[0]["prior_spy_close"])
    last_actual_close = float(ordered[-1]["settlement"]["actual_close"])
    spy_weekly_pct = round(((last_actual_close / first_prev_close) - 1.0) * 100.0, 4)

    # Compute exact in_1sigma counts & lowest single-day CRPS ("Call of the week")
    in_counts: dict[str, int] = {s["slot"]: 0 for s in slots}
    in_counts["premarket_flat"] = 0
    best_call: dict[str, Any] | None = None

    for rec in ordered:
        st = rec["settlement"]
        actual_pct = float(st["actual_pct_change"])
        preds = rec.get("predictions") or {}
        res_map = st.get("results") or {}
        b_res_map = st.get("baseline_results") or {}

        pm_ev = b_res_map.get("premarket_flat")
        if pm_ev is None:
            pm_b = baseline_forecasts_for_record(rec)["premarket_flat"]
            pm_ev = evaluate_single_forecast(pm_b["mu_pct"], pm_b["sigma_pct"], actual_pct)
        if pm_ev.get("in_1sigma"):
            in_counts["premarket_flat"] += 1

        for s_cfg in slots:
            sid = s_cfg["slot"]
            p = preds.get(sid)
            if not p:
                continue
            ev = res_map.get(sid) or evaluate_single_forecast(p["mu_pct"], p["sigma_pct"], actual_pct)
            if ev.get("in_1sigma"):
                in_counts[sid] += 1
            day_crps = float(ev["crps"])
            if best_call is None or day_crps < best_call["crps"]:
                best_call = {
                    "slot": sid,
                    "display_name": s_cfg["display_name"],
                    "trade_date": rec["trade_date"],
                    "crps": day_crps,
                    "reason": str(p.get("reason") or "").strip().strip('"'),
                }

    models_ranked = [
        {**m, "in_1sigma_count": in_counts.get(m["id"], 0)}
        for m in scored["models"]
    ]
    pm_base_raw = next(b for b in scored["baselines"] if b["id"] == "premarket_flat")
    pm_base = {**pm_base_raw, "in_1sigma_count": in_counts["premarket_flat"]}

    ranked_with_baseline = sorted(
        [*models_ranked, pm_base],
        key=lambda e: (
            e["mean_crps"] if e["mean_crps"] is not None else 999.0,
            e["mae_pct"] if e["mae_pct"] is not None else 999.0,
            e["display_name"],
        ),
    )
    pm_rank = next(
        idx for idx, e in enumerate(ranked_with_baseline, start=1) if e["id"] == "premarket_flat"
    )
    beat_baseline_count = sum(
        1
        for m in models_ranked
        if m["mean_crps"] is not None
        and pm_base["mean_crps"] is not None
        and m["mean_crps"] < pm_base["mean_crps"]
    )

    smallest_miss_entry = min(
        models_ranked,
        key=lambda m: (
            m["mae_pct"] if m["mae_pct"] is not None else 999.0,
            m["mean_crps"] if m["mean_crps"] is not None else 999.0,
        ),
    )
    best_range_entry = max(
        models_ranked,
        key=lambda m: (
            m["in_1sigma_count"],
            -(m["mean_crps"] if m["mean_crps"] is not None else 999.0),
        ),
    )

    return {
        "week_number": week_number,
        "start_date": ordered[0]["trade_date"],
        "end_date": ordered[-1]["trade_date"],
        "settled_days": n_days,
        "spy_weekly_pct": spy_weekly_pct,
        "models_ranked": models_ranked,
        "premarket_flat": pm_base,
        "premarket_rank": pm_rank,
        "total_ranked": len(ranked_with_baseline),
        "ranked_with_baseline": ranked_with_baseline,
        "beat_baseline_count": beat_baseline_count,
        "smallest_miss": {
            "display_name": smallest_miss_entry["display_name"],
            "mae_pct": smallest_miss_entry["mae_pct"],
        },
        "best_range": {
            "display_name": best_range_entry["display_name"],
            "count": best_range_entry["in_1sigma_count"],
            "days": n_days,
        },
        "call_of_week": best_call,
    }


def render_weekly_recap_x_post(week_summary: dict[str, Any]) -> str:
    """Render Brand Coach's exact plain-words weekly recap X draft (`drafts/week-NN-recap.txt`)."""
    medals = ["🥇", "🥈", "🥉", "4️⃣"]
    lines = [
        f"NextClose · Week {week_summary['week_number']} 📊",
        f"SPY this week: {_fmt_signed_1d(week_summary['spy_weekly_pct'])}",
        "",
        "Overall (accuracy + honest ranges):",
    ]
    for idx, m in enumerate(week_summary["models_ranked"]):
        prefix = medals[idx] if idx < len(medals) else f"{idx + 1}."
        lines.append(f"{prefix} {m['display_name']}")
    lines.append(
        f'"Pre-market holds flat": #{week_summary["premarket_rank"]} of {week_summary["total_ranked"]}'
    )
    lines.append("")

    sm = week_summary["smallest_miss"]
    br = week_summary["best_range"]
    cow = week_summary["call_of_week"]
    lines.append(f"🎯 Smallest average miss: {sm['display_name']} ({float(sm['mae_pct']):.1f} pts)")
    lines.append(f"📏 Landed inside its range: {br['display_name']} {br['count']}/{br['days']} days")
    if cow:
        lines.append(f'😮 Call of the week: {cow["display_name"]}, "{cow["reason"]}"')
    return "\n".join(lines) + "\n"


def generate_weekly_artifacts(
    all_records: Sequence[dict[str, Any]],
    slots: Sequence[dict[str, Any]],
    drafts_dir: Path,
    *,
    week_number: int | None = None,
) -> dict[str, Any]:
    """Generate `drafts/week-NN-recap.txt` and `drafts/week-NN-cumulative.png` for a settled week."""
    weeks = group_settled_weeks(all_records)
    if not weeks:
        raise ValueError("No settled trading days available to generate a weekly recap")

    target_week = week_number if week_number is not None else len(weeks)
    if target_week < 1 or target_week > len(weeks):
        raise ValueError(
            f"Requested week {target_week} out of range (available settled weeks: 1..{len(weeks)})"
        )

    week_records = weeks[target_week - 1]
    summary = build_weekly_summary(week_records, slots, target_week)
    recap_text = render_weekly_recap_x_post(summary)

    drafts_dir.mkdir(parents=True, exist_ok=True)
    recap_path = drafts_dir / f"week-{target_week:02d}-recap.txt"
    recap_path.write_text(recap_text, encoding="utf-8")
    chart_path = write_weekly_cumulative_png(summary, drafts_dir)
    return {
        "week_number": target_week,
        "summary": summary,
        "recap_path": recap_path,
        "recap_text": recap_text,
        "chart_path": chart_path,
    }


def _auto_generate_completed_weeks(
    all_records: Sequence[dict[str, Any]],
    newly_settled: Sequence[dict[str, Any]],
    slots: Sequence[dict[str, Any]],
    drafts_dir: Path,
) -> list[dict[str, Any]]:
    """Auto-generate weekly recap + PNG whenever a Friday settles or a prior week completes."""
    weeks = group_settled_weeks(all_records)
    if not weeks or not newly_settled:
        return []

    settled_dates = {r["trade_date"] for r in newly_settled}
    generated: list[dict[str, Any]] = []
    for idx, grp in enumerate(weeks, start=1):
        grp_dates = {r["trade_date"] for r in grp}
        if not (grp_dates & settled_dates):
            continue
        last_day = date.fromisoformat(grp[-1]["trade_date"])
        is_friday = last_day.weekday() == 4
        has_later_week = idx < len(weeks)
        if is_friday or has_later_week:
            generated.append(
                generate_weekly_artifacts(all_records, slots, drafts_dir, week_number=idx)
            )
    return generated


# ---------------------------------------------------------------------------
# Scoreboard Assembly & Pipeline Orchestration
# ---------------------------------------------------------------------------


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
        overall_mode = "live"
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
            "market_session": last.get("market_session", "regular_1600_et"),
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
            "vix_1d_implied_pct": last.get("vix_1d_implied_pct"),
            "trailing_20d_vol_pct": last.get("trailing_20d_vol_pct", last.get("realized_vol_20d_pct")),
            "realized_vol_20d_pct": last.get("realized_vol_20d_pct"),
            "baseline_sigma_source": last.get("baseline_sigma_source"),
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
                "premarket_flat": "Primary baseline: mu = pre-market SPY % move, sigma = VIX/√252 implied 1d vol (fallback: 20d realized vol, floor 0.20%).",
                "always_up": "Historical drift baseline: mu = +0.04% daily, sigma = VIX/√252 implied 1d vol (fallback: 20d realized vol).",
                "same_as_yesterday": "Momentum baseline: mu = yesterday's SPY % change, sigma = VIX/√252 implied 1d vol (fallback: 20d realized vol).",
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
    """Execute morning pre-market NextClose cycle, settle prior pending days, emit drafts & PNGs."""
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
    existing_prediction = predictions_dir / f"{session_date.isoformat()}.json"
    if existing_prediction.exists() and (
        not mock or json.loads(existing_prediction.read_text(encoding="utf-8")).get("mode") == "live"
    ):
        raise FileExistsError(f"Forecast already recorded for {session_date}. Use score to settle it.")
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
    vix_1d = payload.get("vix_1d_implied_pct")
    trailing_vol = float(payload.get("trailing_20d_vol_pct", payload["realized_vol_20d_pct"]))
    _, sigma_source = resolve_baseline_sigma(
        {"vix_1d_implied_pct": vix_1d, "trailing_20d_vol_pct": trailing_vol}
    )

    record: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "brand_name": config.get("brand_name", "NextClose"),
        "season": config.get("season", 1),
        "season_name": config.get("season_name", "Season 1"),
        "day_number": day_number,
        "trade_date": actual_trade_date,
        "market_session": payload.get("market_session", "regular_1600_et"),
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
        "vix_1d_implied_pct": vix_1d,
        "trailing_20d_vol_pct": trailing_vol,
        "realized_vol_20d_pct": trailing_vol,
        "baseline_sigma_source": sigma_source,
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

    # Write morning X post, self-reply, and morning PNG chart
    drafts_dir.mkdir(parents=True, exist_ok=True)
    morning_draft_path = drafts_dir / f"{actual_trade_date}-morning.txt"
    morning_draft_text = render_morning_x_post(current_record, config["slots"])
    morning_draft_path.write_text(morning_draft_text, encoding="utf-8")

    morning_reply_path = drafts_dir / f"{actual_trade_date}-morning-reply.txt"
    morning_reply_text = render_morning_reply_x_post(current_record, config["slots"])
    morning_reply_path.write_text(morning_reply_text, encoding="utf-8")

    morning_chart_path = write_morning_chart_png(current_record, config["slots"], drafts_dir)

    # Write evening X drafts & evening PNG charts for newly settled prior days
    evening_paths: list[Path] = []
    evening_chart_paths: list[Path] = []
    for srec in newly_settled:
        refreshed = next(r for r in all_records if r["trade_date"] == srec["trade_date"])
        ev_text = render_evening_x_post(refreshed, config["slots"])
        ev_path = drafts_dir / f"{refreshed['trade_date']}-evening.txt"
        ev_path.write_text(ev_text, encoding="utf-8")
        ev_chart = write_evening_chart_png(refreshed, config["slots"], drafts_dir)
        evening_paths.append(ev_path)
        evening_chart_paths.append(ev_chart)

    weekly_generated = _auto_generate_completed_weeks(
        all_records, newly_settled, config["slots"], drafts_dir
    )

    return {
        "trade_date": actual_trade_date,
        "day_number": current_record["day_number"],
        "packet_path": packet_path,
        "packet_sha256": packet_sha256,
        "prediction_path": prediction_path,
        "scoreboard_path": scoreboard_path,
        "morning_draft_path": morning_draft_path,
        "morning_draft_text": morning_draft_text,
        "morning_reply_path": morning_reply_path,
        "morning_reply_text": morning_reply_text,
        "morning_chart_path": morning_chart_path,
        "evening_draft_paths": evening_paths,
        "evening_chart_paths": evening_chart_paths,
        "weekly_generated": weekly_generated,
        "scoreboard": scoreboard,
    }


def _parse_date_arg(raw: str | None) -> date:
    if not raw:
        return datetime.now(ET_TZ).date()
    return date.fromisoformat(raw)


def _check_market_open_or_skip(target_day: date) -> bool:
    """Print clean skip message and return False if `target_day` is a NYSE holiday or weekend."""
    if is_holiday(target_day):
        print(f"US equity market closed (holiday): {target_day.isoformat()} — skipping.")
        return False
    if target_day.weekday() >= 5:
        print(f"US equity market closed (weekend): {target_day.isoformat()} — skipping.")
        return False
    return True


def build_cli_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m arena.pipeline",
        description="NextClose (Season 1) pre-market SPY probabilistic benchmark pipeline.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    run_p = sub.add_parser(
        "predict",
        aliases=["run"],
        help="Morning pre-market run (~9:10 AM ET): packet, model calls, drafts, and PNG chart.",
    )
    mode_grp = run_p.add_mutually_exclusive_group(required=True)
    mode_grp.add_argument("--mock", action="store_true", help="Run offline deterministic mock pipeline.")
    mode_grp.add_argument("--live", action="store_true", help="Run live pipeline via OpenRouter.")
    run_p.add_argument("--date", dest="trade_date", help="Trading date YYYY-MM-DD (default: today ET).")
    run_p.add_argument(
        "--seed-days",
        type=int,
        default=1,
        help="With --mock, simulate N consecutive trading days ending on --date (default: 1).",
    )
    run_p.add_argument("--root", type=Path, default=None, help="Override repository root directory.")
    run_p.add_argument("--config", type=Path, default=None, help="Override path to config/models.json.")

    settle_p = sub.add_parser(
        "score",
        aliases=["settle"],
        help="Evening scoring step (~4:15 PM ET): settle predictions, rebuild scoreboard, emit evening draft + PNG.",
    )
    settle_mode = settle_p.add_mutually_exclusive_group(required=False)
    settle_mode.add_argument("--mock", action="store_true", help="Use deterministic mock SPY closes.")
    settle_mode.add_argument("--live", action="store_true", help="Use live SPY closes (Massive/Yahoo).")
    settle_p.add_argument("--date", dest="trade_date", help="Settle through trading date YYYY-MM-DD (default: today ET).")
    settle_p.add_argument("--root", type=Path, default=None, help="Override repository root directory.")
    settle_p.add_argument("--config", type=Path, default=None, help="Override path to config/models.json.")

    weekly_p = sub.add_parser(
        "weekly",
        help="Generate weekly recap draft (drafts/week-NN-recap.txt) and cumulative PNG chart.",
    )
    weekly_p.add_argument("--week", type=int, default=None, help="1-indexed Season week number (default: latest).")
    weekly_p.add_argument("--root", type=Path, default=None, help="Override repository root directory.")
    weekly_p.add_argument("--config", type=Path, default=None, help="Override path to config/models.json.")

    sb_p = sub.add_parser("build-scoreboard", help="Rebuild site/data/scoreboard.json from predictions/.")
    sb_p.add_argument("--root", type=Path, default=None, help="Override repository root directory.")
    sb_p.add_argument("--config", type=Path, default=None, help="Override path to config/models.json.")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_cli_parser()
    args = parser.parse_args(argv)
    root_dir = (args.root or default_repo_root()).resolve()
    config_path = args.config or (root_dir / "config" / "models.json")

    if args.command in ("predict", "run"):
        end_date = _parse_date_arg(args.trade_date)
        seed_days = max(1, int(args.seed_days))
        if args.live and seed_days > 1:
            parser.error("--seed-days > 1 is only supported with --mock")

        if seed_days == 1 and not _check_market_open_or_skip(end_date):
            return 0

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
            print(f"Morning reply:      {last_result['morning_reply_path']}")
            print(f"Morning chart PNG:  {last_result['morning_chart_path']}")
            print("\n--- Morning X Draft ---")
            print(last_result["morning_draft_text"].rstrip())
        return 0

    if args.command in ("score", "settle"):
        as_of = _parse_date_arg(args.trade_date)
        if not _check_market_open_or_skip(as_of):
            return 0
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
            ev_text = render_evening_x_post(srec, config["slots"])
            ev_path = drafts_dir / f"{srec['trade_date']}-evening.txt"
            ev_path.write_text(ev_text, encoding="utf-8")
            chart_path = write_evening_chart_png(srec, config["slots"], drafts_dir)
            print(f"Settled {srec['trade_date']}: {ev_path} & {chart_path}")
            print("\n--- Evening X Draft ---")
            print(ev_text.rstrip())
        weekly_res = _auto_generate_completed_weeks(
            all_records, newly_settled, config["slots"], drafts_dir
        )
        for w in weekly_res:
            print(f"Weekly recap: {w['recap_path']} & {w['chart_path']}")
        print(f"Scoreboard written to {out}")
        return 0

    if args.command == "weekly":
        config = load_models_config(config_path)
        records = load_all_predictions(root_dir / "predictions")
        res = generate_weekly_artifacts(
            records, config["slots"], root_dir / "drafts", week_number=args.week
        )
        print(f"Weekly recap written: {res['recap_path']}")
        print(f"Weekly chart PNG:     {res['chart_path']}")
        print("\n--- Weekly Recap X Draft ---")
        print(res["recap_text"].rstrip())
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
