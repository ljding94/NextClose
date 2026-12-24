"""Continuous probabilistic scoring engine for NextClose (Season 1).

Primary metric — Closed-form Gaussian CRPS (lower is better, in % points):
  CRPS(N(mu, sigma^2), y) = sigma * (z * (2 * Phi(z) - 1) + 2 * phi(z) - 1 / sqrt(pi))
  where z = (y - mu) / sigma.

CRPS Skill Score (CRPSS):
  CRPSS = 1 - mean_crps_model / mean_crps_premarket_flat
  Positive CRPSS means the model outperforms the pre-market random-walk baseline.

Secondary metrics:
  - MAE: mean(|y - mu|) in % points
  - +/-1-sigma Coverage: mean(|y - mu| <= sigma) (Gaussian target ~68.3%)
  - Mean sigma: mean(sigma) average uncertainty half-width
  - Derived Directional Hit Rate: sign(mu) == sign(y), excluding exact 0.00% actual
    or mu == 0.0.

Anti-freebie baselines (all anchored to VIX 1-day implied vol = VIX / sqrt(252) when
available, falling back to trailing 20-day realized SPY volatility, floor 0.20%):
  1. premarket_flat ("Pre-market holds flat") — Primary baseline: mu = premarket_pct
  2. always_up ("Always Up / Historical Drift"): mu = +0.04%
  3. same_as_yesterday ("Same as Yesterday"): mu = prior_spy_pct_change
"""

from __future__ import annotations

import math
from typing import Any, Sequence

from arena.prompt import derive_directional_fields, normal_cdf, normal_pdf

FLAT_TOLERANCE = 1e-12
SIGMA_FLOOR_PCT = 0.20
ALWAYS_UP_DRIFT_PCT = 0.04
TARGET_1SIGMA_COVERAGE = 0.682689


def compute_close_to_close_pct(prev_close: float, actual_close: float) -> float:
    """Compute official adjusted Close-to-Close percentage change."""
    if prev_close <= 0:
        raise ValueError(f"prev_close must be positive, got {prev_close}")
    return round(((float(actual_close) / float(prev_close)) - 1.0) * 100.0, 4)


def gaussian_crps(mu_pct: float, sigma_pct: float, actual_pct: float) -> float:
    """Closed-form Continuous Ranked Probability Score for N(mu_pct, sigma_pct^2)."""
    sigma = float(sigma_pct)
    if sigma <= 0:
        raise ValueError(f"sigma_pct must be strictly positive, got {sigma_pct}")
    z = (float(actual_pct) - float(mu_pct)) / sigma
    phi = normal_pdf(z)
    cdf = normal_cdf(z)
    crps = sigma * (z * (2.0 * cdf - 1.0) + 2.0 * phi - (1.0 / math.sqrt(math.pi)))
    return max(0.0, crps)


def compute_crpss(
    mean_crps: float | None,
    baseline_mean_crps: float | None,
) -> float | None:
    """Compute CRPS Skill Score: 1 - mean_crps / baseline_mean_crps."""
    if mean_crps is None or baseline_mean_crps is None or baseline_mean_crps <= 1e-15:
        return None
    return round(1.0 - (float(mean_crps) / float(baseline_mean_crps)), 6)


def compute_streak(win_flags: Sequence[bool]) -> tuple[int, str]:
    """Return signed directional streak integer and label (e.g. (+3, 'W3') or (-2, 'L2'))."""
    if not win_flags:
        return 0, "—"
    last = bool(win_flags[-1])
    count = 0
    for flag in reversed(win_flags):
        if bool(flag) == last:
            count += 1
        else:
            break
    return (count, f"W{count}") if last else (-count, f"L{count}")


def evaluate_single_forecast(
    mu_pct: float,
    sigma_pct: float,
    actual_pct: float,
) -> dict[str, Any]:
    """Score one continuous forecast (mu_pct, sigma_pct) against realized actual_pct."""
    mu = float(mu_pct)
    sigma = float(sigma_pct)
    y = float(actual_pct)
    abs_err = abs(y - mu)
    crps = gaussian_crps(mu, sigma, y)
    in_1sigma = abs_err <= (sigma + FLAT_TOLERANCE)

    if abs(y) <= FLAT_TOLERANCE or abs(mu) <= FLAT_TOLERANCE:
        dir_correct: bool | None = None
        dir_outcome = "EXCLUDED"
    else:
        dir_correct = (mu > 0 and y > 0) or (mu < 0 and y < 0)
        dir_outcome = "HIT" if dir_correct else "MISS"

    return {
        "crps": round(crps, 6),
        "abs_error_pct": round(abs_err, 4),
        "in_1sigma": bool(in_1sigma),
        "z_score": round((y - mu) / sigma, 4),
        "directional_correct": dir_correct,
        "directional_outcome": dir_outcome,
    }


