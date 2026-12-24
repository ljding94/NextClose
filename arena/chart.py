"""Shareable high-DPI PNG (and optional SVG) chart generators for NextClose X publishing."""

from __future__ import annotations

import html
import math
from pathlib import Path
from typing import Any, Sequence

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch

from arena.scoring import baseline_forecasts_for_record

# Mobile-readable 16:9 X feed export dimensions: 1200 x 675 px (8.0 x 4.5 in @ 150 DPI)
PNG_FIGSIZE = (8.0, 4.5)
PNG_DPI = 150

BG_COLOR = "#0b101b"
PANEL_BG = "#111a2b"
GRID_COLOR = "#1f2d45"
ZERO_LINE_COLOR = "#475569"
PREMKT_COLOR = "#94a3b8"
ACTUAL_GOLD = "#facc15"
TEXT_PRIMARY = "#f1f5f9"
TEXT_MUTED = "#94a3b8"
TEXT_DIM = "#64748b"
GREEN_HIT = "#22c55e"
RED_MISS = "#f87171"


def _esc(text: Any) -> str:
    return html.escape(str(text), quote=True)


def _fmt_signed_1d(val: float) -> str:
    rounded = round(float(val), 1)
    if abs(rounded) < 1e-9:
        rounded = 0.0
    return f"{rounded:+.1f}%"


def _fmt_signed_2d(val: float) -> str:
    rounded = round(float(val), 2)
    if abs(rounded) < 1e-9:
        rounded = 0.0
    return f"{rounded:+.2f}%"


def _fmt_range_1d(mu: float, sigma: float) -> str:
    lo = round(float(mu) - float(sigma), 1)
    hi = round(float(mu) + float(sigma), 1)
    if abs(lo) < 1e-9:
        lo = 0.0
    if abs(hi) < 1e-9:
        hi = 0.0
    return f"{lo:+.1f} to {hi:+.1f}"


def _fmt_range_2d(mu: float, sigma: float) -> str:
    lo = round(float(mu) - float(sigma), 2)
    hi = round(float(mu) + float(sigma), 2)
    if abs(lo) < 1e-9:
        lo = 0.0
    if abs(hi) < 1e-9:
        hi = 0.0
    return f"{lo:+.2f} to {hi:+.2f}"


def _build_daily_rows(
    record: dict[str, Any],
    slots: Sequence[dict[str, Any]],
    *,
    include_settlement: bool,
) -> list[dict[str, Any]]:
    settlement = record.get("settlement") or {"status": "PENDING"}
    is_settled = include_settlement and settlement.get("status") == "SETTLED"
    preds = record.get("predictions") or {}
    res_map = (settlement.get("results") or {}) if is_settled else {}

    rows: list[dict[str, Any]] = []
    for s_cfg in slots:
        sid = s_cfg["slot"]
        p = preds.get(sid)
        if not p:
            continue
        ev = res_map.get(sid) or {}
        rows.append(
            {
                "slot": sid,
                "label": s_cfg["display_name"],
                "color": s_cfg.get("color", "#38bdf8"),
                "mu": float(p["mu_pct"]),
                "sigma": float(p["sigma_pct"]),
                "crps": ev.get("crps"),
                "in_1sigma": ev.get("in_1sigma"),
            }
        )
    return rows


