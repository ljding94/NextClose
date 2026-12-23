"""Frozen daily market data packet builder for AI Market Arena (Season 1)."""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

import requests

from arena.calendar_utils import (
    latest_trading_day_on_or_before,
    next_trading_day,
    recent_trading_days,
)

SCHEMA_VERSION = "1.0"
MASSIVE_BASE_URL = "https://api.massive.com"
MASSIVE_MIN_SPACING_SECONDS = 12.6
DEFAULT_SPY_LOOKBACK_DAYS = 20
DEFAULT_MAX_HEADLINES = 8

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
            pct = round(((close_val - prev_close) / prev_close) * 100.0, 4)
        else:
            pct = None
        enriched.append({"date": d_str, "close": close_val, "pct_change": pct})
        prev_close = close_val

    if lookback_days > 0 and len(enriched) > lookback_days:
        return enriched[-lookback_days:]
    return enriched


def _fetch_spy_via_yfinance(
    as_of: date,
    lookback_days: int = DEFAULT_SPY_LOOKBACK_DAYS,
) -> list[dict[str, Any]]:
    """Fetch split/dividend-adjusted SPY daily closes via yfinance with UTC date labels."""
    import yfinance as yf  # Imported lazily so mock/unit runs remain lightweight.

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
        if val is None or val != val:  # NaN check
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
    """Fetch SPY adjusted daily history: Massive primary (if key set), Yahoo fallback."""
    start = as_of - timedelta(days=max(lookback_days * 3, 55))

    client = massive_client
    if client is None:
        api_key = load_secret_key("MASSIVE_API_KEY", fallback_env_paths=fallback_env_paths)
        if api_key:
            client = MassiveClient(api_key=api_key)

    if client is not None:
        try:
            raw_bars = client.fetch_daily_adjusted_bars("SPY", start, as_of)
            filtered = [b for b in raw_bars if b["date"] <= as_of.isoformat()]
            if filtered:
                return _compute_daily_pct_changes(filtered, lookback_days=lookback_days), "massive"
        except Exception:
            # Graceful fallback to Yahoo Finance if Massive fails or rate-limits.
            pass

    bars = _fetch_spy_via_yfinance(as_of, lookback_days=lookback_days)
    return bars, "yfinance"


def fetch_macro_snapshot(as_of: date) -> tuple[dict[str, dict[str, Any]], str]:
    """Fetch macro indicators (VIX, TNX, DXY, WTI, BTC) as of `as_of` via yfinance."""
    import yfinance as yf

    start = as_of - timedelta(days=14)
    end = as_of + timedelta(days=2)
    snapshot: dict[str, dict[str, Any]] = {}

    for code, symbol, name in MACRO_SPECS:
        entry: dict[str, Any] = {
            "symbol": symbol,
            "name": name,
            "as_of": None,
            "close": None,
            "pct_change": None,
        }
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
                        entry["pct_change"] = round(((last_close - prev_close) / prev_close) * 100.0, 4)
        except Exception:
            # Keep null values so a single macro ticker outage never aborts the packet.
            pass
        snapshot[code] = entry

    return snapshot, "yfinance"


def _strip_html(text: str) -> str:
    cleaned = re.sub(r"<[^>]+>", " ", text or "")
    return re.sub(r"\s+", " ", cleaned).strip()


def _headline_dedupe_key(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()


def parse_rss_headlines(xml_text: str, source_name: str) -> list[dict[str, str]]:
    """Parse RSS 2.0 or Atom feed XML into normalized headline records."""
    items: list[dict[str, str]] = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return items

    # RSS 2.0 <item>
    for item in root.findall(".//item"):
        title = _strip_html(item.findtext("title") or "")
        link = (item.findtext("link") or "").strip()
        pub = (item.findtext("pubDate") or "").strip()
        if title:
            items.append({"title": title, "source": source_name, "published": pub, "url": link})

    # Atom <entry>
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


def deduplicate_headlines(
    raw_items: Iterable[dict[str, str]],
    *,
    max_items: int = DEFAULT_MAX_HEADLINES,
) -> list[dict[str, str]]:
    """Deduplicate headlines by normalized title and URL, preserving feed order."""
    seen_titles: set[str] = set()
    seen_urls: set[str] = set()
    result: list[dict[str, str]] = []

    for item in raw_items:
        title = _strip_html(item.get("title", ""))
        if not title:
            continue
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
                "published": (item.get("published") or "").strip(),
            }
        )
        if len(result) >= max_items:
            break
    return result


