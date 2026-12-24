"""Zero-dependency shareable SVG error-bar chart generator for NextClose."""

from __future__ import annotations

import html
import math
from pathlib import Path
from typing import Any, Sequence

from arena.scoring import baseline_forecasts_for_record


def _esc(text: Any) -> str:
    return html.escape(str(text), quote=True)


def _fmt_signed(val: float, digits: int = 2) -> str:
    return f"{val:+.{digits}f}%"


def render_daily_error_bar_svg(
    record: dict[str, Any],
    slots: Sequence[dict[str, Any]],
) -> str:
    """Render a publication-grade dark-mode SVG error-bar chart of mu +/- 1-sigma bands."""
    trade_date = record["trade_date"]
    day_num = record.get("day_number", 1)
    pm_pct = float(record.get("premarket_pct") or 0.0)
    vol_20d = float(record.get("realized_vol_20d_pct") or 0.90)
    settlement = record.get("settlement") or {"status": "PENDING"}
    is_settled = settlement.get("status") == "SETTLED"
    actual_pct = float(settlement["actual_pct_change"]) if is_settled else None

    preds = record.get("predictions") or {}
    res_map = (settlement.get("results") or {}) if is_settled else {}
    b_forecasts = baseline_forecasts_for_record(record)
    b_res_map = (settlement.get("baseline_results") or {}) if is_settled else {}

    rows: list[dict[str, Any]] = []
    for s_cfg in slots:
        sid = s_cfg["slot"]
        p = preds.get(sid)
        if not p:
            continue
        ev = res_map.get(sid) or {}
        rows.append(
            {
                "label": s_cfg["display_name"],
                "sublabel": p.get("model_id", s_cfg["model_id"]),
                "color": s_cfg.get("color", "#38BDF8"),
                "mu": float(p["mu_pct"]),
                "sigma": float(p["sigma_pct"]),
                "crps": ev.get("crps"),
                "in_1sigma": ev.get("in_1sigma"),
                "is_baseline": False,
            }
        )

    pm_b = b_forecasts["premarket_flat"]
    pm_ev = b_res_map.get("premarket_flat") or {}
    rows.append(
        {
            "label": "Pre-market flat",
            "sublabel": f"baseline (20d vol {vol_20d:.2f}%)",
            "color": "#94A3B8",
            "mu": float(pm_b["mu_pct"]),
            "sigma": float(pm_b["sigma_pct"]),
            "crps": pm_ev.get("crps"),
            "in_1sigma": pm_ev.get("in_1sigma"),
            "is_baseline": True,
        }
    )

    # Compute symmetric-friendly x-axis domain covering all mu +/- sigma, 0, premarket, actual
    extrema = [0.0, pm_pct]
    for r in rows:
        extrema.append(r["mu"] - r["sigma"])
        extrema.append(r["mu"] + r["sigma"])
    if actual_pct is not None:
        extrema.append(actual_pct)

    raw_min = min(extrema)
    raw_max = max(extrema)
    span = max(1.2, raw_max - raw_min)
    pad = span * 0.14
    x_min = math.floor((raw_min - pad) * 4.0) / 4.0
    x_max = math.ceil((raw_max + pad) * 4.0) / 4.0
    if x_max - x_min < 1.5:
        mid = 0.5 * (x_min + x_max)
        x_min, x_max = mid - 0.75, mid + 0.75

    W = 920
    row_h = 62
    header_h = 86
    footer_h = 56
    H = header_h + len(rows) * row_h + footer_h

    plot_l = 195
    plot_r = 710
    plot_w = plot_r - plot_l
    plot_top = header_h + 6
    plot_bot = header_h + len(rows) * row_h - 6

    def x_for(v: float) -> float:
        return plot_l + ((v - x_min) / (x_max - x_min)) * plot_w

    # Grid ticks
    step_candidates = [0.25, 0.5, 1.0, 2.0, 5.0]
    step = step_candidates[-1]
    for c in step_candidates:
        if (x_max - x_min) / c <= 9:
            step = c
            break

    first_tick = math.ceil(x_min / step) * step
    ticks: list[float] = []
    t = first_tick
    while t <= x_max + 1e-9:
        ticks.append(round(t, 4))
        t += step

    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" role="img" aria-label="NextClose Day {day_num} SPY prediction intervals">',
        "  <defs>",
        '    <linearGradient id="bgGrad" x1="0" y1="0" x2="1" y2="1">',
        '      <stop offset="0%" stop-color="#0b101b" />',
        '      <stop offset="100%" stop-color="#111a2b" />',
        "    </linearGradient>",
        "  </defs>",
        f'  <rect x="0" y="0" width="{W}" height="{H}" rx="14" fill="url(#bgGrad)" stroke="#24314a" stroke-width="1.5" />',
    ]

    # Header
    status_str = (
        f"Actual SPY Close: {_fmt_signed(actual_pct)}  ·  Pre-market: {_fmt_signed(pm_pct)}"
        if actual_pct is not None
        else f"Pre-market SPY (9:10 ET): {_fmt_signed(pm_pct)}  ·  Awaiting 4:00 PM ET close"
    )
    parts.append(
        f'  <text x="28" y="38" fill="#e6edf7" font-family="-apple-system,BlinkMacSystemFont,Segoe UI,Inter,sans-serif" '
        f'font-size="20" font-weight="700">NextClose · Day {day_num} ({_esc(trade_date)})</text>'
    )
    parts.append(
        f'  <text x="28" y="61" fill="#94a3b8" font-family="ui-monospace,SFMono-Regular,Menlo,monospace" '
        f'font-size="12.5">{_esc(status_str)}</text>'
    )
    parts.append(
        f'  <text x="{W - 28}" y="38" text-anchor="end" fill="#38bdf8" '
        f'font-family="ui-monospace,SFMono-Regular,Menlo,monospace" font-size="12" font-weight="700">'
        f"SPY CLOSE-TO-CLOSE % (μ ± 1σ)</text>"
    )
    parts.append(
        f'  <line x1="28" y1="74" x2="{W - 28}" y2="74" stroke="#1f2d45" stroke-width="1" />'
    )

    # Vertical grid lines & tick labels
    for tick in ticks:
        tx = x_for(tick)
        is_zero = abs(tick) < 1e-6
        stroke = "#334155" if is_zero else "#1b263b"
        dash = ' stroke-dasharray="4 4"' if is_zero else ""
        parts.append(
            f'  <line x1="{tx:.1f}" y1="{plot_top}" x2="{tx:.1f}" y2="{plot_bot}" '
            f'stroke="{stroke}" stroke-width="{1.4 if is_zero else 1.0}"{dash} />'
        )
        lbl = "0%" if is_zero else f"{tick:+.2f}%".rstrip("0").rstrip(".") + "%"
        parts.append(
            f'  <text x="{tx:.1f}" y="{plot_bot + 18}" text-anchor="middle" fill="#64748b" '
            f'font-family="ui-monospace,SFMono-Regular,Menlo,monospace" font-size="11">{_esc(lbl)}</text>'
        )

    # Pre-market vertical dashed reference line
    pm_x = x_for(pm_pct)
    parts.append(
        f'  <line x1="{pm_x:.1f}" y1="{plot_top}" x2="{pm_x:.1f}" y2="{plot_bot}" '
        f'stroke="#64748b" stroke-width="1.3" stroke-dasharray="3 4" />'
    )

    # Contender rows
    for idx, r in enumerate(rows):
        cy = header_h + idx * row_h + row_h / 2.0
        lo_x = x_for(r["mu"] - r["sigma"])
        hi_x = x_for(r["mu"] + r["sigma"])
        mu_x = x_for(r["mu"])

        if r["is_baseline"]:
            parts.append(
                f'  <line x1="28" y1="{header_h + idx * row_h:.1f}" x2="{W - 28}" y2="{header_h + idx * row_h:.1f}" '
                f'stroke="#24314a" stroke-width="1" stroke-dasharray="3 3" />'
            )

        # Left label
        parts.append(
            f'  <text x="28" y="{cy - 3:.1f}" fill="{ "#cbd5e1" if r["is_baseline"] else "#e6edf7" }" '
            f'font-family="-apple-system,BlinkMacSystemFont,Segoe UI,Inter,sans-serif" font-size="14" font-weight="700">'
            f'{_esc(r["label"])}</text>'
        )
        parts.append(
            f'  <text x="28" y="{cy + 13:.1f}" fill="#64748b" '
            f'font-family="ui-monospace,SFMono-Regular,Menlo,monospace" font-size="10.5">{_esc(r["sublabel"])}</text>'
        )

        # 1-sigma interval bar + end caps + center mu marker
        bar_opacity = "0.24" if r["is_baseline"] else "0.32"
        parts.append(
            f'  <rect x="{lo_x:.1f}" y="{cy - 8:.1f}" width="{max(2.0, hi_x - lo_x):.1f}" height="16" '
            f'rx="4" fill="{_esc(r["color"])}" fill-opacity="{bar_opacity}" '
            f'stroke="{_esc(r["color"])}" stroke-width="1.6" />'
        )
        parts.append(
            f'  <line x1="{lo_x:.1f}" y1="{cy - 10:.1f}" x2="{lo_x:.1f}" y2="{cy + 10:.1f}" '
            f'stroke="{_esc(r["color"])}" stroke-width="2" />'
        )
        parts.append(
            f'  <line x1="{hi_x:.1f}" y1="{cy - 10:.1f}" x2="{hi_x:.1f}" y2="{cy + 10:.1f}" '
            f'stroke="{_esc(r["color"])}" stroke-width="2" />'
        )
        parts.append(
            f'  <circle cx="{mu_x:.1f}" cy="{cy:.1f}" r="5" fill="{_esc(r["color"])}" stroke="#0b101b" stroke-width="1.5" />'
        )

        # Right-side readout: mu +/- sigma + settlement badge
        band_txt = f'{r["mu"]:+.2f}% ± {r["sigma"]:.2f}%'
        parts.append(
            f'  <text x="{plot_r + 18}" y="{cy - 2:.1f}" fill="#e6edf7" '
            f'font-family="ui-monospace,SFMono-Regular,Menlo,monospace" font-size="12.5" font-weight="600">'
            f"{_esc(band_txt)}</text>"
        )
        if is_settled and r["crps"] is not None:
            badge_color = "#22c55e" if r["in_1sigma"] else "#f87171"
            badge_txt = f'{"IN 1σ" if r["in_1sigma"] else "OUT"} · CRPS {r["crps"]:.3f}'
            parts.append(
                f'  <text x="{plot_r + 18}" y="{cy + 14:.1f}" fill="{badge_color}" '
                f'font-family="ui-monospace,SFMono-Regular,Menlo,monospace" font-size="11">{_esc(badge_txt)}</text>'
            )
        else:
            parts.append(
                f'  <text x="{plot_r + 18}" y="{cy + 14:.1f}" fill="#64748b" '
                f'font-family="ui-monospace,SFMono-Regular,Menlo,monospace" font-size="11">Awaiting close</text>'
            )

    # Actual SPY close vertical marker (plotted on top for maximum clarity!)
    if actual_pct is not None:
        act_x = x_for(actual_pct)
        parts.append(
            f'  <line x1="{act_x:.1f}" y1="{plot_top - 4}" x2="{act_x:.1f}" y2="{plot_bot + 2}" '
            f'stroke="#facc15" stroke-width="2.4" />'
        )
        pill_x = max(plot_l + 44, min(plot_r - 44, act_x))
        parts.append(
            f'  <rect x="{pill_x - 46:.1f}" y="{plot_top - 16}" width="92" height="18" rx="9" fill="#facc15" />'
        )
        parts.append(
            f'  <text x="{pill_x:.1f}" y="{plot_top - 3.5}" text-anchor="middle" fill="#0b101b" '
            f'font-family="ui-monospace,SFMono-Regular,Menlo,monospace" font-size="10.5" font-weight="700">'
            f"SPY {_fmt_signed(actual_pct)}</text>"
        )

    # Footer
    parts.append(
        f'  <text x="28" y="{H - 14}" fill="#64748b" '
        f'font-family="ui-monospace,SFMono-Regular,Menlo,monospace" font-size="11">'
        f"nextclose.ljding.com · ±1σ (~68.3% interval) · Experimental benchmark, not financial advice</text>"
    )
    parts.append("</svg>\n")
    return "\n".join(parts)


def write_daily_error_bar_chart(
    record: dict[str, Any],
    slots: Sequence[dict[str, Any]],
    drafts_dir: Path,
) -> Path:
    """Write `drafts/YYYY-MM-DD-chart.svg` and return its path."""
    drafts_dir.mkdir(parents=True, exist_ok=True)
    svg = render_daily_error_bar_svg(record, slots)
    out_path = drafts_dir / f"{record['trade_date']}-chart.svg"
    out_path.write_text(svg, encoding="utf-8")
    return out_path