def _render_daily_png(
    record: dict[str, Any],
    slots: Sequence[dict[str, Any]],
    out_path: Path,
    *,
    include_actual: bool,
) -> Path:
    """Render a phone-readable 1200x675 PNG chart for morning or evening X posts."""
    trade_date = record["trade_date"]
    day_num = record.get("day_number", 1)
    pm_pct = float(record.get("premarket_pct") or 0.0)
    settlement = record.get("settlement") or {"status": "PENDING"}
    is_settled = include_actual and settlement.get("status") == "SETTLED"
    actual_pct = float(settlement["actual_pct_change"]) if is_settled else None

    rows = _build_daily_rows(record, slots, include_settlement=is_settled)
    if not rows:
        raise ValueError("Cannot render daily chart with zero model predictions")

    extrema = [0.0, pm_pct]
    for r in rows:
        extrema.extend([r["mu"] - r["sigma"], r["mu"] + r["sigma"]])
    if actual_pct is not None:
        extrema.append(actual_pct)

    raw_min = min(extrema)
    raw_max = max(extrema)
    span = max(1.4, raw_max - raw_min)
    pad = span * 0.14
    x_min = math.floor((raw_min - pad) * 4.0) / 4.0
    x_max = math.ceil((raw_max + pad) * 4.0) / 4.0
    if x_max - x_min < 1.8:
        mid = 0.5 * (x_min + x_max)
        x_min, x_max = mid - 0.9, mid + 0.9

    fig = plt.figure(figsize=PNG_FIGSIZE, dpi=PNG_DPI, facecolor=BG_COLOR)
    # Dedicated axes area leaving clean room for large title, model labels, and right callouts
    ax = fig.add_axes([0.15, 0.17, 0.54, 0.59], facecolor=PANEL_BG)

    for spine in ("top", "right", "left"):
        ax.spines[spine].set_visible(False)
    ax.spines["bottom"].set_color(GRID_COLOR)
    ax.spines["bottom"].set_linewidth(1.1)

    n_rows = len(rows)
    y_positions = [n_rows - 1 - i for i in range(n_rows)]

    # Vertical grid & zero line
    ax.set_xlim(x_min, x_max)
    ax.set_ylim(-0.85 if is_settled else -0.58, n_rows - 0.30)
    ax.xaxis.grid(True, color=GRID_COLOR, linewidth=0.9, linestyle="-", zorder=0)
    ax.set_axisbelow(True)
    ax.axvline(0.0, color=ZERO_LINE_COLOR, linewidth=1.3, linestyle="--", zorder=1)

    # Pre-market dashed reference line (badge sits cleanly above the top border)
    ax.axvline(pm_pct, color=PREMKT_COLOR, linewidth=1.7, linestyle=":", zorder=2)
    ax.text(
        pm_pct,
        n_rows - 0.22,
        f"Pre-market {_fmt_signed_2d(pm_pct)}",
        color=PREMKT_COLOR,
        fontsize=9.5,
        fontweight="bold",
        ha="center",
        va="bottom",
        bbox=dict(boxstyle="round,pad=0.26", facecolor=BG_COLOR, edgecolor=GRID_COLOR, lw=1.0),
        zorder=9,
    )

    # Draw each model's [mu - sigma, mu + sigma] range bar + mu dot + right callout
    for r, y in zip(rows, y_positions):
        lo = r["mu"] - r["sigma"]
        hi = r["mu"] + r["sigma"]
        color = r["color"]

        if is_settled:
            hit = bool(r["in_1sigma"])
            bar_alpha = 0.42 if hit else 0.16
            edge_color = GREEN_HIT if hit else color
            edge_lw = 2.4 if hit else 1.4
            dot_alpha = 1.0 if hit else 0.55
        else:
            bar_alpha = 0.32
            edge_color = color
            edge_lw = 2.0
            dot_alpha = 1.0

        rect = FancyBboxPatch(
            (lo, y - 0.22),
            max(0.02, hi - lo),
            0.44,
            boxstyle="round,pad=0.0,rounding_size=0.06",
            facecolor=color,
            alpha=bar_alpha,
            edgecolor=edge_color,
            linewidth=edge_lw,
            zorder=3,
        )
        ax.add_patch(rect)
        # End caps
        ax.plot([lo, lo], [y - 0.27, y + 0.27], color=edge_color, linewidth=2.2, alpha=dot_alpha, zorder=4)
        ax.plot([hi, hi], [y - 0.27, y + 0.27], color=edge_color, linewidth=2.2, alpha=dot_alpha, zorder=4)
        # Point estimate dot
        ax.scatter(
            [r["mu"]],
            [y],
            s=115,
            color=color,
            edgecolors=BG_COLOR,
            linewidths=1.8,
            alpha=dot_alpha,
            zorder=6,
        )

        # Left contender name (large, crisp on phones)
        ax.text(
            -0.04,
            y,
            r["label"],
            transform=ax.get_yaxis_transform(),
            color=TEXT_PRIMARY,
            fontsize=13,
            fontweight="bold",
            ha="right",
            va="center",
        )

        # Right callout outside axes (2-decimal point estimate so dot position & label match exactly)
        call_str = f"{_fmt_signed_2d(r['mu'])}"
        range_str = f"({_fmt_range_2d(r['mu'], r['sigma'])})"
        if is_settled:
            hit = bool(r["in_1sigma"])
            status_txt = "IN RANGE ✓" if hit else "MISSED ✗"
            status_color = GREEN_HIT if hit else RED_MISS
            ax.text(
                1.03,
                y + 0.13,
                f"{call_str}  {range_str}",
                transform=ax.get_yaxis_transform(),
                color=TEXT_PRIMARY,
                fontsize=10.2,
                fontweight="bold",
                ha="left",
                va="center",
            )
            ax.text(
                1.03,
                y - 0.17,
                status_txt,
                transform=ax.get_yaxis_transform(),
                color=status_color,
                fontsize=10.0,
                fontweight="bold",
                ha="left",
                va="center",
            )
        else:
            ax.text(
                1.03,
                y + 0.12,
                call_str,
                transform=ax.get_yaxis_transform(),
                color=TEXT_PRIMARY,
                fontsize=12.2,
                fontweight="bold",
                ha="left",
                va="center",
            )
            ax.text(
                1.03,
                y - 0.17,
                f"range {_fmt_range_2d(r['mu'], r['sigma'])}",
                transform=ax.get_yaxis_transform(),
                color=TEXT_MUTED,
                fontsize=9.4,
                ha="left",
                va="center",
            )

    # Prominent gold actual SPY close line for evening chart (badge safely above x-axis ticks)
    if actual_pct is not None:
        ax.axvline(actual_pct, color=ACTUAL_GOLD, linewidth=3.0, zorder=7)
        ax.text(
            actual_pct,
            -0.56,
            f"SPY CLOSED {_fmt_signed_2d(actual_pct)}",
            color=BG_COLOR,
            fontsize=9.8,
            fontweight="bold",
            ha="center",
            va="center",
            bbox=dict(boxstyle="round,pad=0.30", facecolor=ACTUAL_GOLD, edgecolor=ACTUAL_GOLD, lw=0),
            zorder=8,
        )

    ax.set_yticks([])
    ax.tick_params(axis="x", colors=TEXT_MUTED, labelsize=10.5, length=4)
    ax.xaxis.set_major_formatter(plt.FuncFormatter(lambda v, _: "0%" if abs(v) < 1e-6 else f"{v:+.1f}%"))

    # Header & Footer
    if is_settled and actual_pct is not None:
        title = f"NextClose · Day {day_num} Result"
        subtitle = f"{trade_date}  ·  SPY closed {_fmt_signed_2d(actual_pct)}  (pre-market was {_fmt_signed_2d(pm_pct)})"
        footer = "Actual SPY close vs. 9:10 AM ET AI forecast ranges  ·  Not financial advice"
    else:
        title = f"NextClose · Day {day_num}"
        subtitle = f"{trade_date}  ·  4 AIs called the S&P 500 close before the 9:30 AM ET bell"
        footer = "Expected SPY close-to-close %  ·  Bars show each AI's expected range  ·  Not financial advice"

    fig.text(0.04, 0.915, title, color=TEXT_PRIMARY, fontsize=18.5, fontweight="bold", ha="left", va="top")
    fig.text(0.04, 0.845, subtitle, color=TEXT_MUTED, fontsize=11.0, ha="left", va="top")
    fig.text(0.96, 0.905, "S&P 500 (SPY)", color="#38bdf8", fontsize=11.0, fontweight="bold", ha="right", va="top")
    fig.text(0.04, 0.035, footer, color=TEXT_DIM, fontsize=9.2, ha="left", va="bottom")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, dpi=PNG_DPI, facecolor=BG_COLOR)
    plt.close(fig)
    return out_path


