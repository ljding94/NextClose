"""Frozen pre-market daily data packet builder for NextClose (Season 1)."""

from __future__ import annotations

import email.utils
import hashlib
import json
import math
import os
import re
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence
from zoneinfo import ZoneInfo

import requests

from arena.calendar_utils import (
    latest_trading_day_on_or_before,
    market_session_type,
    previous_trading_day,
    recent_trading_days,
)

SCHEMA_VERSION = "2.0"
MASSIVE_BASE_URL = "https://api.massive.com"
MASSIVE_MIN_SPACING_SECONDS = 12.6
DEFAULT_SPY_LOOKBACK_DAYS = 20
DEFAULT_MAX_HEADLINES = 8
DEFAULT_CUTOFF_ET = "09:10"
VOL_FLOOR_PCT = 0.20
ET_TZ = ZoneInfo("America/New_York")

INTERNATIONAL_SPECS: tuple[tuple[str, str, str], ...] = (
    ("N225", "^N225", "Nikkei 225"),
    ("GDAXI", "^GDAXI", "DAX Performance Index"),
)

PREMARKET_ETF_SPECS: tuple[tuple[str, str, str], ...] = (
    ("QQQ", "QQQ", "Invesco QQQ Trust (Nasdaq-100)"),
    ("IWM", "IWM", "iShares Russell 2000 ETF"),
    ("TLT", "TLT", "iShares 20+ Year Treasury Bond ETF"),
)

MACRO_SPECS: tuple[tuple[str, str, str], ...] = (
    ("VIX", "^VIX", "CBOE Volatility Index"),
    ("TNX", "^TNX", "10Y US Treasury Yield"),
    ("DXY", "DX-Y.NYB", "US Dollar Index"),
    ("WTI", "CL=F", "WTI Crude Oil"),
    ("BTC", "BTC-USD", "Bitcoin (USD)"),
)

