"""Quant scoring engine for AI Market Arena (Season 1).

Settlement basis: split/dividend-adjusted SPY close (`close_t` vs `close_{t-1}`):
  - close_t > close_{t-1} -> UP   (y = 1.0)
  - close_t < close_{t-1} -> DOWN (y = 0.0)
  - close_t == close_{t-1} (exact 0.00%) -> VOID (excluded from all denominators & streaks)

Probability mapping:
  - p_up = confidence / 100           if direction == "UP"
  - p_up = (100 - confidence) / 100   if direction == "DOWN"

Baselines (evaluated on the identical non-VOID settled dates):
  1. Always Up (`always_up`):
     Predicts UP every trading day with p_up = 1.0 (100% confident UP).
     Its Hit Rate equals the empirical market up-day base rate; its Brier Score equals
     the empirical down-day rate. Note: Brier Skill Score (BSS) uses the empirical
     base-rate climatology p_bar = mean(y) as its reference Brier score p_bar*(1-p_bar).
  2. Same as Today (`same_as_today`):
     Momentum baseline predicting tomorrow's direction equals today's SPY return
     (UP -> p_up=1.0 if today > 0, DOWN -> p_up=0.0 if today < 0; if today was
     exact 0.00%, excluded from momentum denominator).
  3. Coin Flip (`coin_flip`):
     Analytical benchmark predicting p_up = 0.5 every day (exact Brier = 0.25,
     expected Hit Rate = 0.50).
"""

from __future__ import annotations

from typing import Any, Sequence

from arena.prompt import prediction_to_p_up

FLAT_TOLERANCE = 1e-12


def determine_outcome(
    prev_close: float,
    actual_close: float,
    *,
    flat_tol: float = FLAT_TOLERANCE,
) -> tuple[str, float]:
    """Classify next-day SPY adjusted close vs prior adjusted close."""
    if prev_close <= 0:
        raise ValueError(f"prev_close must be positive, got {prev_close}")
    diff = float(actual_close) - float(prev_close)
    pct_change = round((diff / float(prev_close)) * 100.0, 4)
    if abs(diff) <= flat_tol:
        return "VOID", 0.0
    if diff > 0:
        return "UP", pct_change
    return "DOWN", pct_change


def outcome_to_y(actual_direction: str) -> float | None:
    """Convert outcome label to binary target y in {1.0, 0.0} or None for VOID."""
    if actual_direction == "UP":
        return 1.0
    if actual_direction == "DOWN":
        return 0.0
    if actual_direction == "VOID":
        return None
    raise ValueError(f"Unknown actual_direction: {actual_direction!r}")


def compute_brier_score(
    p_ups: Sequence[float],
    outcomes: Sequence[float],
) -> float | None:
    """Compute mean((p_up - y)^2). Lower is better (0.0 perfect, 0.25 coin flip)."""
    if len(p_ups) != len(outcomes):
        raise ValueError("p_ups and outcomes must have equal length")
    if not p_ups:
        return None
    total = sum((float(p) - float(y)) ** 2 for p, y in zip(p_ups, outcomes))
    return round(total / len(p_ups), 6)


def compute_brier_skill_score(
    brier_score: float | None,
    outcomes: Sequence[float],
) -> float | None:
    """Compute BSS = 1 - (BS / BS_ref), where BS_ref = p_bar * (1 - p_bar)."""
    if brier_score is None or not outcomes:
        return None
    p_bar = sum(float(y) for y in outcomes) / len(outcomes)
    brier_ref = p_bar * (1.0 - p_bar)
    if brier_ref <= 1e-15:
        return None
    return round(1.0 - (float(brier_score) / brier_ref), 6)


def compute_streak(win_flags: Sequence[bool]) -> tuple[int, str]:
    """Return signed streak integer and display label (e.g. (+3, 'W3') or (-2, 'L2'))."""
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