def write_morning_chart_png(
    record: dict[str, Any],
    slots: Sequence[dict[str, Any]],
    drafts_dir: Path,
) -> Path:
    """Export `drafts/YYYY-MM-DD-morning-chart.png` (no actual close line)."""
    out_path = drafts_dir / f"{record['trade_date']}-morning-chart.png"
    return _render_daily_png(record, slots, out_path, include_actual=False)


def write_evening_chart_png(
    record: dict[str, Any],
    slots: Sequence[dict[str, Any]],
    drafts_dir: Path,
) -> Path:
    """Export `drafts/YYYY-MM-DD-evening-chart.png` (with actual SPY close marker)."""
    out_path = drafts_dir / f"{record['trade_date']}-evening-chart.png"
    return _render_daily_png(record, slots, out_path, include_actual=True)


def write_weekly_cumulative_png(
    week_summary: dict[str, Any],
    drafts_dir: Path,
    *,
    out_filename: str | None = None,
    title_override: str | None = None,
) -> Path:
    """Export `drafts/week-NN-cumulative.png` (or custom replay filename) at 1200x675."""
    week_num = int(week_summary["week_number"])
    start_date = week_summary["start_date"]
    end_date = week_summary["end_date"]
    n_days = int(week_summary["settled_days"])
    spy_week_pct = float(week_summary["spy_weekly_pct"])
    ranked = list(week_summary["ranked_with_baseline"])  # 5 entries sorted best -> worst

    fig = plt.figure(figsize=PNG_FIGSIZE, dpi=PNG_DPI, facecolor=BG_COLOR)
    ax = fig.add_axes([0.27, 0.21, 0.42, 0.56], facecolor=PANEL_BG)

    for spine in ("top", "right", "left"):
        ax.spines[spine].set_visible(False)
    ax.spines["bottom"].set_color(GRID_COLOR)
    ax.spines["bottom"].set_linewidth(1.1)

    n_rows = len(ranked)
    y_positions = [n_rows - 1 - i for i in range(n_rows)]
    crps_vals = [float(e["mean_crps"]) for e in ranked if e.get("mean_crps") is not None]
    max_x = max(0.5, max(crps_vals) * 1.22) if crps_vals else 1.0

    ax.set_xlim(0.0, max_x)
    ax.set_ylim(-0.6, n_rows - 0.35)
    ax.xaxis.grid(True, color=GRID_COLOR, linewidth=0.9, zorder=0)
    ax.set_axisbelow(True)

    # Vertical benchmark line at "Pre-market holds flat"
    pm_entry = next((e for e in ranked if e["id"] == "premarket_flat"), None)
    pm_val = float(pm_entry["mean_crps"]) if pm_entry and pm_entry.get("mean_crps") is not None else None
    if pm_val is not None:
        ax.axvline(pm_val, color=PREMKT_COLOR, linewidth=1.8, linestyle="--", zorder=2)

    for idx, (entry, y) in enumerate(zip(ranked, y_positions), start=1):
        val = float(entry["mean_crps"])
        is_base = entry["kind"] == "baseline"
        color = PREMKT_COLOR if is_base else entry.get("color", "#38bdf8")

        bar = FancyBboxPatch(
            (0.0, y - 0.25),
            max(0.01, val),
            0.50,
            boxstyle="round,pad=0.0,rounding_size=0.03",
            facecolor=color,
            alpha=0.28 if is_base else 0.78,
            edgecolor=color,
            linestyle="--" if is_base else "-",
            linewidth=2.0 if is_base else 1.2,
            zorder=3,
        )
        ax.add_patch(bar)

        rank_prefix = f"#{idx}"
        display = "Pre-market\nholds flat" if is_base else entry["display_name"]
        label_txt = f"{rank_prefix}  {display}" if not is_base else f"{rank_prefix}  Pre-market\nholds flat"
        ax.text(
            -0.05,
            y,
            label_txt,
            transform=ax.get_yaxis_transform(),
            color=TEXT_MUTED if is_base else TEXT_PRIMARY,
            fontsize=10.8 if is_base else 12.2,
            fontweight="bold",
            ha="right",
            va="center",
            linespacing=1.15,
        )

        # Right plain-words annotation: avg miss + in-range count
        mae_str = f"{float(entry['mae_pct']):.1f} pts" if entry.get("mae_pct") is not None else "—"
        in_cnt = int(entry.get("in_1sigma_count", 0))
        beat_tag = ""
        if not is_base and pm_val is not None:
            beat_tag = "  · beat baseline" if val < pm_val else ""

        ax.text(
            1.03,
            y + 0.13,
            f"Avg miss: {mae_str}",
            transform=ax.get_yaxis_transform(),
            color=TEXT_PRIMARY if not is_base else TEXT_MUTED,
            fontsize=10.6,
            fontweight="bold",
            ha="left",
            va="center",
        )
        ax.text(
            1.03,
            y - 0.16,
            f"In range: {in_cnt}/{n_days}{beat_tag}",
            transform=ax.get_yaxis_transform(),
            color=GREEN_HIT if (not is_base and pm_val is not None and val < pm_val) else TEXT_MUTED,
            fontsize=9.6,
            ha="left",
            va="center",
        )

    ax.set_yticks([])
    ax.tick_params(axis="x", colors=TEXT_MUTED, labelsize=10.0, length=4)
    ax.set_xlabel("Overall forecast error (accuracy + range honesty · shorter bar is better)", color=TEXT_MUTED, fontsize=9.8, labelpad=8)

    fig.text(
        0.04,
        0.915,
        title_override or f"NextClose · Week {week_num} Standings",
        color=TEXT_PRIMARY,
        fontsize=18.5,
        fontweight="bold",
        ha="left",
        va="top",
    )
    fig.text(
        0.04,
        0.845,
        f"{start_date} to {end_date} ({n_days} trading days)  ·  SPY period return: {_fmt_signed_2d(spy_week_pct)}",
        color=TEXT_MUTED,
        fontsize=11.0,
        ha="left",
        va="top",
    )
    fig.text(
        0.96,
        0.905,
        f"{week_summary['beat_baseline_count']}/4 BEAT BASELINE",
        color=GREEN_HIT if week_summary["beat_baseline_count"] > 0 else TEXT_MUTED,
        fontsize=10.8,
        fontweight="bold",
        ha="right",
        va="top",
    )
    fig.text(
        0.04,
        0.03,
        'Dashed vertical line = "Pre-market holds flat" baseline  ·  Not financial advice',
        color=TEXT_DIM,
        fontsize=9.2,
        ha="left",
        va="bottom",
    )

    out_path = drafts_dir / (out_filename or f"week-{week_num:02d}-cumulative.png")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, dpi=PNG_DPI, facecolor=BG_COLOR)
    plt.close(fig)
    return out_path