DEFAULT_RSS_FEEDS: tuple[tuple[str, str], ...] = (
    ("Yahoo Finance", "https://finance.yahoo.com/news/rssindex"),
    ("CNBC Markets", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=20910258"),
    ("CNBC Top News", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100003114"),
    ("MarketWatch", "https://feeds.content.dowjones.io/public/rss/mw_topstories"),
)

_MOCK_ANCHOR_DATE = date(2025, 10, 1)
_MOCK_ANCHOR_SPY = 585.00


def canonical_json(obj: Any) -> str:
    """Serialize `obj` into canonical deterministic JSON for hashing and prompts."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def compute_packet_sha256(payload: dict[str, Any]) -> str:
    """Compute SHA-256 hex digest of a packet's canonical JSON payload."""
    encoded = canonical_json(payload).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def verify_packet_sha256(packet: dict[str, Any]) -> bool:
    """Verify that `packet['packet_sha256']` matches `packet['payload']`."""
    expected = packet.get("packet_sha256")
    payload = packet.get("payload")
    if not isinstance(expected, str) or not isinstance(payload, dict):
        return False
    return compute_packet_sha256(payload) == expected


def compute_cutoff_utc(
    trade_date: date,
    cutoff_et: str = DEFAULT_CUTOFF_ET,
) -> tuple[str, datetime]:
    """Return `(cutoff_et_label, cutoff_utc_dt)` for `trade_date` in America/New_York."""
    parts = cutoff_et.strip().split(":")
    if len(parts) != 2:
        raise ValueError(f"cutoff_et must be HH:MM, got {cutoff_et!r}")
    hour, minute = int(parts[0]), int(parts[1])
    local_dt = datetime(trade_date.year, trade_date.month, trade_date.day, hour, minute, tzinfo=ET_TZ)
    utc_dt = local_dt.astimezone(timezone.utc)
    return f"{trade_date.isoformat()} {hour:02d}:{minute:02d} ET", utc_dt


def format_utc_iso(dt: datetime) -> str:
    """Format a timezone-aware datetime as canonical `YYYY-MM-DDTHH:MM:SSZ`."""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_dotenv_value(path: Path, key_name: str) -> str | None:
    """Read a single key from a .env file without logging or exporting its value."""
    if not path.is_file():
        return None
    try:
        content = path.read_text(encoding="utf-8")
    except OSError:
        return None

    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        if k.strip() != key_name:
            continue
        val = v.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        return val or None
    return None


def load_secret_key(
    key_name: str,
    fallback_env_paths: Sequence[Path] | None = None,
) -> str | None:
    """Resolve a secret key from environment or fallback .env files (never logged)."""
    env_val = os.getenv(key_name)
    if env_val and env_val.strip():
        return env_val.strip()

    paths = (
        list(fallback_env_paths)
        if fallback_env_paths is not None
        else [Path.cwd() / ".env", Path.home() / ".hermes" / ".env"]
    )
    for env_path in paths:
        val = _parse_dotenv_value(env_path, key_name)
        if val:
            return val
    return None


def _redact_secret(text: str, secret: str | None) -> str:
    """Scrub a secret token from any error message."""
    if not secret:
        return text
    return text.replace(secret, "[REDACTED]")


class MassiveClient:
    """Minimal Massive REST client with Bearer auth, UTC date labels, and 12.6s spacing."""

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = MASSIVE_BASE_URL,
        min_spacing_seconds: float = MASSIVE_MIN_SPACING_SECONDS,
        timeout_seconds: float = 20.0,
        session: requests.Session | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self._api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.min_spacing_seconds = float(min_spacing_seconds)
        self.timeout_seconds = float(timeout_seconds)
        self._session = session or requests.Session()
        self._clock = clock
        self._sleeper = sleeper
        self._last_request_ts: float | None = None

    def _wait_for_rate_limit(self) -> None:
        if self._last_request_ts is None:
            return
        elapsed = self._clock() - self._last_request_ts
        remaining = self.min_spacing_seconds - elapsed
        if remaining > 0:
            self._sleeper(remaining)

    def fetch_daily_adjusted_bars(
        self,
        ticker: str,
        start_date: date,
        end_date: date,
    ) -> list[dict[str, Any]]:
        """Fetch split-adjusted daily bars from Massive using UTC date labels."""
        self._wait_for_rate_limit()
        url = (
            f"{self.base_url}/v2/aggs/ticker/{ticker.upper()}/range/1/day/"
            f"{start_date.isoformat()}/{end_date.isoformat()}"
        )
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Accept": "application/json",
        }
        params = {
            "adjusted": "true",
            "sort": "asc",
            "limit": 120,
        }
        try:
            response = self._session.get(
                url,
                headers=headers,
                params=params,
                timeout=self.timeout_seconds,
            )
            self._last_request_ts = self._clock()
            response.raise_for_status()
            body = response.json()
        except Exception as exc:
            safe_msg = _redact_secret(str(exc), self._api_key)
            raise RuntimeError(f"Massive API request failed for {ticker}: {safe_msg}") from None

        results = body.get("results") or []
        bars: list[dict[str, Any]] = []
        for row in results:
            ts_ms = row.get("t")
            close_val = row.get("c")
            if ts_ms is None or close_val is None:
                continue
            utc_day = datetime.fromtimestamp(float(ts_ms) / 1000.0, tz=timezone.utc).strftime(
                "%Y-%m-%d"
            )
            bars.append({"date": utc_day, "close": round(float(close_val), 4)})
        bars.sort(key=lambda b: b["date"])
        return bars

    def fetch_reference_news(
        self,
        ticker: str,
        *,
        published_gte_utc: str,
        published_lte_utc: str,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Fetch ticker news from Massive /v2/reference/news with strict 12.6s rate spacing."""
        self._wait_for_rate_limit()
        url = f"{self.base_url}/v2/reference/news"
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Accept": "application/json",
        }
        params = {
            "ticker": ticker.upper(),
            "published_utc.gte": published_gte_utc,
            "published_utc.lte": published_lte_utc,
            "order": "desc",
            "limit": int(limit),
        }
        try:
            response = self._session.get(
                url,
                headers=headers,
                params=params,
                timeout=self.timeout_seconds,
            )
            self._last_request_ts = self._clock()
            response.raise_for_status()
            body = response.json()
        except Exception as exc:
            safe_msg = _redact_secret(str(exc), self._api_key)
            raise RuntimeError(f"Massive news request failed for {ticker}: {safe_msg}") from None

        results = body.get("results") or []
        items: list[dict[str, Any]] = []
        for row in results:
            pub_name = ((row.get("publisher") or {}).get("name") or "").strip()
            items.append(
                {
                    "title": str(row.get("title") or "").strip(),
                    "source": pub_name or "Massive News",
                    "published_utc": str(row.get("published_utc") or "").strip(),
                    "url": str(row.get("article_url") or "").strip(),
                }
            )
        return items


def _compute_daily_pct_changes(
    raw_bars: Sequence[dict[str, Any]],
    lookback_days: int = DEFAULT_SPY_LOOKBACK_DAYS,
) -> list[dict[str, Any]]:
    """Attach daily % changes to sorted bars and slice to the latest `lookback_days`."""
    deduped: dict[str, float] = {}
    for bar in raw_bars:
        deduped[str(bar["date"])] = round(float(bar["close"]), 4)
    ordered_dates = sorted(deduped.keys())

    enriched: list[dict[str, Any]] = []
    prev_close: float | None = None
    for d_str in ordered_dates:
        close_val = deduped[d_str]
        if prev_close is not None and prev_close > 0:
            pct = round(((close_val / prev_close) - 1.0) * 100.0, 4)
        else:
            pct = None
        enriched.append({"date": d_str, "close": close_val, "pct_change": pct})
        prev_close = close_val

    if lookback_days > 0 and len(enriched) > lookback_days:
        return enriched[-lookback_days:]
    return enriched


def compute_realized_vol_20d(
    spy_history: Sequence[dict[str, Any]],
    *,
    floor_pct: float = VOL_FLOOR_PCT,
) -> float:
    """Compute trailing sample std dev of SPY Close-to-Close % returns (floored at 0.20%)."""
    rets = [
        float(bar["pct_change"])
        for bar in spy_history
        if bar.get("pct_change") is not None
    ]
    if len(rets) < 2:
        return round(max(0.90, floor_pct), 4)
    mean_r = sum(rets) / len(rets)
    variance = sum((r - mean_r) ** 2 for r in rets) / (len(rets) - 1)
    vol = math.sqrt(max(0.0, variance))
    return round(max(vol, floor_pct), 4)


def compute_vix_1d_implied(vix_close: float | None) -> float | None:
    """Convert annualized VIX index level into 1-day implied +/-1-sigma % move (VIX / sqrt(252))."""
    if vix_close is None:
        return None
    val = float(vix_close)
    if not math.isfinite(val) or val <= 0:
        return None
    return round(val / math.sqrt(252.0), 4)


def _fetch_spy_via_yfinance(
    as_of: date,
    lookback_days: int = DEFAULT_SPY_LOOKBACK_DAYS,
) -> list[dict[str, Any]]:
    """Fetch split/dividend-adjusted SPY daily closes via yfinance with UTC date labels."""
    import yfinance as yf

    start = as_of - timedelta(days=max(lookback_days * 3, 55))
    end = as_of + timedelta(days=2)
    df = yf.download(
        "SPY",
        start=start.isoformat(),
        end=end.isoformat(),
        interval="1d",
        auto_adjust=True,
        progress=False,
        threads=False,
    )
    if df is None or df.empty:
        raise RuntimeError("Yahoo Finance returned empty SPY history")

    close_col = df["Close"]
    if hasattr(close_col, "columns"):
        close_col = close_col.iloc[:, 0]

    bars: list[dict[str, Any]] = []
    for idx, val in close_col.items():
        if val is None or val != val:
            continue
        if hasattr(idx, "tz_convert") and idx.tzinfo is not None:
            utc_date_str = idx.tz_convert("UTC").strftime("%Y-%m-%d")
        else:
            utc_date_str = idx.strftime("%Y-%m-%d")
        if utc_date_str <= as_of.isoformat():
            bars.append({"date": utc_date_str, "close": round(float(val), 4)})
    if not bars:
        raise RuntimeError("Yahoo Finance returned no SPY bars on or before as_of date")
    return _compute_daily_pct_changes(bars, lookback_days=lookback_days)


def fetch_spy_history(
    as_of: date,
    *,
    lookback_days: int = DEFAULT_SPY_LOOKBACK_DAYS,
    massive_client: MassiveClient | None = None,
    fallback_env_paths: Sequence[Path] | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """Fetch SPY adjusted daily history up to `as_of`: Massive primary, Yahoo fallback."""
    start = as_of - timedelta(days=max(lookback_days * 3, 55))

    client = massive_client
    if client is None:
        api_key = load_secret_key("MASSIVE_API_KEY", fallback_env_paths=fallback_env_paths)
        if api_key:
            client = MassiveClient(api_key=api_key)

    massive_bars: list[dict[str, Any]] = []
    if client is not None:
        try:
            raw_bars = client.fetch_daily_adjusted_bars("SPY", start, as_of)
            massive_bars = [b for b in raw_bars if b["date"] <= as_of.isoformat()]
            if massive_bars and massive_bars[-1]["date"] >= as_of.isoformat():
                return _compute_daily_pct_changes(massive_bars, lookback_days=lookback_days), "massive"
        except Exception:
            massive_bars = []

    try:
        yf_bars = _fetch_spy_via_yfinance(as_of, lookback_days=lookback_days)
    except Exception:
        if massive_bars:
            return _compute_daily_pct_changes(massive_bars, lookback_days=lookback_days), "massive"
        raise

    if massive_bars:
        if yf_bars and yf_bars[-1]["date"] > massive_bars[-1]["date"]:
            # Merge Massive historical bars with fresher Yahoo close bar(s) not yet posted on Massive EOD.
            last_massive = massive_bars[-1]["date"]
            newer = [b for b in yf_bars if b["date"] > last_massive]
            merged = list(massive_bars) + [{"date": b["date"], "close": b["close"]} for b in newer]
            return _compute_daily_pct_changes(merged, lookback_days=lookback_days), "massive+yfinance"
        return _compute_daily_pct_changes(massive_bars, lookback_days=lookback_days), "massive"

    return yf_bars, "yfinance"


def _extract_latest_intraday_before_cutoff(
    symbol: str,
    cutoff_utc: datetime,
) -> tuple[float, datetime] | None:
    """Fetch latest yfinance pre/post-market price strictly at or before `cutoff_utc`."""
    import yfinance as yf

    try:
        df = yf.download(
            symbol,
            period="5d",
            interval="5m",
            prepost=True,
            auto_adjust=True,
            progress=False,
            threads=False,
        )
        if df is None or df.empty:
            return None
        close_col = df["Close"]
        if hasattr(close_col, "columns"):
            close_col = close_col.iloc[:, 0]

        latest: tuple[float, datetime] | None = None
        for idx, val in close_col.items():
            if val is None or val != val:
                continue
            ts = idx.to_pydatetime() if hasattr(idx, "to_pydatetime") else idx
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            else:
                ts = ts.astimezone(timezone.utc)
            # Yahoo timestamps mark the start of a five-minute candle.
            if ts + timedelta(minutes=5) <= cutoff_utc:
                latest = (float(val), ts)
        return latest
    except Exception:
        return None


def _fetch_daily_series_snapshot(
    specs: Sequence[tuple[str, str, str]],
    as_of: date,
    *,
    cutoff_utc: datetime | None = None,
    include_premarket: bool = False,
) -> dict[str, dict[str, Any]]:
    """Fetch daily closes (and optional pre-market move) for a ticker group via yfinance."""
    import yfinance as yf

    start = as_of - timedelta(days=14)
    end = as_of + timedelta(days=2)
    snapshot: dict[str, dict[str, Any]] = {}

    for code, symbol, name in specs:
        entry: dict[str, Any] = {
            "symbol": symbol,
            "name": name,
            "as_of": None,
            "close": None,
            "pct_change": None,
        }
        if include_premarket:
            entry["premarket_pct"] = None
            entry["snapshot_utc"] = None
        try:
            df = yf.download(
                symbol,
                start=start.isoformat(),
                end=end.isoformat(),
                interval="1d",
                auto_adjust=True,
                progress=False,
                threads=False,
            )
            if df is not None and not df.empty:
                close_col = df["Close"]
                if hasattr(close_col, "columns"):
                    close_col = close_col.iloc[:, 0]
                rows: list[tuple[str, float]] = []
                for idx, val in close_col.items():
                    if val is None or val != val:
                        continue
                    if hasattr(idx, "tz_convert") and idx.tzinfo is not None:
                        d_str = idx.tz_convert("UTC").strftime("%Y-%m-%d")
                    else:
                        d_str = idx.strftime("%Y-%m-%d")
                    if d_str <= as_of.isoformat():
                        rows.append((d_str, float(val)))
                if rows:
                    last_date, last_close = rows[-1]
                    entry["as_of"] = last_date
                    entry["close"] = round(last_close, 4)
                    if len(rows) >= 2 and rows[-2][1] > 0:
                        prev_close = rows[-2][1]
                        entry["pct_change"] = round(((last_close / prev_close) - 1.0) * 100.0, 4)
                    if include_premarket and cutoff_utc is not None and last_close > 0:
                        pm = _extract_latest_intraday_before_cutoff(symbol, cutoff_utc)
                        if pm is not None:
                            pm_price, pm_ts = pm
                            entry["premarket_pct"] = round(((pm_price / last_close) - 1.0) * 100.0, 4)
                            entry["snapshot_utc"] = format_utc_iso(pm_ts)
        except Exception:
            pass
        snapshot[code] = entry

    return snapshot


def fetch_spy_premarket_snapshot(
    prior_close: float,
    cutoff_utc: datetime,
    *,
    prior_close_date: date,
) -> dict[str, Any]:
    """Fetch SPY pre-market % move vs yesterday's close (yfinance prepost -> ES=F fallback)."""
    spy_pm = _extract_latest_intraday_before_cutoff("SPY", cutoff_utc)
    if spy_pm is not None and prior_close > 0:
        price, ts = spy_pm
        return {
            "prior_close": round(float(prior_close), 4),
            "premarket_price": round(price, 4),
            "premarket_pct": round(((price / float(prior_close)) - 1.0) * 100.0, 4),
            "premarket_source": "yfinance:SPY_prepost",
            "snapshot_utc": format_utc_iso(ts),
        }

    # Fallback: E-mini S&P 500 futures (ES=F) % move vs prior daily close
    es_daily = _fetch_daily_series_snapshot(
        [("ES", "ES=F", "E-Mini S&P 500 Futures")],
        prior_close_date,
    )["ES"]
    es_pm = _extract_latest_intraday_before_cutoff("ES=F", cutoff_utc)
    if es_pm is not None and es_daily.get("close"):
        es_price, ts = es_pm
        es_prev = float(es_daily["close"])
        return {
            "prior_close": round(float(prior_close), 4),
            "premarket_price": None,
            "premarket_pct": round(((es_price / es_prev) - 1.0) * 100.0, 4),
            "premarket_source": "yfinance:ES=F_fallback",
            "snapshot_utc": format_utc_iso(ts),
        }

    return {
        "prior_close": round(float(prior_close), 4),
        "premarket_price": None,
        "premarket_pct": 0.0,
        "premarket_source": "unavailable_flat_fallback",
        "snapshot_utc": format_utc_iso(cutoff_utc),
    }


def fetch_macro_snapshot(as_of: date) -> tuple[dict[str, dict[str, Any]], str]:
    """Fetch macro indicators (VIX, TNX, DXY, WTI, BTC) as of `as_of` via yfinance."""
    return _fetch_daily_series_snapshot(MACRO_SPECS, as_of), "yfinance"


def fetch_international_snapshot(as_of: date) -> tuple[dict[str, dict[str, Any]], str]:
    """Fetch overnight international indices (Nikkei ^N225, DAX ^GDAXI) via yfinance."""
    return _fetch_daily_series_snapshot(INTERNATIONAL_SPECS, as_of), "yfinance"


def fetch_premarket_etfs_snapshot(
    prior_close_date: date,
    cutoff_utc: datetime,
) -> tuple[dict[str, dict[str, Any]], str]:
    """Fetch key ETFs (QQQ, IWM, TLT) with pre-market % moves <= cutoff_utc via yfinance."""
    return (
        _fetch_daily_series_snapshot(
            PREMARKET_ETF_SPECS,
            prior_close_date,
            cutoff_utc=cutoff_utc,
            include_premarket=True,
        ),
        "yfinance",
    )


# ---------------------------------------------------------------------------
# Strict RSS headline parsing & look-ahead guard (published_utc <= cutoff_utc)
# ---------------------------------------------------------------------------


def _strip_html(text: str) -> str:
    cleaned = re.sub(r"<[^>]+>", " ", text or "")
    return re.sub(r"\s+", " ", cleaned).strip()


def _headline_dedupe_key(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()


def parse_published_utc(raw_published: str | None) -> datetime | None:
    """Parse an RSS/Atom timestamp into a UTC datetime; return None if missing or naive."""
    if not raw_published or not isinstance(raw_published, str):
        return None
    text = raw_published.strip()
    if not text:
        return None

    # Try RFC 2822 (RSS 2.0 pubDate)
    try:
        dt = email.utils.parsedate_to_datetime(text)
        if dt is not None and dt.tzinfo is not None:
            return dt.astimezone(timezone.utc)
    except (TypeError, ValueError, IndexError):
        pass

    # Try ISO-8601 (Atom published/updated)
    try:
        iso_candidate = text[:-1] + "+00:00" if text.endswith("Z") else text
        dt = datetime.fromisoformat(iso_candidate)
        if dt.tzinfo is not None:
            return dt.astimezone(timezone.utc)
    except ValueError:
        pass

    return None


def parse_rss_headlines(xml_text: str, source_name: str) -> list[dict[str, str]]:
    """Parse RSS 2.0 or Atom feed XML into raw headline records."""
    items: list[dict[str, str]] = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return items

    for item in root.findall(".//item"):
        title = _strip_html(item.findtext("title") or "")
        link = (item.findtext("link") or "").strip()
        pub = (item.findtext("pubDate") or "").strip()
        if title:
            items.append({"title": title, "source": source_name, "published": pub, "url": link})

    if not items:
        for entry in root.iter():
            if entry.tag.endswith("}entry") or entry.tag == "entry":
                title = ""
                link = ""
                pub = ""
                for child in entry:
                    tag = child.tag.split("}")[-1]
                    if tag == "title" and child.text:
                        title = _strip_html(child.text)
                    elif tag == "link":
                        link = (child.attrib.get("href") or child.text or "").strip()
                    elif tag in ("published", "updated") and child.text and not pub:
                        pub = child.text.strip()
                if title:
                    items.append({"title": title, "source": source_name, "published": pub, "url": link})

    return items


def filter_and_deduplicate_headlines(
    raw_items: Iterable[dict[str, str]],
    *,
    cutoff_utc: datetime,
    max_items: int = DEFAULT_MAX_HEADLINES,
) -> tuple[list[dict[str, str]], int]:
    """Hard look-ahead guard: drop missing or post-cutoff timestamps, then deduplicate."""
    cutoff = cutoff_utc.astimezone(timezone.utc)
    valid_items: list[tuple[datetime, int, dict[str, str]]] = []
    dropped_count = 0

    for idx, item in enumerate(raw_items):
        title = _strip_html(item.get("title", ""))
        if not title:
            dropped_count += 1
            continue
        pub_raw = item.get("published_utc") or item.get("published") or ""
        pub_dt = parse_published_utc(pub_raw)
        if pub_dt is None or pub_dt > cutoff:
            dropped_count += 1
            continue
        valid_items.append((pub_dt, idx, item))

    # Sort newest-first (tie-break by original feed order) for deterministic selection
    valid_items.sort(key=lambda pair: (-pair[0].timestamp(), pair[1]))

    seen_titles: set[str] = set()
    seen_urls: set[str] = set()
    result: list[dict[str, str]] = []

    for pub_dt, _idx, item in valid_items:
        title = _strip_html(item.get("title", ""))
        title_key = _headline_dedupe_key(title)
        url = (item.get("url") or "").strip()
        if not title_key or title_key in seen_titles:
            continue
        if url and url in seen_urls:
            continue
        seen_titles.add(title_key)
        if url:
            seen_urls.add(url)
        result.append(
            {
                "title": title,
                "source": (item.get("source") or "Market Feed").strip(),
                "published_utc": format_utc_iso(pub_dt),
            }
        )
        if len(result) >= max_items:
            break

    return result, dropped_count


def fetch_market_headlines(
    *,
    cutoff_utc: datetime,
    feeds: Sequence[tuple[str, str]] = DEFAULT_RSS_FEEDS,
    max_items: int = DEFAULT_MAX_HEADLINES,
    timeout_seconds: float = 10.0,
    session: requests.Session | None = None,
) -> tuple[list[dict[str, str]], str, int]:
    """Fetch, strictly filter (published_utc <= cutoff_utc), and deduplicate RSS headlines."""
    http = session or requests.Session()
    collected: list[dict[str, str]] = []
    used_sources: list[str] = []

    for source_name, url in feeds:
        try:
            resp = http.get(
                url,
                timeout=timeout_seconds,
                headers={"User-Agent": "NextClose/1.0 (+https://nextclose.ljding.com)"},
            )
            if resp.status_code != 200:
                continue
            parsed = parse_rss_headlines(resp.text, source_name)
            if parsed:
                collected.extend(parsed)
                used_sources.append(source_name)
        except Exception:
            continue

    deduped, dropped = filter_and_deduplicate_headlines(
        collected, cutoff_utc=cutoff_utc, max_items=max_items
    )
    source_label = "rss:" + ",".join(used_sources) if used_sources else "rss:unavailable"
    return deduped, source_label, dropped


def load_today_calendar(
    trade_date: date,
    *,
    base_dir: Path | None = None,
) -> list[dict[str, str]]:
    """Load scheduled macro/earnings events for `trade_date` from local calendar files."""
    root = base_dir or Path.cwd()
    per_day_file = root / "data" / "calendar" / f"{trade_date.isoformat()}.json"
    if per_day_file.is_file():
        data = json.loads(per_day_file.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return _normalize_calendar_events(data)

    shared_file = root / "config" / "calendar.json"
    if shared_file.is_file():
        data = json.loads(shared_file.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get(trade_date.isoformat()), list):
            return _normalize_calendar_events(data[trade_date.isoformat()])

    return []


def _normalize_calendar_events(events: Sequence[dict[str, Any]]) -> list[dict[str, str]]:
    normalized: list[dict[str, str]] = []
    for ev in events:
        if not isinstance(ev, dict) or not ev.get("event"):
            continue
        normalized.append(
            {
                "time_et": str(ev.get("time_et") or "TBD"),
                "category": str(ev.get("category") or "macro"),
                "event": str(ev["event"]).strip(),
                "importance": str(ev.get("importance") or "medium"),
            }
        )
    return normalized


# ---------------------------------------------------------------------------
# Deterministic offline mock market data (globally date-consistent)
# ---------------------------------------------------------------------------


def _deterministic_unit_float(seed_str: str) -> float:
    """Return a deterministic float in [0.0, 1.0) from `seed_str`."""
    digest = hashlib.sha256(seed_str.encode("utf-8")).digest()
    integer = int.from_bytes(digest[:8], "big")
    return integer / float(1 << 64)


def mock_spy_close_map(start_date: date, end_date: date) -> dict[str, float]:
    """Generate a deterministic, globally consistent SPY adjusted-close series."""
    anchor = min(_MOCK_ANCHOR_DATE, start_date - timedelta(days=45))
    cur = anchor
    price = _MOCK_ANCHOR_SPY
    series: dict[str, float] = {}

    while cur <= end_date:
        if cur.weekday() < 5:
            u = _deterministic_unit_float(f"nextclose-spy-ret:{cur.isoformat()}")
            # Realistic daily return roughly in [-1.55%, +1.65%] with subtle equity drift
            daily_ret = (u - 0.485) * 0.032
            price = round(price * (1.0 + daily_ret), 4)
            series[cur.isoformat()] = price
        cur += timedelta(days=1)

    return series


def generate_mock_spy_history(
    prior_close_date: date,
    *,
    lookback_days: int = DEFAULT_SPY_LOOKBACK_DAYS,
) -> list[dict[str, Any]]:
    """Return `lookback_days` deterministic mock SPY daily bars ending on `prior_close_date`."""
    days = recent_trading_days(prior_close_date, lookback_days + 1)
    close_map = mock_spy_close_map(days[0], days[-1])
    raw = [{"date": d.isoformat(), "close": close_map[d.isoformat()]} for d in days]
    return _compute_daily_pct_changes(raw, lookback_days=lookback_days)


def generate_mock_spy_premarket(
    trade_date: date,
    prior_close: float,
    cutoff_utc: datetime,
) -> dict[str, Any]:
    """Return deterministic mock pre-market SPY snapshot (partially correlated with day move)."""
    close_map = mock_spy_close_map(previous_trading_day(trade_date), trade_date)
    actual_close = close_map.get(trade_date.isoformat(), prior_close)
    actual_pct = ((actual_close / prior_close) - 1.0) * 100.0 if prior_close > 0 else 0.0
    noise = (_deterministic_unit_float(f"nextclose-pm-noise:{trade_date.isoformat()}") - 0.5) * 0.85
    premarket_pct = round(max(-2.5, min(2.5, 0.35 * actual_pct + noise)), 4)
    pm_price = round(prior_close * (1.0 + premarket_pct / 100.0), 4)
    return {
        "prior_close": round(float(prior_close), 4),
        "premarket_price": pm_price,
        "premarket_pct": premarket_pct,
        "premarket_source": "mock:SPY_prepost",
        "snapshot_utc": format_utc_iso(cutoff_utc - timedelta(minutes=1)),
    }


def generate_mock_international(trade_date: date) -> dict[str, dict[str, Any]]:
    """Return deterministic mock Nikkei & DAX overnight snapshots."""
    d_str = trade_date.isoformat()
    bases = {"N225": (39200.0, 850.0), "GDAXI": (20450.0, 420.0)}
    out: dict[str, dict[str, Any]] = {}
    for code, symbol, name in INTERNATIONAL_SPECS:
        base, spread = bases[code]
        u = _deterministic_unit_float(f"mock-intl:{code}:{d_str}")
        u_chg = _deterministic_unit_float(f"mock-intl-chg:{code}:{d_str}")
        out[code] = {
            "symbol": symbol,
            "name": name,
            "as_of": d_str,
            "close": round(base + (u - 0.5) * 2.0 * spread, 2),
            "pct_change": round((u_chg - 0.49) * 2.6, 4),
        }
    return out


def generate_mock_premarket_etfs(
    prior_close_date: date,
    trade_date: date,
    cutoff_utc: datetime,
    spy_premarket_pct: float,
) -> dict[str, dict[str, Any]]:
    """Return deterministic mock QQQ, IWM, TLT pre-market snapshots."""
    d_str = trade_date.isoformat()
    bases = {"QQQ": (515.0, 14.0, 1.2), "IWM": (224.0, 7.0, 1.1), "TLT": (91.5, 2.8, -0.35)}
    out: dict[str, dict[str, Any]] = {}
    snap_utc = format_utc_iso(cutoff_utc - timedelta(minutes=1))
    for code, symbol, name in PREMARKET_ETF_SPECS:
        base, spread, beta = bases[code]
        u = _deterministic_unit_float(f"mock-etf:{code}:{d_str}")
        u_chg = _deterministic_unit_float(f"mock-etf-chg:{code}:{d_str}")
        u_pm = _deterministic_unit_float(f"mock-etf-pm:{code}:{d_str}")
        pm_pct = round(beta * spy_premarket_pct + (u_pm - 0.5) * 0.45, 4)
        out[code] = {
            "symbol": symbol,
            "name": name,
            "as_of": prior_close_date.isoformat(),
            "close": round(base + (u - 0.5) * 2.0 * spread, 4),
            "pct_change": round((u_chg - 0.49) * 2.4, 4),
            "premarket_pct": pm_pct,
            "snapshot_utc": snap_utc,
        }
    return out


def generate_mock_macro_snapshot(prior_close_date: date) -> dict[str, dict[str, Any]]:
    """Return deterministic offline macro indicators."""
    d_str = prior_close_date.isoformat()
    bases = {
        "VIX": (16.4, 2.8),
        "TNX": (4.22, 0.14),
        "DXY": (104.2, 0.9),
        "WTI": (71.5, 2.1),
        "BTC": (94500.0, 2600.0),
    }
    snapshot: dict[str, dict[str, Any]] = {}
    for code, symbol, name in MACRO_SPECS:
        base, spread = bases[code]
        u = _deterministic_unit_float(f"mock-macro:{code}:{d_str}")
        u_prev = _deterministic_unit_float(f"mock-macro-chg:{code}:{d_str}")
        snapshot[code] = {
            "symbol": symbol,
            "name": name,
            "as_of": d_str,
            "close": round(base + (u - 0.5) * 2.0 * spread, 4),
            "pct_change": round((u_prev - 0.49) * 4.2, 4),
        }
    return snapshot


def generate_mock_calendar(trade_date: date) -> list[dict[str, str]]:
    """Return deterministic mock macro/earnings calendar items for `trade_date`."""
    templates = {
        0: [
            {"time_et": "10:00", "category": "macro", "event": "ISM Manufacturing PMI", "importance": "high"},
        ],
        1: [
            {"time_et": "08:30", "category": "macro", "event": "US Retail Sales (MoM)", "importance": "high"},
            {"time_et": "10:00", "category": "macro", "event": "JOLTS Job Openings", "importance": "medium"},
        ],
        2: [
            {"time_et": "08:30", "category": "macro", "event": "US CPI Inflation Report", "importance": "high"},
            {"time_et": "14:00", "category": "macro", "event": "FOMC Minutes Release", "importance": "high"},
        ],
        3: [
            {"time_et": "08:30", "category": "macro", "event": "Initial Jobless Claims", "importance": "high"},
            {"time_et": "08:30", "category": "macro", "event": "US Producer Price Index (PPI)", "importance": "medium"},
        ],
        4: [
            {"time_et": "08:30", "category": "macro", "event": "Nonfarm Payrolls & Unemployment Rate", "importance": "high"},
            {"time_et": "10:00", "category": "macro", "event": "University of Michigan Consumer Sentiment", "importance": "medium"},
        ],
    }
    return templates.get(trade_date.weekday(), [])


def generate_mock_headlines(
    trade_date: date,
    cutoff_utc: datetime,
    max_items: int = DEFAULT_MAX_HEADLINES,
) -> list[dict[str, str]]:
    """Return 5-10 deterministic mock headlines strictly timestamped <= cutoff_utc."""
    d_str = trade_date.isoformat()
    pool = [
        ("US equity futures digest 8:30 AM ET macro release ahead of cash open", "Mock MarketWire"),
        ("Treasury yields stabilize in pre-market trading following overnight bond flows", "Mock Rates Desk"),
        ("Asian and European indices set mixed tone into the New York opening bell", "Mock Global Brief"),
        ("Semiconductor and cloud leaders active in early pre-market volume", "Mock Equity Watch"),
        ("Crude oil trades near weekly pivot as inventory expectations tighten", "Mock Commodities"),
        ("Volatility gauge hovers near monthly median ahead of cash open", "Mock Derivatives"),
        ("US dollar index consolidates against major peers after overnight FX session", "Mock FX Brief"),
        ("Bitcoin tracks broader risk tone into early US equity trading", "Mock Digital Assets"),
        ("Large-cap earnings guidance keeps sector dispersion elevated", "Mock Earnings Desk"),
    ]
    offset = int(_deterministic_unit_float(f"mock-headlines:{d_str}") * len(pool))
    rotated = pool[offset:] + pool[:offset]
    count = max(5, min(max_items, len(rotated)))
    raw = [
        {
            "title": title,
            "source": source,
            "published_utc": format_utc_iso(cutoff_utc - timedelta(minutes=15 * (idx + 1))),
        }
        for idx, (title, source) in enumerate(rotated[:count])
    ]
    filtered, _ = filter_and_deduplicate_headlines(raw, cutoff_utc=cutoff_utc, max_items=max_items)
    return filtered


# ---------------------------------------------------------------------------
# Packet Assembly & Persistence
# ---------------------------------------------------------------------------


def assemble_packet(
    *,
    trade_date: date,
    cutoff_et_label: str,
    cutoff_utc: datetime,
    spy_history: list[dict[str, Any]],
    spy_premarket: dict[str, Any],
    international: dict[str, dict[str, Any]],
    premarket_etfs: dict[str, dict[str, Any]],
    macro: dict[str, dict[str, Any]],
    today_calendar: list[dict[str, str]],
    headlines: list[dict[str, str]],
    sources: dict[str, Any],
) -> dict[str, Any]:
    """Assemble a canonical frozen NextClose pre-market data packet with SHA-256."""
    if not spy_history:
        raise ValueError("spy_history must contain at least one trading bar")

    prior_bar = spy_history[-1]
    realized_vol = compute_realized_vol_20d(spy_history)
    session_flag = market_session_type(trade_date)

    # Compute VIX 1-day implied +/-1-sigma % move (VIX / sqrt(252)) and attach to macro & top level
    macro_copy: dict[str, dict[str, Any]] = {k: dict(v) for k, v in macro.items()}
    vix_close = (macro_copy.get("VIX") or {}).get("close")
    vix_1d_implied = compute_vix_1d_implied(vix_close)
    if "VIX" in macro_copy:
        macro_copy["VIX"]["vix_1d_implied_pct"] = vix_1d_implied

    payload: dict[str, Any] = {
        "brand": "NextClose",
        "trade_date": trade_date.isoformat(),
        "market_session": session_flag,
        "prior_close_date": prior_bar["date"],
        "cutoff_et": cutoff_et_label,
        "cutoff_utc": format_utc_iso(cutoff_utc),
        "ticker": "SPY",
        "target_metric": "close_to_close_pct",
        "settlement_basis": "adjusted_close",
        "spy_prior_close": prior_bar,
        "vix_1d_implied_pct": vix_1d_implied,
        "trailing_20d_vol_pct": realized_vol,
        "realized_vol_20d_pct": realized_vol,
        "spy_premarket": spy_premarket,
        "spy_history": spy_history,
        "international": international,
        "premarket_etfs": premarket_etfs,
        "macro": macro_copy,
        "today_calendar": today_calendar,
        "headlines": headlines,
    }
    packet_sha256 = compute_packet_sha256(payload)
    return {
        "schema_version": SCHEMA_VERSION,
        "packet_sha256": packet_sha256,
        "payload": payload,
        "sources": sources,
    }


def build_daily_packet(
    trade_date: date,
    *,
    mock: bool = False,
    cutoff_et: str = DEFAULT_CUTOFF_ET,
    lookback_days: int = DEFAULT_SPY_LOOKBACK_DAYS,
    max_headlines: int = DEFAULT_MAX_HEADLINES,
    base_dir: Path | None = None,
    massive_client: MassiveClient | None = None,
) -> dict[str, Any]:
    """Build a frozen pre-market NextClose daily data packet (live or offline mock)."""
    session_date = latest_trading_day_on_or_before(trade_date)
    prior_day = previous_trading_day(session_date)
    cutoff_et_label, cutoff_utc = compute_cutoff_utc(session_date, cutoff_et=cutoff_et)

    if mock:
        spy_history = generate_mock_spy_history(prior_day, lookback_days=lookback_days)
        prior_close = float(spy_history[-1]["close"])
        spy_premarket = generate_mock_spy_premarket(session_date, prior_close, cutoff_utc)
        international = generate_mock_international(session_date)
        premarket_etfs = generate_mock_premarket_etfs(
            prior_day, session_date, cutoff_utc, spy_premarket["premarket_pct"]
        )
        macro = generate_mock_macro_snapshot(prior_day)
        calendar = load_today_calendar(session_date, base_dir=base_dir) or generate_mock_calendar(session_date)
        headlines = generate_mock_headlines(session_date, cutoff_utc, max_items=max_headlines)
        sources: dict[str, Any] = {
            "spy": "mock",
            "premarket": spy_premarket["premarket_source"],
            "international": "mock",
            "premarket_etfs": "mock",
            "macro": "mock",
            "calendar": "mock",
            "headlines": "mock",
            "headlines_filtered_out": 0,
        }
    else:
        # Clamp live cutoff_utc to <= now_utc so early/evening runs never record a future freeze time.
        now_utc = datetime.now(timezone.utc).replace(microsecond=0)
        if now_utc < cutoff_utc:
            cutoff_utc = now_utc
            cutoff_et_label = cutoff_utc.astimezone(ET_TZ).strftime("%Y-%m-%d %H:%M ET")

        spy_history, spy_src = fetch_spy_history(
            prior_day,
            lookback_days=lookback_days,
            massive_client=massive_client,
        )
        effective_prior = date.fromisoformat(spy_history[-1]["date"])
        prior_close = float(spy_history[-1]["close"])
        spy_premarket = fetch_spy_premarket_snapshot(
            prior_close, cutoff_utc, prior_close_date=effective_prior
        )
        # Use completed prior-day closes. A partial European daily bar
        # downloaded after 09:10 could contain post-cutoff prices.
        international, intl_src = fetch_international_snapshot(effective_prior)
        premarket_etfs, etf_src = fetch_premarket_etfs_snapshot(effective_prior, cutoff_utc)
        macro, macro_src = fetch_macro_snapshot(effective_prior)
        calendar = load_today_calendar(session_date, base_dir=base_dir)
        headlines, hl_src, dropped = fetch_market_headlines(
            cutoff_utc=cutoff_utc, max_items=max_headlines
        )
        sources = {
            "spy": spy_src,
            "premarket": spy_premarket["premarket_source"],
            "international": intl_src,
            "premarket_etfs": etf_src,
            "macro": macro_src,
            "calendar": "local_file" if calendar else "empty",
            "headlines": hl_src,
            "headlines_filtered_out": dropped,
        }

    return assemble_packet(
        trade_date=session_date,
        cutoff_et_label=cutoff_et_label,
        cutoff_utc=cutoff_utc,
        spy_history=spy_history,
        spy_premarket=spy_premarket,
        international=international,
        premarket_etfs=premarket_etfs,
        macro=macro,
        today_calendar=calendar,
        headlines=headlines,
        sources=sources,
    )


def save_packet(packet: dict[str, Any], packets_dir: Path) -> Path:
    """Persist a frozen data packet to `data/packets/YYYY-MM-DD.json`."""
    if not verify_packet_sha256(packet):
        raise ValueError("Packet SHA-256 verification failed prior to save")
    trade_date = packet["payload"]["trade_date"]
    packets_dir.mkdir(parents=True, exist_ok=True)
    out_path = packets_dir / f"{trade_date}.json"
    out_path.write_text(
        json.dumps(packet, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return out_path


def load_packet(path: Path) -> dict[str, Any]:
    """Load and verify a frozen data packet JSON file."""
    packet = json.loads(path.read_text(encoding="utf-8"))
    if not verify_packet_sha256(packet):
        raise ValueError(f"Packet integrity check failed for {path}")
    return packet