def settle_prediction_record(
    record: dict[str, Any],
    actual_close: float,
    settled_at_utc: str,
) -> dict[str, Any]:
    """Return a settled copy of a prediction record given the target day's adjusted close."""
    prev_close = float(record["as_of_spy_close"])
    actual_direction, actual_pct_change = determine_outcome(prev_close, actual_close)

    per_slot_results: dict[str, dict[str, Any]] = {}
    y = outcome_to_y(actual_direction)
    for slot_id, pred in (record.get("predictions") or {}).items():
        direction = pred["direction"]
        confidence = pred["confidence"]
        p_up = float(pred.get("p_up", prediction_to_p_up(direction, confidence)))
        if actual_direction == "VOID":
            per_slot_results[slot_id] = {
                "outcome": "VOID",
                "correct": None,
                "brier": None,
            }
        else:
            assert y is not None
            correct = direction == actual_direction
            brier = round((p_up - y) ** 2, 6)
            per_slot_results[slot_id] = {
                "outcome": "WIN" if correct else "LOSS",
                "correct": correct,
                "brier": brier,
            }

    updated = dict(record)
    updated["settlement"] = {
        "status": "VOID" if actual_direction == "VOID" else "SETTLED",
        "prev_close": round(prev_close, 4),
        "actual_close": round(float(actual_close), 4),
        "actual_pct_change": actual_pct_change,
        "actual_direction": actual_direction,
        "settled_at_utc": settled_at_utc,
        "results": per_slot_results,
    }
    return updated


def _build_entry_metrics(
    *,
    entry_id: str,
    display_name: str,
    kind: str,
    model_id: str | None,
    color: str,
    wins: int,
    losses: int,
    voids: int,
    p_ups: list[float],
    outcomes: list[float],
    win_flags: list[bool],
    confidences: list[float],
    note: str | None = None,
) -> dict[str, Any]:
    settled = wins + losses
    hit_rate = round(wins / settled, 6) if settled > 0 else None
    brier = compute_brier_score(p_ups, outcomes)
    bss = compute_brier_skill_score(brier, outcomes)
    streak, streak_label = compute_streak(win_flags)
    avg_conf = round(sum(confidences) / len(confidences), 2) if confidences else None
    return {
        "id": entry_id,
        "display_name": display_name,
        "kind": kind,
        "model_id": model_id,
        "color": color,
        "wins": wins,
        "losses": losses,
        "voids": voids,
        "settled": settled,
        "hit_rate": hit_rate,
        "brier_score": brier,
        "brier_skill_score": bss,
        "streak": streak,
        "streak_label": streak_label,
        "avg_confidence": avg_conf,
        "note": note,
    }


