"""Strict anti-look-ahead historical replay & With-News vs. No-News A/B runner for NextClose.

Strictly isolates all replay outputs under `drafts/<out_dir>/` (never touches `predictions/`,
`data/packets/`, or `site/data/scoreboard.json`).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.parse
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence

import requests

from arena.adapters import ModelAdapter, MockAdapter, OpenRouterAdapter, SlotConfig
from arena.chart import (
    _render_daily_png,
    write_ab_crps_comparison_png,
    write_weekly_cumulative_png,
)
from arena.data_packet import (
    DEFAULT_CUTOFF_ET,
    DEFAULT_MAX_HEADLINES,
    DEFAULT_SPY_LOOKBACK_DAYS,
    INTERNATIONAL_SPECS,
    MACRO_SPECS,
    PREMARKET_ETF_SPECS,
    MassiveClient,
    _compute_daily_pct_changes,
    _headline_dedupe_key,
    _strip_html,
    assemble_packet,
    compute_cutoff_utc,
    format_utc_iso,
    generate_mock_headlines,
    generate_mock_international,
    generate_mock_macro_snapshot,
    generate_mock_premarket_etfs,
    load_secret_key,
    mock_spy_close_map,
    parse_published_utc,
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

GOOGLE_NEWS_RSS_QUERY = (
    '("S&P 500" OR "Federal Reserve" OR "CPI" OR "Treasury" OR "stock market" OR "Wall Street")'
)

PR_WIRE_PUBLISHERS = frozenset(
    {
        "globenewswire",
        "prnewswire",
        "pr newswire",
        "accesswire",
        "business wire",
        "businesswire",
    }
)

PREFERRED_PUBLISHERS: tuple[str, ...] = (
    "reuters",
    "bloomberg",
    "cnbc",
    "wall street journal",
    "wsj",
    "marketwatch",
    "yahoo finance",
    "financial times",
    "associated press",
    "ap news",
    "barron",
)

# Common typographic punctuation allowed in English headlines alongside printable ASCII
_ALLOWED_EXTRA_CHARS = frozenset("‘’“”–—•·€£¥%°…")


def _is_english_ascii_title(title: str) -> bool:
    """Return True if `title` is clean English ASCII (allowing standard typographic punctuation)."""
    if not title:
        return False
    for ch in title:
        if ord(ch) < 128 or ch in _ALLOWED_EXTRA_CHARS:
            continue
        return False
    return True


def _is_pr_wire(publisher: str) -> bool:
    low = (publisher or "").strip().lower()
    return any(wire in low for wire in PR_WIRE_PUBLISHERS)


def _publisher_priority(publisher: str) -> int:
    low = (publisher or "").strip().lower()
    for idx, pref in enumerate(PREFERRED_PUBLISHERS):
        if pref in low:
            return idx
    return len(PREFERRED_PUBLISHERS) + 1


def parse_google_news_rss(xml_text: str) -> list[dict[str, str]]:
    """Parse Google News RSS XML extracting `<title>`, `<source>`, `<link>`, `<pubDate>`."""
    items: list[dict[str, str]] = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return items

    for item in root.findall(".//item"):
        raw_title = _strip_html(item.findtext("title") or "")
        source_el = item.find("source")
        source_name = _strip_html(source_el.text if source_el is not None and source_el.text else "")
        link = (item.findtext("link") or "").strip()
        pub = (item.findtext("pubDate") or "").strip()

        title = raw_title
        if " - " in raw_title:
            head, tail = raw_title.rsplit(" - ", 1)
            if not source_name:
                source_name = tail.strip()
                title = head.strip()
            elif tail.strip().lower() == source_name.lower():
                title = head.strip()

        if title:
            items.append(
                {
                    "title": title,
                    "source": source_name or "Google News",
                    "published": pub,
                    "url": link,
                }
            )
    return items


def filter_historical_news_items(
    raw_items: Iterable[dict[str, Any]],
    *,
    window_start_utc: datetime,
    cutoff_utc: datetime,
    max_items: int = DEFAULT_MAX_HEADLINES,
) -> tuple[list[dict[str, str]], dict[str, int]]:
    """Strictly filter historical news to `[window_start_utc, cutoff_utc]`, drop PR wires & non-ASCII, prioritize macro publishers."""
    w_start = window_start_utc.astimezone(timezone.utc)
    w_end = cutoff_utc.astimezone(timezone.utc)
    stats = {
        "dropped_missing_or_invalid_ts": 0,
        "dropped_before_window": 0,
        "dropped_after_cutoff": 0,
        "dropped_pr_wire": 0,
        "dropped_non_english": 0,
        "dropped_duplicate": 0,
    }

    candidates: list[tuple[int, float, int, dict[str, str]]] = []
    for idx, item in enumerate(raw_items):
        title = _strip_html(str(item.get("title") or ""))
        source = str(item.get("source") or "").strip()
        url = str(item.get("url") or "").strip()
        pub_raw = str(item.get("published_utc") or item.get("published") or "").strip()

        pub_dt = parse_published_utc(pub_raw)
        if pub_dt is None:
            stats["dropped_missing_or_invalid_ts"] += 1
            continue
        if pub_dt < w_start:
            stats["dropped_before_window"] += 1
            continue
        if pub_dt > w_end:
            stats["dropped_after_cutoff"] += 1
            continue
        if _is_pr_wire(source):
            stats["dropped_pr_wire"] += 1
            continue
        if not title or not _is_english_ascii_title(title):
            stats["dropped_non_english"] += 1
            continue

        prio = _publisher_priority(source)
        candidates.append(
            (
                prio,
                -pub_dt.timestamp(),
                idx,
                {
                    "title": title,
                    "source": source or "Market News",
                    "published_utc": format_utc_iso(pub_dt),
                    "url": url,
                },
            )
        )

    # Preferred macro/market publishers first, then newest inside the window
    candidates.sort(key=lambda t: (t[0], t[1], t[2]))

    seen_titles: set[str] = set()
    seen_urls: set[str] = set()
    kept: list[dict[str, str]] = []
    for _prio, _neg_ts, _idx, rec in candidates:
        t_key = _headline_dedupe_key(rec["title"])
        u_val = rec["url"]
        if not t_key or t_key in seen_titles or (u_val and u_val in seen_urls):
            stats["dropped_duplicate"] += 1
            continue
        seen_titles.add(t_key)
        if u_val:
            seen_urls.add(u_val)
        kept.append(
            {
                "title": rec["title"],
                "source": rec["source"],
                "published_utc": rec["published_utc"],
            }
        )
        if len(kept) >= max_items:
            break

    # Hard zero-look-ahead invariant assertion
    for h in kept:
        dt = parse_published_utc(h["published_utc"])
        assert dt is not None and w_start <= dt <= w_end, (
            f"Look-ahead invariant violated: {h['published_utc']} outside [{w_start}, {w_end}]"
        )
    return kept, stats


def fetch_historical_premarket_news(
    trade_date: date,
    prior_close_date: date,
    *,
    max_items: int = DEFAULT_MAX_HEADLINES,
    massive_client: MassiveClient | None = None,
    massive_bulk_items: Sequence[dict[str, Any]] | None = None,
    session: requests.Session | None = None,
) -> tuple[list[dict[str, str]], dict[str, Any]]:
    """Fetch & strictly filter historical pre-market headlines inside `[T-1 16:00 ET, T 09:10 ET]`."""
    _, window_start_utc = compute_cutoff_utc(prior_close_date, "16:00")
    _, cutoff_utc = compute_cutoff_utc(trade_date, DEFAULT_CUTOFF_ET)

    http = session or requests.Session()
    raw_items: list[dict[str, Any]] = []
    used_sources: list[str] = []

    # Source 1: Date-bounded Google News RSS query
    after_d = (trade_date - timedelta(days=2)).isoformat()
    before_d = (trade_date + timedelta(days=1)).isoformat()
    query = f"{GOOGLE_NEWS_RSS_QUERY} after:{after_d} before:{before_d}"
    gn_url = f"https://news.google.com/rss/search?q={urllib.parse.quote(query)}&hl=en-US&gl=US&ceid=US:en"
    try:
        resp = http.get(
            gn_url,
            timeout=15.0,
            headers={"User-Agent": "NextClose/1.0 (+https://nextclose.ljding.com)"},
        )
        if resp.status_code == 200:
            gn_items = parse_google_news_rss(resp.text)
            if gn_items:
                raw_items.extend(gn_items)
                used_sources.append("google_news_rss")
    except Exception:
        pass

    # Source 2: Massive /v2/reference/news?ticker=SPY (bulk cache or rate-limited MassiveClient)
    if massive_bulk_items is not None:
        raw_items.extend(massive_bulk_items)
        if massive_bulk_items:
            used_sources.append("massive_news")
    elif massive_client is not None:
        try:
            mv_items = massive_client.fetch_reference_news(
                "SPY",
                published_gte_utc=format_utc_iso(window_start_utc),
                published_lte_utc=format_utc_iso(cutoff_utc),
                limit=50,
            )
            if mv_items:
                raw_items.extend(mv_items)
                used_sources.append("massive_news")
        except Exception:
            pass

    kept, stats = filter_historical_news_items(
        raw_items,
        window_start_utc=window_start_utc,
        cutoff_utc=cutoff_utc,
        max_items=max_items,
    )
    meta = {
        "window_start_utc": format_utc_iso(window_start_utc),
        "cutoff_utc": format_utc_iso(cutoff_utc),
        "sources": used_sources,
        "raw_count": len(raw_items),
        "kept_count": len(kept),
        "filter_stats": stats,
    }
    return kept, meta


# ---------------------------------------------------------------------------
# Historical Market Data Bundle (OHLC + Cross-Asset)
# ---------------------------------------------------------------------------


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
    headlines: list[dict[str, str]] | None = None,
    headlines_source: str | None = None,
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

    hl_list = list(headlines or [])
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
            "headlines": headlines_source or ("mock_news" if hl_list else "empty_replay"),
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
            "headlines": headlines_source or ("historical_news" if hl_list else "empty_replay"),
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
        headlines=hl_list,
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


# ---------------------------------------------------------------------------
# Report Renderers (`summary.md` & `ab-comparison.md`)
# ---------------------------------------------------------------------------


def render_replay_summary_md(
    *,
    records: Sequence[dict[str, Any]],
    scored: dict[str, Any],
    slots: Sequence[dict[str, Any]],
    start_date: str,
    end_date: str,
    mode: str,
    with_news: bool,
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

    variant = "With-News" if with_news else "No-News"
    lines: list[str] = [
        f"# NextClose — {n_days}-Day Historical Replay ({variant}: {start_date} to {end_date})",
        "",
        f"- **Mode:** `{mode}` · **Variant:** `{variant}` · **Prompt:** `{PROMPT_VERSION}` · **Trading Days:** `{n_days}`",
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

    lines.extend(["", "## Day-by-Day Breakdown", ""])
    if with_news:
        lines.append(
            "| Date | Open Gap | Actual SPY | VIX 1d | News | Gemini (CRPS) | GPT (CRPS) | Grok (CRPS) | Claude (CRPS) | Flat CRPS | Sample Top Headline |"
        )
        lines.append("|---|---:|---:|---:|---:|---|---|---|---|---:|---|")
    else:
        lines.append(
            "| Date | Open Gap | Actual SPY | VIX 1d | Gemini (CRPS) | GPT (CRPS) | Grok (CRPS) | Claude (CRPS) | Flat CRPS |"
        )
        lines.append("|---|---:|---:|---:|---|---|---|---|---:|")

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

        if with_news:
            hls = rec.get("headlines") or []
            top_hl = hls[0]["title"].replace("|", "/")[:68] if hls else "—"
            lines.append(
                f"| {rec['trade_date']} | {gap:+.2f}% | **{act:+.2f}%** | {vix_str} | {len(hls)} | "
                + " | ".join(cells)
                + f" | {flat_crps:.3f} | {top_hl} |"
            )
        else:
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
            "1. **Historical open-gap proxy:** Replay uses SPY's exact `(Open_T / Close_{T-1} - 1) * 100` opening gap (`premarket_source: \"historical_open_gap_proxy\"`).",
            (
                "2. **Strict pre-market news window:** Headlines were fetched from date-bounded Google News RSS and Massive `/v2/reference/news` and strictly filtered to `[T-1 16:00 ET, T 09:10 ET]` (UTC) with PR wires and non-English items removed."
                if with_news
                else "2. **No historical RSS headlines:** `headlines` left empty (`[]`) to isolate pure price + macro performance."
            ),
            f"3. **Small sample size:** `{n_days}` trading days is a diagnostic stress test, not a long-run evaluation.",
            "",
            "*Experimental benchmark only — not financial advice.*",
            "",
        ]
    )
    return "\n".join(lines)


def render_ab_comparison_md(
    *,
    no_news_records: Sequence[dict[str, Any]],
    with_news_records: Sequence[dict[str, Any]],
    no_news_scored: dict[str, Any],
    with_news_scored: dict[str, Any],
    slots: Sequence[dict[str, Any]],
) -> str:
    """Render paired head-to-head No-News vs. With-News A/B report (`ab-comparison.md`)."""
    no_by_id = {m["id"]: m for m in no_news_scored["models"]}
    yes_by_id = {m["id"]: m for m in with_news_scored["models"]}
    no_flat = next(b for b in no_news_scored["baselines"] if b["id"] == "premarket_flat")
    yes_flat = next(b for b in with_news_scored["baselines"] if b["id"] == "premarket_flat")

    n_days = with_news_scored["summary"]["settled_days"]
    no_map = {r["trade_date"]: r for r in no_news_records}
    yes_map = {r["trade_date"]: r for r in with_news_records}
    dates = sorted(yes_map.keys())

    # Verify identical market inputs between A and B
    max_flat_diff = abs(float(no_flat["mean_crps"]) - float(yes_flat["mean_crps"]))

    # Per-model counts
    def _cov_count(records: Sequence[dict[str, Any]], sid: str) -> int:
        return sum(1 for r in records if (r["settlement"]["results"].get(sid) or {}).get("in_1sigma"))

    total_yes_cost = sum(
        float((p.get("usage") or {}).get("cost") or 0.0)
        for r in with_news_records
        for p in (r.get("predictions") or {}).values()
    )
    total_no_cost = sum(
        float((p.get("usage") or {}).get("cost") or 0.0)
        for r in no_news_records
        for p in (r.get("predictions") or {}).values()
    )

    deltas = [float(yes_by_id[s["slot"]]["mean_crps"]) - float(no_by_id[s["slot"]]["mean_crps"]) for s in slots]
    avg_delta = sum(deltas) / len(deltas)
    improved_models = sum(1 for d in deltas if d < 0)

    lines: list[str] = [
        f"# NextClose — Paired A/B Replay: No-News vs. With-News ({dates[0]} to {dates[-1]})",
        "",
        f"- **Control (A — No-News):** (`headlines: []`, cost `${total_no_cost:.4f}`)",
        f"- **Treatment (B — With-News):** (strict `[T-1 16:00 ET, T 09:10 ET]` headlines, cost `${total_yes_cost:.4f}`)",
        f"- **Baseline Parity Check:** `Pre-market holds flat (VIX/√252)` CRPS = `{no_flat['mean_crps']:.4f}` (A) vs `{yes_flat['mean_crps']:.4f}` (B) (`|Δ| = {max_flat_diff:.6f}`)",
        f"- **Overall A/B Verdict:** Average model ΔCRPS = **`{avg_delta:+.4f}`** ({'improved' if avg_delta < 0 else 'worsened'} CRPS; **{improved_models}/{len(slots)}** models improved with pre-market news).",
        "",
        "## Head-to-Head Model Comparison (Negative ΔCRPS = News Helped)",
        "",
        "| Model | No-News CRPS | With-News CRPS | ΔCRPS | CRPSS (A → B) | MAE (A → B) | ±1σ Cov (A → B) | Mean σ (A → B) | Dir Hit (A → B) |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]

    for s_cfg in slots:
        sid = s_cfg["slot"]
        a = no_by_id[sid]
        b = yes_by_id[sid]
        d_crps = float(b["mean_crps"]) - float(a["mean_crps"])
        d_badge = f"**{d_crps:+.4f}**" + (" ✓" if d_crps < 0 else " ✗")
        cov_a = f"{_cov_count(no_news_records, sid)}/{n_days}"
        cov_b = f"{_cov_count(with_news_records, sid)}/{n_days}"
        dh_a = f"{a['directional_hit_rate']*100:.0f}%" if a["directional_hit_rate"] is not None else "—"
        dh_b = f"{b['directional_hit_rate']*100:.0f}%" if b["directional_hit_rate"] is not None else "—"
        lines.append(
            f"| **{s_cfg['display_name']}** | {a['mean_crps']:.4f} | {b['mean_crps']:.4f} | {d_badge} | "
            f"{a['crpss']:+.3f} → {b['crpss']:+.3f} | {a['mae_pct']:.2f}% → {b['mae_pct']:.2f}% | "
            f"{cov_a} → {cov_b} | ±{a['mean_sigma_pct']:.2f}% → ±{b['mean_sigma_pct']:.2f}% | {dh_a} → {dh_b} |"
        )

    lines.append(
        f"| *Pre-market flat (VIX/√252)* | {no_flat['mean_crps']:.4f} | {yes_flat['mean_crps']:.4f} | "
        f"+0.0000 | +0.000 → +0.000 | {no_flat['mae_pct']:.2f}% | "
        f"{int(round(no_flat['coverage_1sigma']*n_days))}/{n_days} | ±{no_flat['mean_sigma_pct']:.2f}% | "
        f"{no_flat['directional_hit_rate']*100:.0f}% |"
    )

    # Concrete day-level analysis on the two biggest breakout days (2026-12-10 and 2026-12-17, or top 2 by |actual|)
    by_mag = sorted(
        with_news_records,
        key=lambda r: abs(float(r["settlement"]["actual_pct_change"])),
        reverse=True,
    )
    focus_dates = [r["trade_date"] for r in by_mag[:2]]
    for must_d in ("2026-12-10", "2026-12-17"):
        if must_d in yes_map and must_d not in focus_dates:
            focus_dates.append(must_d)
    focus_dates.sort()

    lines.extend(["", "## Biggest Move Day Deep-Dive (Did Pre-Market News Help or Hurt?)", ""])
    for d_str in focus_dates:
        rec_a = no_map.get(d_str)
        rec_b = yes_map.get(d_str)
        if not rec_a or not rec_b:
            continue
        act = float(rec_b["settlement"]["actual_pct_change"])
        gap = float(rec_b["premarket_pct"])
        hls = rec_b.get("headlines") or []
        lines.append(f"### {d_str}: SPY {act:+.2f}% (Open Gap {gap:+.2f}%, {len(hls)} Pre-Market Headlines)")
        lines.append("")
        if hls:
            lines.append("Top pre-market headlines passed to models:")
            for h in hls[:3]:
                lines.append(f"- `{h['published_utc']}` ({h['source']}): {h['title']}")
            lines.append("")
        lines.append("| Model | No-News Call (CRPS) | With-News Call (CRPS) | ΔCRPS | With-News Reason |")
        lines.append("|---|---|---|---:|---|")
        for s_cfg in slots:
            sid = s_cfg["slot"]
            pa, pb = rec_a["predictions"][sid], rec_b["predictions"][sid]
            ea, eb = rec_a["settlement"]["results"][sid], rec_b["settlement"]["results"][sid]
            dc = float(eb["crps"]) - float(ea["crps"])
            reason = str(pb.get("reason") or "").replace("|", "/")
            lines.append(
                f"| **{s_cfg['display_name']}** | `{pa['mu_pct']:+.2f}±{pa['sigma_pct']:.2f}` ({ea['crps']:.3f}) | "
                f"`{pb['mu_pct']:+.2f}±{pb['sigma_pct']:.2f}` ({eb['crps']:.3f}) | {dc:+.3f} | {reason} |"
            )
        lines.append("")

    # Headline count per day summary
    lines.extend(["## Pre-Market Headline Coverage by Trading Day", "", "| Date | Window (UTC) | Kept Headlines | Max Headline Timestamp |", "|---|---|---:|---|"])
    for d_str in dates:
        rec_b = yes_map[d_str]
        hls = rec_b.get("headlines") or []
        meta = rec_b.get("news_meta") or {}
        max_ts = max((h["published_utc"] for h in hls), default="—")
        win = f"`{meta.get('window_start_utc', '—')}` → `{meta.get('cutoff_utc', rec_b.get('cutoff_utc', '—'))}`"
        lines.append(f"| {d_str} | {win} | {len(hls)} | `{max_ts}` |")

    lines.extend(["", "*Experimental benchmark only — not financial advice.*", ""])
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Main Replay Orchestrator
# ---------------------------------------------------------------------------


def run_historical_replay(
    *,
    start_date: date,
    end_date: date,
    mock: bool,
    root_dir: Path,
    out_dir: Path,
    with_news: bool = False,
    compare_dir: Path | None = None,
    retest_dir: Path | None = None,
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

    # Check before any paid calls. Otherwise an old replay could be scored
    # and published in a new summary under the current model names.
    lineup = {slot.slot: slot.model_id for slot in slots}

    def same_lineup(record: dict[str, Any]) -> bool:
        return {key: p.get("model_id") for key, p in record["predictions"].items()} == lineup

    records_dir = out_dir / "records"
    for path in records_dir.glob("????-??-??.json"):
        if not same_lineup(json.loads(path.read_text(encoding="utf-8"))):
            raise ValueError(f"{path} uses different models. Choose a fresh --out-dir to preserve that replay.")

    bundle = fetch_historical_market_bundle(start_date, end_date, mock=mock)
    trading_dates = [
        date.fromisoformat(d)
        for d in sorted(bundle["spy"].keys())
        if start_date.isoformat() <= d <= end_date.isoformat()
    ]
    if not trading_dates:
        raise ValueError(f"No SPY trading dates found in [{start_date}, {end_date}]")

    # Optional single bulk Massive news fetch across the whole window (obeying 12.6s spacing!)
    massive_bulk_news: list[dict[str, Any]] | None = None
    if with_news and not mock and retest_dir is None:
        m_key = load_secret_key("MASSIVE_API_KEY")
        if m_key:
            mc = MassiveClient(api_key=m_key)
            _, bulk_start = compute_cutoff_utc(start_date - timedelta(days=5), "16:00")
            _, bulk_end = compute_cutoff_utc(end_date, DEFAULT_CUTOFF_ET)
            try:
                massive_bulk_news = mc.fetch_reference_news(
                    "SPY",
                    published_gte_utc=format_utc_iso(bulk_start),
                    published_lte_utc=format_utc_iso(bulk_end),
                    limit=500,
                )
            except Exception:
                massive_bulk_news = []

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

    records_dir.mkdir(parents=True, exist_ok=True)
    settled_records: list[dict[str, Any]] = []
    http_session = requests.Session()

    for idx, td in enumerate(trading_dates, start=1):
        original = None
        if retest_dir is not None:
            source = retest_dir / "records" / f"{td.isoformat()}.json"
            original = json.loads(source.read_text(encoding="utf-8"))
            if original["trade_date"] != td.isoformat() or original["with_news"] != with_news:
                raise ValueError(f"Incompatible replay source {source}")
        cache_path = records_dir / f"{td.isoformat()}.json"
        if cache_path.is_file():
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            if (
                cached.get("mode") == ("mock" if mock else "live")
                and cached.get("prompt_version") == PROMPT_VERSION
                and bool(cached.get("with_news", False)) == bool(with_news)
                and (original is None or cached["packet_sha256"] == original["packet_sha256"])
            ):
                cached["day_number"] = idx
                settled_records.append(cached)
                print(f"[Replay {idx}/{len(trading_dates)}] {td.isoformat()} loaded from cache")
                continue

        # Determine prior close date strictly < td
        prior_dates = sorted(d for d in bundle["spy"].keys() if d < td.isoformat())
        prior_date = date.fromisoformat(prior_dates[-1])

        day_headlines: list[dict[str, str]] = []
        news_meta: dict[str, Any] = {}
        hl_source = "empty_replay"
        if with_news:
            if original is not None:
                day_headlines = original["headlines"]
                news_meta = original["news_meta"]
                hl_source = "mock_premarket_news" if mock else "+".join(news_meta.get("sources") or ["none"])
            elif mock:
                _, cutoff_utc = compute_cutoff_utc(td, DEFAULT_CUTOFF_ET)
                day_headlines = generate_mock_headlines(td, cutoff_utc, max_items=DEFAULT_MAX_HEADLINES)
                hl_source = "mock_premarket_news"
                news_meta = {
                    "window_start_utc": format_utc_iso(compute_cutoff_utc(prior_date, "16:00")[1]),
                    "cutoff_utc": format_utc_iso(cutoff_utc),
                    "sources": ["mock"],
                    "kept_count": len(day_headlines),
                }
            else:
                day_headlines, news_meta = fetch_historical_premarket_news(
                    td,
                    prior_date,
                    max_items=DEFAULT_MAX_HEADLINES,
                    massive_bulk_items=massive_bulk_news,
                    session=http_session,
                )
                hl_source = "+".join(news_meta.get("sources") or ["none"])

        packet, actual_close = build_historical_replay_packet(
            td,
            bundle,
            headlines=day_headlines,
            headlines_source=hl_source,
        )
        if original is not None:
            if packet["packet_sha256"] != original["packet_sha256"]:
                raise ValueError(f"Reconstructed packet differs from original replay on {td}")
            # Keep the same settlement even if the vendor revised a historical close.
            actual_close = float(original["settlement"]["actual_close"])
        payload = packet["payload"]
        messages = build_messages(packet)
        now_utc = utc_now_iso()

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
            "with_news": bool(with_news),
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
            "headlines": day_headlines,
            "news_meta": news_meta,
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
            f"actual={act_pct:+.2f}% vix1d={vix_1d} news={len(day_headlines)}"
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
        with_news=with_news,
        biggest_day=biggest_day,
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    summary_path = out_dir / "summary.md"
    summary_path.write_text(summary_md, encoding="utf-8")

    replay_summary = build_weekly_summary(settled_records, config["slots"], week_number=1)
    cumulative_png = write_weekly_cumulative_png(
        replay_summary,
        out_dir,
        out_filename="cumulative.png",
        title_override=f"NextClose · {len(settled_records)}-Day Replay ({'With News' if with_news else 'No News'})",
    )
    biggest_png = _render_daily_png(
        biggest_day,
        config["slots"],
        out_dir / "biggest-move-evening.png",
        include_actual=True,
    )

    ab_md_path: Path | None = None
    ab_png_path: Path | None = None
    if with_news and compare_dir is not None and (compare_dir / "records").is_dir():
        no_news_records = sorted(
            [json.loads(p.read_text(encoding="utf-8")) for p in (compare_dir / "records").glob("*.json")],
            key=lambda r: r["trade_date"],
        )
        if any(not same_lineup(r) for r in no_news_records):
            print("Skipping A/B comparison because the no-news replay used different models.")
        elif no_news_records:
            no_news_scored = score_arena(no_news_records, config["slots"])
            ab_md = render_ab_comparison_md(
                no_news_records=no_news_records,
                with_news_records=settled_records,
                no_news_scored=no_news_scored,
                with_news_scored=scored,
                slots=config["slots"],
            )
            ab_md_path = out_dir / "ab-comparison.md"
            ab_md_path.write_text(ab_md, encoding="utf-8")
            ab_png_path = write_ab_crps_comparison_png(
                no_news_scored,
                scored,
                out_dir / "ab-crps-comparison.png",
                date_range_label=f"{trading_dates[0].isoformat()} to {trading_dates[-1].isoformat()} ({len(trading_dates)} trading days)",
            )

    return {
        "records": settled_records,
        "scored": scored,
        "biggest_day": biggest_day,
        "summary_path": summary_path,
        "cumulative_png": cumulative_png,
        "biggest_png": biggest_png,
        "ab_md_path": ab_md_path,
        "ab_png_path": ab_png_path,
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
    parser.add_argument("--with-news", action="store_true", help="Include strictly filtered pre-market historical headlines.")
    parser.add_argument("--compare-dir", type=Path, default=None, help="Baseline No-News replay dir for A/B report & chart.")
    parser.add_argument("--retest-dir", type=Path, help="Reuse an earlier replay's headlines and settlements and verify packet hashes.")
    parser.add_argument("--out-dir", type=Path, default=None, help="Output directory.")
    parser.add_argument("--root", type=Path, default=None, help="Override repository root directory.")
    parser.add_argument("--config", type=Path, default=None, help="Override path to config/models.json.")

    args = parser.parse_args(argv)
    root_dir = (args.root or default_repo_root()).resolve()
    default_out = root_dir / "drafts" / ("replay-flagship-news" if args.with_news else "replay-flagship")
    out_dir = (args.out_dir or default_out).resolve()
    compare_dir = args.compare_dir.resolve() if args.compare_dir else (
        (root_dir / "drafts" / "replay-flagship") if args.with_news else None
    )

    res = run_historical_replay(
        start_date=date.fromisoformat(args.start),
        end_date=date.fromisoformat(args.end),
        mock=bool(args.mock),
        root_dir=root_dir,
        out_dir=out_dir,
        with_news=bool(args.with_news),
        compare_dir=compare_dir,
        retest_dir=args.retest_dir,
        config_path=args.config,
    )
    print(f"Summary written:  {res['summary_path']}")
    print(f"Cumulative PNG:   {res['cumulative_png']}")
    print(f"Biggest-move PNG: {res['biggest_png']}")
    if res["ab_md_path"]:
        print(f"A/B Comparison:   {res['ab_md_path']}")
    if res["ab_png_path"]:
        print(f"A/B CRPS PNG:     {res['ab_png_path']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
