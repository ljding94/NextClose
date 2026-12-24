"""Strict anti-look-ahead historical replay runner for NextClose (read-only on live slate).

Strictly isolates all replay outputs under `drafts/<out_dir>/` (never touches `predictions/`,
`data/packets/`, or `site/data/scoreboard.json`).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Sequence

from arena.adapters import ModelAdapter, MockAdapter, OpenRouterAdapter, SlotConfig
from arena.calendar_utils import recent_trading_days
from arena.chart import _render_daily_png, write_weekly_cumulative_png
from arena.data_packet import (
    DEFAULT_CUTOFF_ET,
    DEFAULT_SPY_LOOKBACK_DAYS,
    INTERNATIONAL_SPECS,
    MACRO_SPECS,
    PREMARKET_ETF_SPECS,
    _compute_daily_pct_changes,
    assemble_packet,
    compute_cutoff_utc,
    format_utc_iso,
    generate_mock_international,
    generate_mock_macro_snapshot,
    generate_mock_premarket_etfs,
    mock_spy_close_map,
)
from arena.pipeline import (
    SCHEMA_VERSION,
    build_weekly_summary,
    default_repo_root,
    load_models_config,
    utc_now_iso,
)
from arena.prompt import PROMPT_VERSION, build_messages
from arena.scoring import resolve_baseline_sigma, score_arena, settle_prediction_record


def _fetch_yf_ohlc_series(symbol: str, start_date: date, end_date: date) -> dict[str, dict[str, float]]:
    """Fetch dividend/split-adjusted daily Open & Close bars via yfinance (with 5m fallback for same-evening NaN)."""
    import yfinance as yf

    df = yf.download(
        symbol,
        start=start_date.isoformat(),
        end=(end_date + timedelta(days=2)).isoformat(),
        interval="1d",
        auto_adjust=True,
        progress=False,
        threads=False,
    )
    series: dict[str, dict[str, float]] = {}
    if df is not None and not df.empty:
        if hasattr(df.columns, "levels"):
            df.columns = df.columns.get_level_values(0)
        for idx, row in df.iterrows():
            c_val = row.get("Close")
            o_val = row.get("Open")
            if c_val is None or c_val != c_val:
                continue
            d_str = idx.tz_convert("UTC").strftime("%Y-%m-%d") if getattr(idx, "tzinfo", None) else idx.strftime("%Y-%m-%d")
            if d_str <= end_date.isoformat():
                close_f = round(float(c_val), 4)
                open_f = round(float(o_val), 4) if (o_val is not None and o_val == o_val) else close_f
                series[d_str] = {"open": open_f, "close": close_f}

    # If end_date itself was NaN during evening feed rollover, recover regular-session OHLC from 5m bars.
    end_str = end_date.isoformat()
    if end_str not in series and symbol == "SPY":
        try:
            m5 = yf.download(
                symbol,
                period="5d",
                interval="5m",
                auto_adjust=True,
                progress=False,
                threads=False,
            )
            if m5 is not None and not m5.empty:
                if hasattr(m5.columns, "levels"):
                    m5.columns = m5.columns.get_level_values(0)
                day_bars = m5.loc[m5.index.strftime("%Y-%m-%d") == end_str]
                if not day_bars.empty:
                    o_val = float(day_bars["Open"].dropna().iloc[0])
                    c_val = float(day_bars["Close"].dropna().iloc[-1])
                    series[end_str] = {"open": round(o_val, 4), "close": round(c_val, 4)}
        except Exception:
            pass
    return series


def fetch_historical_market_bundle(
    start_date: date,
    end_date: date,
    *,
    mock: bool = False,
) -> dict[str, Any]:
    """Fetch complete historical daily OHLC bundle covering `[start_date - 45d, end_date]`."""
    history_start = start_date - timedelta(days=50)
    if mock:
        spy_map = mock_spy_close_map(history_start, end_date)
        spy_ohlc: dict[str, dict[str, float]] = {}
        ordered_dates = sorted(spy_map.keys())
        for i, d_str in enumerate(ordered_dates):
            c = spy_map[d_str]
            prev_c = spy_map[ordered_dates[i - 1]] if i > 0 else c
            # Deterministic synthetic open gap between prior close and today's close
            open_px = round(prev_c + 0.35 * (c - prev_c), 4)
            spy_ohlc[d_str] = {"open": open_px, "close": c}
        return {"mock": True, "spy": spy_ohlc, "series": {}}

    spy_ohlc = _fetch_yf_ohlc_series("SPY", history_start, end_date)
    if not spy_ohlc:
        raise RuntimeError("Failed to fetch historical SPY OHLC data for replay")

    all_specs = list(INTERNATIONAL_SPECS) + list(PREMARKET_ETF_SPECS) + list(MACRO_SPECS)
    series_map: dict[str, dict[str, dict[str, float]]] = {}
    for code, symbol, _name in all_specs:
        series_map[code] = _fetch_yf_ohlc_series(symbol, history_start, end_date)

    return {"mock": False, "spy": spy_ohlc, "series": series_map}


def _slice_series_strictly_before(
    specs: Sequence[tuple[str, str, str]],
    series_map: dict[str, dict[str, dict[str, float]]],
    prior_close_date: date,
    *,
    include_premarket_null: bool = False,
) -> dict[str, dict[str, Any]]:
    """Slice cross-asset daily closes strictly `<= prior_close_date` (zero day-T leakage)."""
    cutoff_str = prior_close_date.isoformat()
    out: dict[str, dict[str, Any]] = {}
    for code, symbol, name in specs:
        entry: dict[str, Any] = {
            "symbol": symbol,
            "name": name,
            "as_of": None,
            "close": None,
            "pct_change": None,
        }
        if include_premarket_null:
            entry["premarket_pct"] = None
            entry["snapshot_utc"] = None
        bars = series_map.get(code) or {}
        valid_dates = sorted(d for d in bars.keys() if d <= cutoff_str)
        if valid_dates:
            last_d = valid_dates[-1]
            last_c = float(bars[last_d]["close"])
            entry["as_of"] = last_d
            entry["close"] = round(last_c, 4)
            if len(valid_dates) >= 2:
                prev_c = float(bars[valid_dates[-2]]["close"])
                if prev_c > 0:
                    entry["pct_change"] = round(((last_c / prev_c) - 1.0) * 100.0, 4)
        out[code] = entry
    return out


def build_historical_replay_packet(
    trade_date: date,
    bundle: dict[str, Any],
    *,
    lookback_days: int = DEFAULT_SPY_LOOKBACK_DAYS,
) -> tuple[dict[str, Any], float]:
    """Build a strictly anti-look-ahead replay packet for `trade_date` and return `(packet, actual_close)`."""
    td_str = trade_date.isoformat()
    spy_ohlc: dict[str, dict[str, float]] = bundle["spy"]
    if td_str not in spy_ohlc:
        raise ValueError(f"SPY OHLC data missing for replay trade_date {td_str}")

    prior_dates = sorted(d for d in spy_ohlc.keys() if d < td_str)
    if len(prior_dates) < 2:
        raise ValueError(f"Insufficient SPY history strictly before {td_str}")

    prior_date_str = prior_dates[-1]
    prior_date = date.fromisoformat(prior_date_str)
    raw_spy = [{"date": d, "close": spy_ohlc[d]["close"]} for d in prior_dates]
    spy_history = _compute_daily_pct_changes(raw_spy, lookback_days=lookback_days)
    prior_close = float(spy_history[-1]["close"])

    # Historical open-gap proxy: (Open_T / Close_{T-1} - 1) * 100
    open_t = float(spy_ohlc[td_str]["open"])
    actual_close_t = float(spy_ohlc[td_str]["close"])
    open_gap_pct = round(((open_t / prior_close) - 1.0) * 100.0, 4)

    cutoff_et_label, cutoff_utc = compute_cutoff_utc(trade_date, DEFAULT_CUTOFF_ET)
    spy_premarket = {
        "prior_close": round(prior_close, 4),
        "premarket_price": round(open_t, 4),
        "premarket_pct": open_gap_pct,
        "premarket_source": "historical_open_gap_proxy",
        "snapshot_utc": format_utc_iso(cutoff_utc),
    }

    if bundle.get("mock"):
        international = generate_mock_international(prior_date)
        premarket_etfs = generate_mock_premarket_etfs(prior_date, prior_date, cutoff_utc, open_gap_pct)
        for v in premarket_etfs.values():
            v["premarket_pct"] = None
            v["snapshot_utc"] = None
        macro = generate_mock_macro_snapshot(prior_date)
        sources = {
            "spy": "mock_replay",
            "premarket": "historical_open_gap_proxy",
            "international": "mock_replay",
            "premarket_etfs": "mock_replay",
            "macro": "mock_replay",
            "calendar": "empty_replay",
            "headlines": "empty_replay",
        }
    else:
        series_map = bundle["series"]
        international = _slice_series_strictly_before(INTERNATIONAL_SPECS, series_map, prior_date)
        premarket_etfs = _slice_series_strictly_before(
            PREMARKET_ETF_SPECS, series_map, prior_date, include_premarket_null=True
        )
        macro = _slice_series_strictly_before(MACRO_SPECS, series_map, prior_date)
        sources = {
            "spy": "yfinance_adjusted_ohlc_replay",
            "premarket": "historical_open_gap_proxy",
            "international": "yfinance_replay",
            "premarket_etfs": "yfinance_replay",
            "macro": "yfinance_replay",
            "calendar": "empty_replay",
            "headlines": "empty_replay",
        }

    packet = assemble_packet(
        trade_date=trade_date,
        cutoff_et_label=cutoff_et_label,
        cutoff_utc=cutoff_utc,
        spy_history=spy_history,
        spy_premarket=spy_premarket,
        international=international,
        premarket_etfs=premarket_etfs,
        macro=macro,
        today_calendar=[],
        headlines=[],
        sources=sources,
    )
    return packet, actual_close_t


def _predict_with_retries(
    adapter: ModelAdapter,
    slot: SlotConfig,
    messages: list[dict[str, str]],
    packet: dict[str, Any],
    *,
    max_retries: int = 2,
) -> Any:
    last_exc: Exception | None = None
    for attempt in range(max_retries + 1):
        try:
            return adapter.predict(slot, messages, packet)
        except Exception as exc:
            last_exc = exc
            if attempt < max_retries:
                time.sleep(1.5 * (attempt + 1))
    assert last_exc is not None
    raise last_exc


def render_replay_summary_md(
    *,
    records: Sequence[dict[str, Any]],
    scored: dict[str, Any],
    slots: Sequence[dict[str, Any]],
    start_date: str,
    end_date: str,
    mode: str,
    biggest_day: dict[str, Any],
) -> str:
    """Render comprehensive 10-day historical replay report (`summary.md`)."""
    n_days = scored["summary"]["settled_days"]
    total_cost = 0.0
    total_tokens = 0
    for rec in records:
        for p in (rec.get("predictions") or {}).values():
            usage = p.get("usage") or {}
            total_cost += float(usage.get("cost") or 0.0)
            total_tokens += int(usage.get("total_tokens") or 0)

    # Compute exact in-1sigma counts per contender
    in_counts: dict[str, int] = {s["slot"]: 0 for s in slots}
    for b_id in ("premarket_flat", "always_up", "same_as_yesterday"):
        in_counts[b_id] = 0
    for rec in records:
        st = rec["settlement"]
        for s in slots:
            if (st["results"].get(s["slot"]) or {}).get("in_1sigma"):
                in_counts[s["slot"]] += 1
        for b_id in ("premarket_flat", "always_up", "same_as_yesterday"):
            if (st["baseline_results"].get(b_id) or {}).get("in_1sigma"):
                in_counts[b_id] += 1

    lines: list[str] = [
        f"# NextClose — {n_days}-Day Historical Replay ({start_date} to {end_date})",
        "",
        f"- **Mode:** `{mode}` · **Prompt:** `{PROMPT_VERSION}` · **Trading Days:** `{n_days}`",
        f"- **Total OpenRouter Cost:** `${total_cost:.4f}` (`{total_tokens:,}` total tokens across `{n_days * len(slots)}` model calls)",
        f"- **Biggest Move Day:** `{biggest_day['trade_date']}` (`SPY {biggest_day['settlement']['actual_pct_change']:+.2f}%`, open gap `{biggest_day['premarket_pct']:+.2f}%`)",
        "",
        "## Overall Leaderboard & Baselines",
        "",
        "| Rank | Contender | CRPS ↓ | CRPSS vs Flat | MAE ↓ | ±1σ Coverage | Mean σ | Dir Hit |",
        "|---:|---|---:|---:|---:|---:|---:|---:|",
    ]

    for m in scored["models"]:
        cov = f"{in_counts[m['id']]}/{n_days} ({m['coverage_1sigma']*100:.0f}%)"
        dh = (
            f"{m['directional_hit_rate']*100:.0f}% ({m['dir_wins']}-{m['dir_losses']})"
            if m["directional_hit_rate"] is not None
            else "—"
        )
        crpss = f"{m['crpss']:+.3f}" if m["crpss"] is not None else "—"
        lines.append(
            f"| #{m['rank']} | **{m['display_name']}** (`{m['model_id']}`) | **{m['mean_crps']:.4f}** | "
            f"{crpss} | {m['mae_pct']:.2f}% | {cov} | ±{m['mean_sigma_pct']:.2f}% | {dh} |"
        )

    for b in scored["baselines"]:
        cov = f"{in_counts[b['id']]}/{n_days} ({b['coverage_1sigma']*100:.0f}%)"
        dh = (
            f"{b['directional_hit_rate']*100:.0f}% ({b['dir_wins']}-{b['dir_losses']})"
            if b["directional_hit_rate"] is not None
            else "—"
        )
        crpss = f"{b['crpss']:+.3f}" if b["crpss"] is not None else "—"
        lines.append(
            f"| — | *{b['display_name']}* (`{b['sigma_source']}`) | {b['mean_crps']:.4f} | "
            f"{crpss} | {b['mae_pct']:.2f}% | {cov} | ±{b['mean_sigma_pct']:.2f}% | {dh} |"
        )

    lines.extend(
        [
            "",
            "## Day-by-Day Breakdown",
            "",
            "| Date | Open Gap | Actual SPY | VIX 1d | Gemini (CRPS) | GPT (CRPS) | Grok (CRPS) | Claude (CRPS) | Flat CRPS |",
            "|---|---:|---:|---:|---|---|---|---|---:|",
        ]
    )

    for rec in sorted(records, key=lambda r: r["trade_date"]):
        st = rec["settlement"]
        act = float(st["actual_pct_change"])
        gap = float(rec["premarket_pct"])
        vix_1d = rec.get("vix_1d_implied_pct")
        vix_str = f"±{float(vix_1d):.2f}%" if vix_1d is not None else "—"
        flat_crps = float(st["baseline_results"]["premarket_flat"]["crps"])

        cells: list[str] = []
        for sid in ("gemini", "gpt", "grok", "claude"):
            p = rec["predictions"][sid]
            ev = st["results"][sid]
            mark = "✓" if ev["in_1sigma"] else "✗"
            cells.append(f"`{p['mu_pct']:+.2f}±{p['sigma_pct']:.2f}` ({ev['crps']:.3f} {mark})")

        lines.append(
            f"| {rec['trade_date']} | {gap:+.2f}% | **{act:+.2f}%** | {vix_str} | "
            + " | ".join(cells)
            + f" | {flat_crps:.3f} |"
        )

    lines.extend(
        [
            "",
            "## Methodological Caveats",
            "",
            "1. **Historical open-gap proxy:** True 9:10 AM ET pre-market quotes are not available historically from free EOD APIs; replay uses SPY's exact `(Open_T / Close_{T-1} - 1) * 100` opening gap (`premarket_source: \"historical_open_gap_proxy\"`).",
            "2. **No historical RSS headlines:** `headlines` and `today_calendar` are intentionally left empty (`[]`) to guarantee zero look-ahead leakage; this replay tests pure price action, opening gap, VIX/√252 implied volatility, and cross-asset macro context.",
            f"3. **Small sample size:** `{n_days}` trading days is a diagnostic stress test, not a statistically significant long-run evaluation. Season 1 live tracking begins on a clean slate.",
            "",
            "*Experimental benchmark only — not financial advice.*",
            "",
        ]
    )
    return "\n".join(lines)


def run_historical_replay(
    *,
    start_date: date,
    end_date: date,
    mock: bool,
    root_dir: Path,
    out_dir: Path,
    config_path: Path | None = None,
    adapter: ModelAdapter | None = None,
) -> dict[str, Any]:
    """Run a strict anti-look-ahead multi-day historical replay into `out_dir` (read-only on live slate)."""
    cfg_path = config_path or (root_dir / "config" / "models.json")
    config = load_models_config(cfg_path)
    slots = [
        SlotConfig.from_dict(s, default_temperature=float(config.get("temperature", 0)))
        for s in config["slots"]
    ]

    bundle = fetch_historical_market_bundle(start_date, end_date, mock=mock)
    trading_dates = [
        date.fromisoformat(d)
        for d in sorted(bundle["spy"].keys())
        if start_date.isoformat() <= d <= end_date.isoformat()
    ]
    if not trading_dates:
        raise ValueError(f"No SPY trading dates found in [{start_date}, {end_date}]")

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

    records_dir = out_dir / "records"
    records_dir.mkdir(parents=True, exist_ok=True)
    settled_records: list[dict[str, Any]] = []

    for idx, td in enumerate(trading_dates, start=1):
        cache_path = records_dir / f"{td.isoformat()}.json"
        if cache_path.is_file():
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            if cached.get("mode") == ("mock" if mock else "live") and cached.get("prompt_version") == PROMPT_VERSION:
                cached["day_number"] = idx
                settled_records.append(cached)
                print(f"[Replay {idx}/{len(trading_dates)}] {td.isoformat()} loaded from cache")
                continue

        packet, actual_close = build_historical_replay_packet(td, bundle)
        payload = packet["payload"]
        messages = build_messages(packet)
        now_utc = utc_now_iso()

        # Run all 4 slots concurrently for fast, clean replay execution
        predictions_map: dict[str, dict[str, Any]] = {}
        with ThreadPoolExecutor(max_workers=len(slots)) as pool:
            futures = {
                slot.slot: pool.submit(_predict_with_retries, active_adapter, slot, messages, packet)
                for slot in slots
            }
            for slot in slots:
                resp = futures[slot.slot].result()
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

        prior_bar = payload["spy_prior_close"]
        pm_info = payload["spy_premarket"]
        vix_1d = payload.get("vix_1d_implied_pct")
        trailing_vol = float(payload["trailing_20d_vol_pct"])
        _, sigma_source = resolve_baseline_sigma(
            {"vix_1d_implied_pct": vix_1d, "trailing_20d_vol_pct": trailing_vol}
        )

        rec: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "brand_name": config.get("brand_name", "NextClose"),
            "season": config.get("season", 1),
            "day_number": idx,
            "trade_date": td.isoformat(),
            "market_session": payload.get("market_session", "regular_1600_et"),
            "prior_close_date": payload["prior_close_date"],
            "cutoff_et": payload["cutoff_et"],
            "cutoff_utc": payload["cutoff_utc"],
            "created_at_utc": now_utc,
            "mode": "mock" if mock else "live",
            "prompt_version": PROMPT_VERSION,
            "packet_sha256": packet["packet_sha256"],
            "prior_spy_close": float(prior_bar["close"]),
            "prior_spy_pct_change": prior_bar.get("pct_change"),
            "premarket_pct": float(pm_info["premarket_pct"]),
            "premarket_source": pm_info["premarket_source"],
            "vix_1d_implied_pct": vix_1d,
            "trailing_20d_vol_pct": trailing_vol,
            "realized_vol_20d_pct": trailing_vol,
            "baseline_sigma_source": sigma_source,
            "predictions": predictions_map,
            "settlement": {"status": "PENDING"},
        }
        settled = settle_prediction_record(rec, actual_close, now_utc)
        cache_path.write_text(
            json.dumps(settled, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        settled_records.append(settled)
        act_pct = settled["settlement"]["actual_pct_change"]
        print(
            f"[Replay {idx}/{len(trading_dates)}] {td.isoformat()} gap={rec['premarket_pct']:+.2f}% "
            f"actual={act_pct:+.2f}% vix1d={vix_1d}"
        )

    scored = score_arena(settled_records, config["slots"])
    biggest_day = max(
        settled_records,
        key=lambda r: abs(float(r["settlement"]["actual_pct_change"])),
    )

    summary_md = render_replay_summary_md(
        records=settled_records,
        scored=scored,
        slots=config["slots"],
        start_date=trading_dates[0].isoformat(),
        end_date=trading_dates[-1].isoformat(),
        mode="mock" if mock else "live",
        biggest_day=biggest_day,
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    summary_path = out_dir / "summary.md"
    summary_path.write_text(summary_md, encoding="utf-8")

    # Export 1200x675 cumulative comparison PNG
    replay_summary = build_weekly_summary(settled_records, config["slots"], week_number=1)
    cumulative_png = write_weekly_cumulative_png(
        replay_summary,
        out_dir,
        out_filename="cumulative.png",
        title_override=f"NextClose · {len(settled_records)}-Day Replay Standings",
    )

    # Export 1200x675 evening error-bar PNG for the single biggest |SPY %| move day
    biggest_png = _render_daily_png(
        biggest_day,
        config["slots"],
        out_dir / "biggest-move-evening.png",
        include_actual=True,
    )

    return {
        "records": settled_records,
        "scored": scored,
        "biggest_day": biggest_day,
        "summary_path": summary_path,
        "cumulative_png": cumulative_png,
        "biggest_png": biggest_png,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python3 -m arena.replay",
        description="Strict anti-look-ahead historical replay for NextClose (read-only on live slate).",
    )
    mode_grp = parser.add_mutually_exclusive_group(required=True)
    mode_grp.add_argument("--mock", action="store_true", help="Run deterministic offline mock replay.")
    mode_grp.add_argument("--live", action="store_true", help="Run live replay via OpenRouter.")
    parser.add_argument("--start", required=True, help="Start trading date YYYY-MM-DD.")
    parser.add_argument("--end", required=True, help="End trading date YYYY-MM-DD.")
    parser.add_argument("--out-dir", type=Path, default=None, help="Output directory (default: drafts/replay-10d).")
    parser.add_argument("--root", type=Path, default=None, help="Override repository root directory.")
    parser.add_argument("--config", type=Path, default=None, help="Override path to config/models.json.")

    args = parser.parse_args(argv)
    root_dir = (args.root or default_repo_root()).resolve()
    out_dir = (args.out_dir or (root_dir / "drafts" / "replay-10d")).resolve()
    res = run_historical_replay(
        start_date=date.fromisoformat(args.start),
        end_date=date.fromisoformat(args.end),
        mock=bool(args.mock),
        root_dir=root_dir,
        out_dir=out_dir,
        config_path=args.config,
    )
    print(f"Summary written:  {res['summary_path']}")
    print(f"Cumulative PNG:   {res['cumulative_png']}")
    print(f"Biggest-move PNG: {res['biggest_png']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