def score_arena(
    prediction_records: Sequence[dict[str, Any]],
    slots: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    """Compute full Season 1 leaderboard, 3 baselines, cumulative series, and summary stats."""
    ordered = sorted(prediction_records, key=lambda r: r["as_of_date"])

    settled_non_void_outcomes: list[float] = []
    void_count = 0
    pending_count = 0

    # Per-model accumulators
    model_acc: dict[str, dict[str, Any]] = {}
    for slot_cfg in slots:
        sid = slot_cfg["slot"]
        model_acc[sid] = {
            "wins": 0,
            "losses": 0,
            "voids": 0,
            "p_ups": [],
            "outcomes": [],
            "win_flags": [],
            "confidences": [],
        }

    # Baseline accumulators
    always_up_acc = {"wins": 0, "losses": 0, "voids": 0, "p_ups": [], "outcomes": [], "win_flags": []}
    momentum_acc = {"wins": 0, "losses": 0, "voids": 0, "p_ups": [], "outcomes": [], "win_flags": []}
    coin_flip_outcomes: list[float] = []

    cumulative_series: list[dict[str, Any]] = []
    history_rows: list[dict[str, Any]] = []

    for rec in ordered:
        settlement = rec.get("settlement") or {"status": "PENDING"}
        status = settlement.get("status", "PENDING")
        preds = rec.get("predictions") or {}

        for slot_cfg in slots:
            sid = slot_cfg["slot"]
            if sid in preds:
                model_acc[sid]["confidences"].append(float(preds[sid]["confidence"]))

        if status == "PENDING":
            pending_count += 1
        elif status == "VOID":
            void_count += 1
            for sid in model_acc:
                if sid in preds:
                    model_acc[sid]["voids"] += 1
            always_up_acc["voids"] += 1
            momentum_acc["voids"] += 1
        elif status == "SETTLED":
            actual_dir = settlement["actual_direction"]
            y = outcome_to_y(actual_dir)
            assert y is not None
            settled_non_void_outcomes.append(y)
            coin_flip_outcomes.append(y)

            # Score models
            for slot_cfg in slots:
                sid = slot_cfg["slot"]
                if sid not in preds:
                    continue
                pred = preds[sid]
                p_up = float(pred.get("p_up", prediction_to_p_up(pred["direction"], pred["confidence"])))
                correct = pred["direction"] == actual_dir
                model_acc[sid]["p_ups"].append(p_up)
                model_acc[sid]["outcomes"].append(y)
                model_acc[sid]["win_flags"].append(correct)
                if correct:
                    model_acc[sid]["wins"] += 1
                else:
                    model_acc[sid]["losses"] += 1

            # Baseline 1: Always Up (p_up = 1.0)
            au_correct = actual_dir == "UP"
            always_up_acc["p_ups"].append(1.0)
            always_up_acc["outcomes"].append(y)
            always_up_acc["win_flags"].append(au_correct)
            if au_correct:
                always_up_acc["wins"] += 1
            else:
                always_up_acc["losses"] += 1

            # Baseline 2: Same as Today (momentum based on as_of_spy_pct_change)
            today_pct = rec.get("as_of_spy_pct_change")
            if today_pct is not None and abs(float(today_pct)) > FLAT_TOLERANCE:
                mom_dir = "UP" if float(today_pct) > 0 else "DOWN"
                mom_p_up = 1.0 if mom_dir == "UP" else 0.0
                mom_correct = mom_dir == actual_dir
                momentum_acc["p_ups"].append(mom_p_up)
                momentum_acc["outcomes"].append(y)
                momentum_acc["win_flags"].append(mom_correct)
                if mom_correct:
                    momentum_acc["wins"] += 1
                else:
                    momentum_acc["losses"] += 1
            else:
                momentum_acc["voids"] += 1

            # Record cumulative wins snapshot after this settled day
            cum_point: dict[str, Any] = {
                "day_number": rec.get("day_number"),
                "as_of_date": rec["as_of_date"],
                "target_date": rec["target_date"],
                "actual_direction": actual_dir,
                "actual_pct_change": settlement.get("actual_pct_change"),
                "wins": {
                    **{slot_cfg["slot"]: model_acc[slot_cfg["slot"]]["wins"] for slot_cfg in slots},
                    "always_up": always_up_acc["wins"],
                    "same_as_today": momentum_acc["wins"],
                },
            }
            cumulative_series.append(cum_point)

        # Build compact history row for the scoreboard site
        row_preds: dict[str, dict[str, Any]] = {}
        results_map = (settlement.get("results") or {}) if status in ("SETTLED", "VOID") else {}
        for slot_cfg in slots:
            sid = slot_cfg["slot"]
            if sid in preds:
                p = preds[sid]
                res = results_map.get(sid) or {}
                row_preds[sid] = {
                    "direction": p["direction"],
                    "confidence": p["confidence"],
                    "p_up": p["p_up"],
                    "reason": p["reason"],
                    "outcome": res.get("outcome", "PENDING"),
                    "correct": res.get("correct"),
                    "brier": res.get("brier"),
                }

        history_rows.append(
            {
                "day_number": rec.get("day_number"),
                "as_of_date": rec["as_of_date"],
                "target_date": rec["target_date"],
                "packet_sha256": rec.get("packet_sha256"),
                "as_of_spy_close": rec.get("as_of_spy_close"),
                "as_of_spy_pct_change": rec.get("as_of_spy_pct_change"),
                "status": status,
                "actual_close": settlement.get("actual_close"),
                "actual_pct_change": settlement.get("actual_pct_change"),
                "actual_direction": settlement.get("actual_direction"),
                "predictions": row_preds,
            }
        )

    # Assemble model leaderboard entries
    models_list: list[dict[str, Any]] = []
    for slot_cfg in slots:
        sid = slot_cfg["slot"]
        acc = model_acc[sid]
        models_list.append(
            _build_entry_metrics(
                entry_id=sid,
                display_name=slot_cfg["display_name"],
                kind="model",
                model_id=slot_cfg["model_id"],
                color=slot_cfg.get("color", "#64748B"),
                wins=acc["wins"],
                losses=acc["losses"],
                voids=acc["voids"],
                p_ups=acc["p_ups"],
                outcomes=acc["outcomes"],
                win_flags=acc["win_flags"],
                confidences=acc["confidences"],
            )
        )

    # Sort models by wins desc, then hit_rate desc, then brier_score asc, then display_name asc
    models_list.sort(
        key=lambda m: (
            -m["wins"],
            -(m["hit_rate"] if m["hit_rate"] is not None else -1.0),
            m["brier_score"] if m["brier_score"] is not None else 999.0,
            m["display_name"],
        )
    )
    for idx, m in enumerate(models_list, start=1):
        m["rank"] = idx

    # Assemble the 3 baselines
    always_up_entry = _build_entry_metrics(
        entry_id="always_up",
        display_name="Always Up",
        kind="baseline",
        model_id="baseline/always-up",
        color="#64748B",
        wins=always_up_acc["wins"],
        losses=always_up_acc["losses"],
        voids=always_up_acc["voids"],
        p_ups=always_up_acc["p_ups"],
        outcomes=always_up_acc["outcomes"],
        win_flags=always_up_acc["win_flags"],
        confidences=[100.0] * len(always_up_acc["outcomes"]),
        note="Always predicts UP with p_up = 1.0 (100% confidence).",
    )

    same_as_today_entry = _build_entry_metrics(
        entry_id="same_as_today",
        display_name="Same as Today",
        kind="baseline",
        model_id="baseline/momentum",
        color="#94A3B8",
        wins=momentum_acc["wins"],
        losses=momentum_acc["losses"],
        voids=momentum_acc["voids"],
        p_ups=momentum_acc["p_ups"],
        outcomes=momentum_acc["outcomes"],
        win_flags=momentum_acc["win_flags"],
        confidences=[100.0] * len(momentum_acc["outcomes"]),
        note="Momentum baseline: predicts tomorrow's direction equals today's SPY direction (p_up=1.0 or 0.0).",
    )

    # Analytical Coin Flip baseline (p_up = 0.5 -> exact Brier 0.25, expected Hit Rate 0.50)
    coin_settled = len(coin_flip_outcomes)
    coin_brier = 0.25 if coin_settled > 0 else None
    coin_bss = compute_brier_skill_score(coin_brier, coin_flip_outcomes)
    coin_flip_entry = {
        "id": "coin_flip",
        "display_name": "Coin Flip",
        "kind": "baseline",
        "model_id": "baseline/coin-flip",
        "color": "#475569",
        "wins": None,
        "losses": None,
        "voids": void_count,
        "settled": coin_settled,
        "hit_rate": 0.5 if coin_settled > 0 else None,
        "brier_score": coin_brier,
        "brier_skill_score": coin_bss,
        "streak": 0,
        "streak_label": "—",
        "avg_confidence": 50.0 if coin_settled > 0 else None,
        "note": "Analytical 50/50 benchmark: p_up = 0.50 every day (exact Brier = 0.25, expected Hit Rate = 50%).",
    }

    settled_days = len(settled_non_void_outcomes)
    base_rate_up = (
        round(sum(settled_non_void_outcomes) / settled_days, 6) if settled_days > 0 else None
    )
    climatology_brier = (
        round(base_rate_up * (1.0 - base_rate_up), 6) if base_rate_up is not None else None
    )

    return {
        "summary": {
            "total_days": len(ordered),
            "settled_days": settled_days,
            "void_days": void_count,
            "pending_days": pending_count,
            "base_rate_up": base_rate_up,
            "climatology_brier": climatology_brier,
        },
        "models": models_list,
        "baselines": [always_up_entry, same_as_today_entry, coin_flip_entry],
        "cumulative_series": cumulative_series,
        "history": list(reversed(history_rows)),
    }