def resolve_baseline_sigma(record: dict[str, Any]) -> tuple[float, str]:
    """Return `(sigma_pct, sigma_source)`: VIX/sqrt(252) primary, trailing 20d vol fallback (floor 0.20%)."""
    vix_1d = record.get("vix_1d_implied_pct")
    if vix_1d is not None and float(vix_1d) > 0:
        return round(max(float(vix_1d), SIGMA_FLOOR_PCT), 4), "vix_1d_implied"

    trailing = (
        record.get("trailing_20d_vol_pct")
        if record.get("trailing_20d_vol_pct") is not None
        else record.get("realized_vol_20d_pct")
    )
    sigma = max(float(trailing if trailing is not None else 0.90), SIGMA_FLOOR_PCT)
    return round(sigma, 4), "trailing_20d_vol"


def baseline_forecasts_for_record(record: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Construct the 3 anti-freebie continuous baseline forecasts for a trading day."""
    sigma, sigma_source = resolve_baseline_sigma(record)

    premarket_pct = round(float(record.get("premarket_pct") or 0.0), 4)
    prior_pct = record.get("prior_spy_pct_change")
    same_yest_mu = round(float(prior_pct), 4) if prior_pct is not None else 0.0

    vol_label = "VIX/√252 implied 1d vol" if sigma_source == "vix_1d_implied" else "trailing 20d realized vol"
    specs = {
        "premarket_flat": {
            "display_name": "Pre-market holds flat",
            "model_id": "baseline/premarket-flat",
            "mu_pct": premarket_pct,
            "sigma_pct": sigma,
            "sigma_source": sigma_source,
            "note": f"Primary baseline: mu = 9:10 AM ET pre-market SPY % move, sigma = {vol_label}.",
        },
        "always_up": {
            "display_name": "Always Up (+0.04%)",
            "model_id": "baseline/always-up",
            "mu_pct": ALWAYS_UP_DRIFT_PCT,
            "sigma_pct": sigma,
            "sigma_source": sigma_source,
            "note": f"Historical equity drift baseline: mu = +0.04% daily, sigma = {vol_label}.",
        },
        "same_as_yesterday": {
            "display_name": "Same as Yesterday",
            "model_id": "baseline/same-as-yesterday",
            "mu_pct": same_yest_mu,
            "sigma_pct": sigma,
            "sigma_source": sigma_source,
            "note": f"Momentum baseline: mu = yesterday's SPY Close-to-Close % change, sigma = {vol_label}.",
        },
    }
    for entry in specs.values():
        p_up, direction = derive_directional_fields(entry["mu_pct"], entry["sigma_pct"])
        entry["implied_p_up"] = p_up
        entry["implied_direction"] = direction
    return specs


def settle_prediction_record(
    record: dict[str, Any],
    actual_close: float,
    settled_at_utc: str,
) -> dict[str, Any]:
    """Settle a NextClose prediction record against today's official adjusted SPY close."""
    prev_close = float(record["prior_spy_close"])
    actual_pct = compute_close_to_close_pct(prev_close, actual_close)
    if abs(actual_pct) <= FLAT_TOLERANCE:
        actual_direction = "FLAT"
    elif actual_pct > 0:
        actual_direction = "UP"
    else:
        actual_direction = "DOWN"

    per_slot_results: dict[str, dict[str, Any]] = {}
    for slot_id, pred in (record.get("predictions") or {}).items():
        per_slot_results[slot_id] = evaluate_single_forecast(
            pred["mu_pct"], pred["sigma_pct"], actual_pct
        )

    baseline_results: dict[str, dict[str, Any]] = {}
    for b_id, b_pred in baseline_forecasts_for_record(record).items():
        res = evaluate_single_forecast(b_pred["mu_pct"], b_pred["sigma_pct"], actual_pct)
        baseline_results[b_id] = {
            "mu_pct": b_pred["mu_pct"],
            "sigma_pct": b_pred["sigma_pct"],
            "sigma_source": b_pred["sigma_source"],
            **res,
        }

    updated = dict(record)
    updated["settlement"] = {
        "status": "SETTLED",
        "prev_close": round(prev_close, 4),
        "actual_close": round(float(actual_close), 4),
        "actual_pct_change": actual_pct,
        "actual_direction": actual_direction,
        "settled_at_utc": settled_at_utc,
        "results": per_slot_results,
        "baseline_results": baseline_results,
    }
    return updated


def _build_entry_metrics(
    *,
    entry_id: str,
    display_name: str,
    kind: str,
    model_id: str | None,
    color: str,
    crps_values: list[float],
    abs_errors: list[float],
    in_1sigma_flags: list[bool],
    sigmas: list[float],
    dir_win_flags: list[bool],
    dir_excluded: int,
    baseline_mean_crps: float | None,
    note: str | None = None,
) -> dict[str, Any]:
    settled = len(crps_values)
    mean_crps = round(sum(crps_values) / settled, 6) if settled > 0 else None
    crpss = compute_crpss(mean_crps, baseline_mean_crps)
    mae_pct = round(sum(abs_errors) / settled, 4) if settled > 0 else None
    coverage = round(sum(1 for f in in_1sigma_flags if f) / settled, 6) if settled > 0 else None
    mean_sigma = round(sum(sigmas) / len(sigmas), 4) if sigmas else None

    dir_wins = sum(1 for w in dir_win_flags if w)
    dir_losses = sum(1 for w in dir_win_flags if not w)
    dir_eval = dir_wins + dir_losses
    dir_hit_rate = round(dir_wins / dir_eval, 6) if dir_eval > 0 else None
    streak, streak_label = compute_streak(dir_win_flags)

    return {
        "id": entry_id,
        "display_name": display_name,
        "kind": kind,
        "model_id": model_id,
        "color": color,
        "settled": settled,
        "mean_crps": mean_crps,
        "crpss": crpss,
        "mae_pct": mae_pct,
        "coverage_1sigma": coverage,
        "mean_sigma_pct": mean_sigma,
        "dir_wins": dir_wins,
        "dir_losses": dir_losses,
        "dir_excluded": dir_excluded,
        "directional_hit_rate": dir_hit_rate,
        "streak": streak,
        "streak_label": streak_label,
        "note": note,
    }


def score_arena(
    prediction_records: Sequence[dict[str, Any]],
    slots: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    """Compute full NextClose Season 1 CRPS leaderboard, 3 baselines, trajectories, and history."""
    ordered = sorted(prediction_records, key=lambda r: r["trade_date"])

    settled_days = 0
    pending_days = 0
    flat_actual_days = 0
    realized_abs_moves: list[float] = []

    def _new_acc() -> dict[str, Any]:
        return {
            "crps": [],
            "abs_err": [],
            "in_1sigma": [],
            "sigmas": [],
            "dir_wins": [],
            "dir_excluded": 0,
        }

    model_acc: dict[str, dict[str, Any]] = {s["slot"]: _new_acc() for s in slots}
    baseline_ids = ("premarket_flat", "always_up", "same_as_yesterday")
    baseline_acc: dict[str, dict[str, Any]] = {bid: _new_acc() for bid in baseline_ids}
    baseline_meta = {
        "premarket_flat": {
            "display_name": "Pre-market holds flat",
            "model_id": "baseline/premarket-flat",
            "color": "#94A3B8",
            "note": "Primary baseline: mu = pre-market SPY % move, sigma = VIX/√252 implied 1d vol (fallback: 20d vol, floor 0.20%).",
        },
        "always_up": {
            "display_name": "Always Up (+0.04%)",
            "model_id": "baseline/always-up",
            "color": "#64748B",
            "note": "Historical daily drift baseline: mu = +0.04%, sigma = VIX/√252 implied 1d vol (fallback: 20d vol).",
        },
        "same_as_yesterday": {
            "display_name": "Same as Yesterday",
            "model_id": "baseline/same-as-yesterday",
            "color": "#475569",
            "note": "Momentum baseline: mu = yesterday's SPY % change, sigma = VIX/√252 implied 1d vol (fallback: 20d vol).",
        },
    }
    baseline_sigma_sources: set[str] = set()

    cumulative_crps_series: list[dict[str, Any]] = []
    history_rows: list[dict[str, Any]] = []

    for rec in ordered:
        st = rec.get("settlement") or {"status": "PENDING"}
        status = st.get("status", "PENDING")
        preds = rec.get("predictions") or {}
        b_forecasts = baseline_forecasts_for_record(rec)

        for s_cfg in slots:
            sid = s_cfg["slot"]
            if sid in preds:
                model_acc[sid]["sigmas"].append(float(preds[sid]["sigma_pct"]))
        for bid in baseline_ids:
            baseline_acc[bid]["sigmas"].append(float(b_forecasts[bid]["sigma_pct"]))

        if status != "SETTLED":
            pending_days += 1
        else:
            settled_days += 1
            actual_pct = float(st["actual_pct_change"])
            realized_abs_moves.append(abs(actual_pct))
            if abs(actual_pct) <= FLAT_TOLERANCE:
                flat_actual_days += 1

            for s_cfg in slots:
                sid = s_cfg["slot"]
                if sid not in preds:
                    continue
                ev = evaluate_single_forecast(preds[sid]["mu_pct"], preds[sid]["sigma_pct"], actual_pct)
                model_acc[sid]["crps"].append(ev["crps"])
                model_acc[sid]["abs_err"].append(ev["abs_error_pct"])
                model_acc[sid]["in_1sigma"].append(ev["in_1sigma"])
                if ev["directional_correct"] is None:
                    model_acc[sid]["dir_excluded"] += 1
                else:
                    model_acc[sid]["dir_wins"].append(bool(ev["directional_correct"]))

            for bid in baseline_ids:
                bf = b_forecasts[bid]
                ev = evaluate_single_forecast(bf["mu_pct"], bf["sigma_pct"], actual_pct)
                baseline_acc[bid]["crps"].append(ev["crps"])
                baseline_acc[bid]["abs_err"].append(ev["abs_error_pct"])
                baseline_acc[bid]["in_1sigma"].append(ev["in_1sigma"])
                if ev["directional_correct"] is None:
                    baseline_acc[bid]["dir_excluded"] += 1
                else:
                    baseline_acc[bid]["dir_wins"].append(bool(ev["directional_correct"]))

            # Running cumulative mean CRPS snapshot
            running_means: dict[str, float] = {}
            for s_cfg in slots:
                sid = s_cfg["slot"]
                vals = model_acc[sid]["crps"]
                if vals:
                    running_means[sid] = round(sum(vals) / len(vals), 5)
            pm_vals = baseline_acc["premarket_flat"]["crps"]
            if pm_vals:
                running_means["premarket_flat"] = round(sum(pm_vals) / len(pm_vals), 5)

            cumulative_crps_series.append(
                {
                    "day_number": rec.get("day_number"),
                    "trade_date": rec["trade_date"],
                    "actual_pct_change": actual_pct,
                    "premarket_pct": rec.get("premarket_pct"),
                    "mean_crps": running_means,
                }
            )

        # Build compact history row (also powers the daily error-bar chart selector!)
        res_map = (st.get("results") or {}) if status == "SETTLED" else {}
        b_res_map = (st.get("baseline_results") or {}) if status == "SETTLED" else {}
        row_preds: dict[str, dict[str, Any]] = {}
        for s_cfg in slots:
            sid = s_cfg["slot"]
            if sid in preds:
                p = preds[sid]
                ev = res_map.get(sid) or {}
                row_preds[sid] = {
                    "display_name": s_cfg["display_name"],
                    "model_id": p.get("model_id", s_cfg["model_id"]),
                    "color": s_cfg.get("color", "#64748B"),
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

        pm_b = b_forecasts["premarket_flat"]
        baseline_sigma_sources.add(pm_b["sigma_source"])
        pm_ev = b_res_map.get("premarket_flat") or {}
        history_rows.append(
            {
                "day_number": rec.get("day_number"),
                "mode": rec.get("mode"),
                "prompt_version": rec.get("prompt_version"),
                "trade_date": rec["trade_date"],
                "market_session": rec.get("market_session", "regular_1600_et"),
                "prior_close_date": rec.get("prior_close_date"),
                "cutoff_et": rec.get("cutoff_et"),
                "cutoff_utc": rec.get("cutoff_utc"),
                "packet_sha256": rec.get("packet_sha256"),
                "prior_spy_close": rec.get("prior_spy_close"),
                "prior_spy_pct_change": rec.get("prior_spy_pct_change"),
                "premarket_pct": rec.get("premarket_pct"),
                "premarket_source": rec.get("premarket_source"),
                "vix_1d_implied_pct": rec.get("vix_1d_implied_pct"),
                "trailing_20d_vol_pct": rec.get("trailing_20d_vol_pct", rec.get("realized_vol_20d_pct")),
                "realized_vol_20d_pct": rec.get("realized_vol_20d_pct"),
                "status": status,
                "actual_close": st.get("actual_close"),
                "actual_pct_change": st.get("actual_pct_change"),
                "actual_direction": st.get("actual_direction"),
                "premarket_flat_baseline": {
                    "mu_pct": pm_b["mu_pct"],
                    "sigma_pct": pm_b["sigma_pct"],
                    "sigma_source": pm_b["sigma_source"],
                    "crps": pm_ev.get("crps"),
                    "in_1sigma": pm_ev.get("in_1sigma"),
                },
                "predictions": row_preds,
            }
        )

    pm_crps_list = baseline_acc["premarket_flat"]["crps"]
    pm_mean_crps = round(sum(pm_crps_list) / len(pm_crps_list), 6) if pm_crps_list else None

    models_list: list[dict[str, Any]] = []
    for s_cfg in slots:
        sid = s_cfg["slot"]
        acc = model_acc[sid]
        models_list.append(
            _build_entry_metrics(
                entry_id=sid,
                display_name=s_cfg["display_name"],
                kind="model",
                model_id=s_cfg["model_id"],
                color=s_cfg.get("color", "#64748B"),
                crps_values=acc["crps"],
                abs_errors=acc["abs_err"],
                in_1sigma_flags=acc["in_1sigma"],
                sigmas=acc["sigmas"],
                dir_win_flags=acc["dir_wins"],
                dir_excluded=acc["dir_excluded"],
                baseline_mean_crps=pm_mean_crps,
            )
        )

    # Primary rank: lower mean CRPS is better, tie-break MAE asc, then display_name asc
    models_list.sort(
        key=lambda m: (
            m["mean_crps"] if m["mean_crps"] is not None else 999.0,
            m["mae_pct"] if m["mae_pct"] is not None else 999.0,
            m["display_name"],
        )
    )
    for idx, m in enumerate(models_list, start=1):
        m["rank"] = idx

    agg_sigma_source = (
        next(iter(baseline_sigma_sources))
        if len(baseline_sigma_sources) == 1
        else ("mixed" if baseline_sigma_sources else "vix_1d_implied")
    )
    baselines_list: list[dict[str, Any]] = []
    for bid in baseline_ids:
        acc = baseline_acc[bid]
        meta = baseline_meta[bid]
        entry = _build_entry_metrics(
            entry_id=bid,
            display_name=meta["display_name"],
            kind="baseline",
            model_id=meta["model_id"],
            color=meta["color"],
            crps_values=acc["crps"],
            abs_errors=acc["abs_err"],
            in_1sigma_flags=acc["in_1sigma"],
            sigmas=acc["sigmas"],
            dir_win_flags=acc["dir_wins"],
            dir_excluded=acc["dir_excluded"],
            baseline_mean_crps=pm_mean_crps,
            note=meta["note"],
        )
        entry["sigma_source"] = agg_sigma_source
        baselines_list.append(entry)

    mean_abs_move = (
        round(sum(realized_abs_moves) / len(realized_abs_moves), 4)
        if realized_abs_moves
        else None
    )
    all_model_cov = [m["coverage_1sigma"] for m in models_list if m["coverage_1sigma"] is not None]
    avg_model_coverage = (
        round(sum(all_model_cov) / len(all_model_cov), 6) if all_model_cov else None
    )

    return {
        "summary": {
            "total_days": len(ordered),
            "settled_days": settled_days,
            "pending_days": pending_days,
            "flat_actual_days": flat_actual_days,
            "mean_abs_spy_move_pct": mean_abs_move,
            "premarket_flat_crps": pm_mean_crps,
            "avg_model_coverage_1sigma": avg_model_coverage,
            "target_coverage_1sigma": TARGET_1SIGMA_COVERAGE,
        },
        "models": models_list,
        "baselines": baselines_list,
        "cumulative_crps_series": cumulative_crps_series,
        "history": list(reversed(history_rows)),
    }