def fetch_market_headlines(
    *,
    feeds: Sequence[tuple[str, str]] = DEFAULT_RSS_FEEDS,
    max_items: int = DEFAULT_MAX_HEADLINES,
    timeout_seconds: float = 10.0,
    session: requests.Session | None = None,
) -> tuple[list[dict[str, str]], str]:
    """Fetch and deduplicate top 5-10 market headlines from free public RSS feeds."""
    http = session or requests.Session()
    collected: list[dict[str, str]] = []
    used_sources: list[str] = []

    for source_name, url in feeds:
        try:
            resp = http.get(
                url,
                timeout=timeout_seconds,
                headers={"User-Agent": "AI-Market-Arena/1.0 (+public-rss-reader)"},
            )
            if resp.status_code != 200:
                continue
            parsed = parse_rss_headlines(resp.text, source_name)
            if parsed:
                collected.extend(parsed)
                used_sources.append(source_name)
        except Exception:
            continue

    deduped = deduplicate_headlines(collected, max_items=max_items)
    source_label = "rss:" + ",".join(used_sources) if used_sources else "rss:unavailable"
    return deduped, source_label


def load_tomorrow_calendar(
    target_day: date,
    *,
    base_dir: Path | None = None,
) -> list[dict[str, str]]:
    """Load scheduled macro/earnings events for `target_day` from local calendar files if present."""
    root = base_dir or Path.cwd()
    per_day_file = root / "data" / "calendar" / f"{target_day.isoformat()}.json"
    if per_day_file.is_file():
        data = json.loads(per_day_file.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return _normalize_calendar_events(data)

    shared_file = root / "config" / "calendar.json"
    if shared_file.is_file():
        data = json.loads(shared_file.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get(target_day.isoformat()), list):
            return _normalize_calendar_events(data[target_day.isoformat()])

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

    # Walk trading days forward from anchor so each calendar date always maps to the same price.
    while cur <= end_date:
        if cur.weekday() < 5:
            u = _deterministic_unit_float(f"mock-spy-ret:{cur.isoformat()}")
            # Daily return roughly in [-1.45%, +1.65%] with slight positive equity drift.
            daily_ret = (u - 0.47) * 0.031
            price = round(price * (1.0 + daily_ret), 4)
            series[cur.isoformat()] = price
        cur += timedelta(days=1)

    return series


def generate_mock_spy_history(
    as_of: date,
    *,
    lookback_days: int = DEFAULT_SPY_LOOKBACK_DAYS,
) -> list[dict[str, Any]]:
    """Return `lookback_days` deterministic mock SPY daily bars ending on/before `as_of`."""
    days = recent_trading_days(as_of, lookback_days + 1)
    close_map = mock_spy_close_map(days[0], days[-1])
    raw = [{"date": d.isoformat(), "close": close_map[d.isoformat()]} for d in days]
    return _compute_daily_pct_changes(raw, lookback_days=lookback_days)


def generate_mock_macro_snapshot(as_of: date) -> dict[str, dict[str, Any]]:
    """Return deterministic offline macro indicators for `as_of`."""
    d_str = latest_trading_day_on_or_before(as_of).isoformat()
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
        close_val = round(base + (u - 0.5) * 2.0 * spread, 4)
        pct_chg = round((u_prev - 0.49) * 4.2, 4)
        snapshot[code] = {
            "symbol": symbol,
            "name": name,
            "as_of": d_str,
            "close": close_val,
            "pct_change": pct_chg,
        }
    return snapshot


def generate_mock_calendar(target_day: date) -> list[dict[str, str]]:
    """Return deterministic mock macro/earnings calendar items for `target_day`."""
    weekday = target_day.weekday()
    templates = {
        0: [
            {"time_et": "10:00", "category": "macro", "event": "ISM Manufacturing PMI", "importance": "high"},
            {"time_et": "16:05", "category": "earnings", "event": "Large-cap Industrials Q4 preview", "importance": "medium"},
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
    return templates.get(weekday, [])


def generate_mock_headlines(as_of: date, max_items: int = DEFAULT_MAX_HEADLINES) -> list[dict[str, str]]:
    """Return 5-10 deterministic mock market headlines for offline testing."""
    d_str = latest_trading_day_on_or_before(as_of).isoformat()
    pool = [
        ("US equities finish mixed as Treasury yields steady ahead of macro releases", "Mock MarketWire"),
        ("Semiconductor and cloud leaders set the pace in afternoon S&P 500 volume", "Mock Finance Daily"),
        ("Federal Reserve officials emphasize data-dependent policy path in remarks", "Mock Macro Desk"),
        ("Crude oil trades near weekly pivot as inventory expectations tighten", "Mock Commodities"),
        ("Volatility index hovers near quarterly median amid balanced options flow", "Mock Derivatives"),
        ("US dollar index consolidates against major peers ahead of inflation print", "Mock FX Brief"),
        ("Corporate guidance revisions point to resilient margins across industrials", "Mock Equity Watch"),
        ("Bitcoin tracks broader risk appetite as institutional ETF flows normalize", "Mock Digital Assets"),
        ("Credit spreads stay contained despite heavier investment-grade issuance", "Mock Credit Desk"),
    ]
    # Rotate deterministically by date while keeping 5-10 clean items.
    offset = int(_deterministic_unit_float(f"mock-headlines:{d_str}") * len(pool))
    rotated = pool[offset:] + pool[:offset]
    count = max(5, min(max_items, len(rotated)))
    return [
        {
            "title": title,
            "source": source,
            "published": f"{d_str}T20:30:00Z",
        }
        for title, source in rotated[:count]
    ]


# ---------------------------------------------------------------------------
# Packet Assembly & Persistence
# ---------------------------------------------------------------------------


def assemble_packet(
    *,
    as_of: date,
    spy_history: list[dict[str, Any]],
    macro: dict[str, dict[str, Any]],
    tomorrow_calendar: list[dict[str, str]],
    headlines: list[dict[str, str]],
    sources: dict[str, str],
) -> dict[str, Any]:
    """Assemble a canonical frozen market data packet with SHA-256 checksum."""
    if not spy_history:
        raise ValueError("spy_history must contain at least one trading bar")

    trading_as_of = date.fromisoformat(spy_history[-1]["date"])
    target_day = next_trading_day(trading_as_of)

    payload: dict[str, Any] = {
        "as_of_date": trading_as_of.isoformat(),
        "next_trading_day": target_day.isoformat(),
        "market_close_et": "16:00",
        "ticker": "SPY",
        "settlement_basis": "adjusted_close",
        "spy_latest": spy_history[-1],
        "spy_history": spy_history,
        "macro": macro,
        "tomorrow_calendar": tomorrow_calendar,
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
    as_of: date,
    *,
    mock: bool = False,
    lookback_days: int = DEFAULT_SPY_LOOKBACK_DAYS,
    max_headlines: int = DEFAULT_MAX_HEADLINES,
    base_dir: Path | None = None,
    massive_client: MassiveClient | None = None,
) -> dict[str, Any]:
    """Build a frozen daily market data packet (live or deterministic offline mock)."""
    trading_day = latest_trading_day_on_or_before(as_of)
    target_day = next_trading_day(trading_day)

    if mock:
        spy_history = generate_mock_spy_history(trading_day, lookback_days=lookback_days)
        macro = generate_mock_macro_snapshot(trading_day)
        calendar = load_tomorrow_calendar(target_day, base_dir=base_dir) or generate_mock_calendar(target_day)
        headlines = generate_mock_headlines(trading_day, max_items=max_headlines)
        sources = {
            "spy": "mock",
            "macro": "mock",
            "calendar": "mock",
            "headlines": "mock",
        }
    else:
        spy_history, spy_src = fetch_spy_history(
            trading_day,
            lookback_days=lookback_days,
            massive_client=massive_client,
        )
        effective_as_of = date.fromisoformat(spy_history[-1]["date"])
        effective_target = next_trading_day(effective_as_of)
        macro, macro_src = fetch_macro_snapshot(effective_as_of)
        calendar = load_tomorrow_calendar(effective_target, base_dir=base_dir)
        headlines, hl_src = fetch_market_headlines(max_items=max_headlines)
        sources = {
            "spy": spy_src,
            "macro": macro_src,
            "calendar": "local_file" if calendar else "empty",
            "headlines": hl_src,
        }

    return assemble_packet(
        as_of=trading_day,
        spy_history=spy_history,
        macro=macro,
        tomorrow_calendar=calendar,
        headlines=headlines,
        sources=sources,
    )


def save_packet(packet: dict[str, Any], packets_dir: Path) -> Path:
    """Persist a frozen data packet to `data/packets/YYYY-MM-DD.json`."""
    if not verify_packet_sha256(packet):
        raise ValueError("Packet SHA-256 verification failed prior to save")
    as_of_date = packet["payload"]["as_of_date"]
    packets_dir.mkdir(parents=True, exist_ok=True)
    out_path = packets_dir / f"{as_of_date}.json"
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