def write_ab_crps_comparison_png(
    no_news_scored: dict[str, Any],
    with_news_scored: dict[str, Any],
    out_path: Path,
    *,
    date_range_label: str = "2026-12-10 to 2026-12-23 (10 trading days)",
) -> Path:
    """Export a 1200x675 phone-readable PNG comparing No-News vs With-News CRPS per model."""
    no_by_id = {m["id"]: m for m in no_news_scored["models"]}
    yes_by_id = {m["id"]: m for m in with_news_scored["models"]}

    # Sort models by With-News CRPS ascending (best first)
    order = sorted(
        [sid for sid in ("gemini", "gpt", "grok", "claude") if sid in no_by_id and sid in yes_by_id],
        key=lambda sid: (
            yes_by_id[sid]["mean_crps"] if yes_by_id[sid]["mean_crps"] is not None else 999.0,
            no_by_id[sid]["mean_crps"] if no_by_id[sid]["mean_crps"] is not None else 999.0,
        ),
    )

    pm_base = next(
        (b for b in with_news_scored["baselines"] if b["id"] == "premarket_flat"),
        None,
    )
    pm_crps = float(pm_base["mean_crps"]) if pm_base and pm_base.get("mean_crps") is not None else None

    fig = plt.figure(figsize=PNG_FIGSIZE, dpi=PNG_DPI, facecolor=BG_COLOR)
    ax = fig.add_axes([0.11, 0.21, 0.83, 0.54], facecolor=PANEL_BG)

    for spine in ("top", "right"):
        ax.spines[spine].set_visible(False)
    ax.spines["left"].set_color(GRID_COLOR)
    ax.spines["bottom"].set_color(GRID_COLOR)

    all_vals = [
        float(no_by_id[s]["mean_crps"]) for s in order
    ] + [
        float(yes_by_id[s]["mean_crps"]) for s in order
    ]
    if pm_crps is not None:
        all_vals.append(pm_crps)
    max_y = max(0.5, max(all_vals) * 1.32)

    ax.set_ylim(0.0, max_y)
    ax.set_xlim(-0.55, len(order) - 0.45)
    ax.yaxis.grid(True, color=GRID_COLOR, linewidth=0.9, zorder=0)
    ax.set_axisbelow(True)

    bar_w = 0.31
    x_centers = list(range(len(order)))

    for idx, sid in enumerate(order):
        no_m = no_by_id[sid]
        yes_m = yes_by_id[sid]
        v_no = float(no_m["mean_crps"])
        v_yes = float(yes_m["mean_crps"])
        delta = v_yes - v_no
        color = yes_m.get("color", "#38bdf8")

        b_no = FancyBboxPatch(
            (idx - bar_w - 0.03, 0.0),
            bar_w,
            v_no,
            boxstyle="round,pad=0.0,rounding_size=0.02",
            facecolor="#475569",
            alpha=0.55,
            edgecolor="#94a3b8",
            linewidth=1.2,
            zorder=3,
        )
        ax.add_patch(b_no)

        b_yes = FancyBboxPatch(
            (idx + 0.03, 0.0),
            bar_w,
            v_yes,
            boxstyle="round,pad=0.0,rounding_size=0.02",
            facecolor=color,
            alpha=0.90,
            edgecolor=color,
            linewidth=1.4,
            zorder=4,
        )
        ax.add_patch(b_yes)

        ax.text(
            idx - bar_w / 2 - 0.03,
            v_no + max_y * 0.016,
            f"{v_no:.3f}",
            color=TEXT_MUTED,
            fontsize=9.4,
            fontweight="bold",
            ha="center",
            va="bottom",
            zorder=6,
        )
        ax.text(
            idx + bar_w / 2 + 0.03,
            v_yes + max_y * 0.016,
            f"{v_yes:.3f}",
            color=TEXT_PRIMARY,
            fontsize=9.6,
            fontweight="bold",
            ha="center",
            va="bottom",
            zorder=6,
        )

        d_color = GREEN_HIT if delta < -0.0005 else (RED_MISS if delta > 0.0005 else TEXT_MUTED)
        d_txt = f"Δ {delta:+.3f}"
        top_pair = max(v_no, v_yes)
        ax.text(
            idx,
            top_pair + max_y * 0.088,
            d_txt,
            color=d_color,
            fontsize=10.0,
            fontweight="bold",
            ha="center",
            va="bottom",
            bbox=dict(boxstyle="round,pad=0.22", facecolor=BG_COLOR, edgecolor=d_color, lw=1.0),
            zorder=7,
        )

    # Pre-market holds flat horizontal dashed line (label placed cleanly in top-left header space)
    if pm_crps is not None:
        ax.axhline(pm_crps, color=ACTUAL_GOLD, linewidth=2.0, linestyle="--", zorder=5)
        ax.text(
            -0.50,
            max_y * 0.945,
            f"--- Pre-market flat (VIX/√252): {pm_crps:.3f}",
            color=ACTUAL_GOLD,
            fontsize=9.4,
            fontweight="bold",
            ha="left",
            va="top",
            bbox=dict(boxstyle="round,pad=0.22", facecolor=BG_COLOR, edgecolor=ACTUAL_GOLD, lw=0.8),
            zorder=8,
        )

    ax.set_xticks(x_centers)
    ax.set_xticklabels(
        [yes_by_id[s]["display_name"] for s in order],
        color=TEXT_PRIMARY,
        fontsize=12.5,
        fontweight="bold",
    )
    ax.tick_params(axis="y", colors=TEXT_MUTED, labelsize=10.0)
    ax.set_ylabel("Mean CRPS (% pts · lower is better)", color=TEXT_MUTED, fontsize=10.2, labelpad=8)

    fig.text(
        0.04,
        0.935,
        "NextClose · No-News vs. With-News CRPS",
        color=TEXT_PRIMARY,
        fontsize=17.5,
        fontweight="bold",
        ha="left",
        va="top",
    )
    fig.text(
        0.04,
        0.860,
        f"{date_range_label}  ·  Strict pre-market window [T-1 16:00 ET, T 09:10 ET]",
        color=TEXT_MUTED,
        fontsize=10.0,
        ha="left",
        va="top",
    )
    fig.text(
        0.94,
        0.792,
        "Gray: No News  ·  Color: With News",
        color=TEXT_PRIMARY,
        fontsize=9.6,
        fontweight="bold",
        ha="right",
        va="top",
    )
    fig.text(
        0.04,
        0.04,
        "Negative Δ = pre-market news improved CRPS  ·  Gold dashed = Pre-market flat baseline  ·  Not financial advice",
        color=TEXT_DIM,
        fontsize=8.6,
        ha="left",
        va="bottom",
    )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, dpi=PNG_DPI, facecolor=BG_COLOR)
    plt.close(fig)
    return out_path


# ---------------------------------------------------------------------------
# Optional lightweight SVG export (kept for web / archival convenience)
# ---------------------------------------------------------------------------


def render_daily_error_bar_svg(
    record: dict[str, Any],
    slots: Sequence[dict[str, Any]],
) -> str:
    """Render a lightweight SVG error-bar chart of mu +/- 1-sigma bands."""
    trade_date = record["trade_date"]
    day_num = record.get("day_number", 1)
    pm_pct = float(record.get("premarket_pct") or 0.0)
    vol_20d = float(record.get("realized_vol_20d_pct") or 0.90)
    settlement = record.get("settlement") or {"status": "PENDING"}
    is_settled = settlement.get("status") == "SETTLED"
    actual_pct = float(settlement["actual_pct_change"]) if is_settled else None

    rows = _build_daily_rows(record, slots, include_settlement=is_settled)
    b_forecasts = baseline_forecasts_for_record(record)
    b_res_map = (settlement.get("baseline_results") or {}) if is_settled else {}
    pm_b = b_forecasts["premarket_flat"]
    pm_ev = b_res_map.get("premarket_flat") or {}
    rows.append(
        {
            "label": "Pre-market flat",
            "color": PREMKT_COLOR,
            "mu": float(pm_b["mu_pct"]),
            "sigma": float(pm_b["sigma_pct"]),
            "crps": pm_ev.get("crps"),
            "in_1sigma": pm_ev.get("in_1sigma"),
            "is_baseline": True,
        }
    )

    extrema = [0.0, pm_pct]
    for r in rows:
        extrema.extend([r["mu"] - r["sigma"], r["mu"] + r["sigma"]])
    if actual_pct is not None:
        extrema.append(actual_pct)

    raw_min, raw_max = min(extrema), max(extrema)
    span = max(1.2, raw_max - raw_min)
    pad = span * 0.14
    x_min = math.floor((raw_min - pad) * 4.0) / 4.0
    x_max = math.ceil((raw_max + pad) * 4.0) / 4.0

    W = 920
    row_h = 58
    header_h = 80
    footer_h = 48
    H = header_h + len(rows) * row_h + footer_h
    plot_l, plot_r = 185, 705
    plot_w = plot_r - plot_l
    plot_top, plot_bot = header_h + 6, header_h + len(rows) * row_h - 6

    def x_for(v: float) -> float:
        return plot_l + ((v - x_min) / (x_max - x_min)) * plot_w

    vix_1d = record.get("vix_1d_implied_pct")
    vol_label = (
        f"VIX/√252 ±{float(vix_1d):.2f}%"
        if vix_1d is not None
        else f"20d vol {vol_20d:.2f}%"
    )
    status_str = (
        f"Actual SPY Close: {_fmt_signed_2d(actual_pct)} · Pre-market: {_fmt_signed_2d(pm_pct)}"
        if actual_pct is not None
        else f"Pre-market SPY: {_fmt_signed_2d(pm_pct)} · {vol_label}"
    )
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}">',
        f'  <rect x="0" y="0" width="{W}" height="{H}" rx="12" fill="{BG_COLOR}" stroke="#24314a" />',
        f'  <text x="24" y="36" fill="{TEXT_PRIMARY}" font-family="sans-serif" font-size="19" font-weight="700">NextClose · Day {day_num} ({_esc(trade_date)})</text>',
        f'  <text x="24" y="58" fill="{TEXT_MUTED}" font-family="monospace" font-size="12">{_esc(status_str)}</text>',
        f'  <line x1="{x_for(pm_pct):.1f}" y1="{plot_top}" x2="{x_for(pm_pct):.1f}" y2="{plot_bot}" stroke="{PREMKT_COLOR}" stroke-dasharray="3 4" />',
    ]
    for idx, r in enumerate(rows):
        cy = header_h + idx * row_h + row_h / 2.0
        lo_x, hi_x, mu_x = x_for(r["mu"] - r["sigma"]), x_for(r["mu"] + r["sigma"]), x_for(r["mu"])
        parts.append(
            f'  <text x="24" y="{cy + 4:.1f}" fill="{TEXT_PRIMARY}" font-family="sans-serif" font-size="13.5" font-weight="700">{_esc(r["label"])}</text>'
        )
        parts.append(
            f'  <rect x="{lo_x:.1f}" y="{cy - 8:.1f}" width="{max(2.0, hi_x - lo_x):.1f}" height="16" rx="4" fill="{_esc(r["color"])}" fill-opacity="0.3" stroke="{_esc(r["color"])}" stroke-width="1.5" />'
        )
        parts.append(
            f'  <circle cx="{mu_x:.1f}" cy="{cy:.1f}" r="5" fill="{_esc(r["color"])}" />'
        )
        parts.append(
            f'  <text x="{plot_r + 16}" y="{cy + 4:.1f}" fill="{TEXT_PRIMARY}" font-family="monospace" font-size="12">{_esc(_fmt_signed_1d(r["mu"]))} ({_esc(_fmt_range_1d(r["mu"], r["sigma"]))})</text>'
        )
    if actual_pct is not None:
        act_x = x_for(actual_pct)
        parts.append(
            f'  <line x1="{act_x:.1f}" y1="{plot_top - 4}" x2="{act_x:.1f}" y2="{plot_bot + 4}" stroke="{ACTUAL_GOLD}" stroke-width="2.5" />'
        )
    parts.append("</svg>\n")
    return "\n".join(parts)


def write_daily_error_bar_chart(
    record: dict[str, Any],
    slots: Sequence[dict[str, Any]],
    drafts_dir: Path,
) -> Path:
    """Write optional `drafts/YYYY-MM-DD-chart.svg`."""
    drafts_dir.mkdir(parents=True, exist_ok=True)
    out_path = drafts_dir / f"{record['trade_date']}-chart.svg"
    out_path.write_text(render_daily_error_bar_svg(record, slots), encoding="utf-8")
    return out_path
