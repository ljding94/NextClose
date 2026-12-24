# NextClose — Output Schema Reference (Season 1)

This document defines the JSON, SVG, and text artifacts produced by `arena.pipeline` for **NextClose** (`nextclose.ljding.com`, Season 1 pre-market `μ ± 1σ` continuous benchmark).

---

## 1. Frozen Pre-Market Packet: `data/packets/YYYY-MM-DD.json`

Frozen at `09:10 ET` (`cutoff_utc`) on `trade_date` after 8:30 AM ET macro releases and before the 9:30 AM ET cash open.

- **`packet_sha256`**: SHA-256 hex digest of `canonical_json(payload)`.
- **`payload.spy_history`**: Last 20 completed NYSE trading days (ending on `prior_close_date`) of split-adjusted `SPY` closes & daily % changes.
- **`payload.realized_vol_20d_pct`**: Trailing 20-day sample std dev of `SPY` Close-to-Close % returns (floored at `0.20%`).
- **`payload.spy_premarket`**: `{"prior_close", "premarket_price", "premarket_pct", "premarket_source", "snapshot_utc"}`.
- **`payload.international`**: Overnight indices (`^N225` Nikkei, `^GDAXI` DAX).
- **`payload.premarket_etfs`**: `QQQ`, `IWM`, `TLT` prior close + pre-market % moves (`<= cutoff_utc`).
- **`payload.macro`**: `^VIX`, `^TNX`, `DX-Y.NYB`, `CL=F`, `BTC-USD`.
- **`payload.today_calendar`**: Scheduled macro/earnings releases for `trade_date` from `config/calendar.json` or `data/calendar/YYYY-MM-DD.json`.
- **`payload.headlines`**: Top 5–10 deduplicated RSS headlines **strictly filtered by `published_utc <= cutoff_utc`** (missing or post-cutoff timestamps are dropped).

---

## 2. Daily Prediction Record: `predictions/YYYY-MM-DD.json`

Written during the morning (~9:10 AM ET) `run` step and settled in place during the evening (~4:15 PM ET) `settle` step.

```json
{
  "schema_version": "2.0",
  "brand_name": "NextClose",
  "season": 1,
  "season_name": "Season 1",
  "day_number": 10,
  "trade_date": "2026-01-09",
  "prior_close_date": "2026-01-08",
  "cutoff_et": "2026-01-09 09:10 ET",
  "cutoff_utc": "2026-01-09T14:10:00Z",
  "created_at_utc": "2026-01-09T14:10:12Z",
  "mode": "mock",
  "prompt_version": "s1-v2-nextclose",
  "packet_path": "data/packets/2026-01-09.json",
  "packet_sha256": "<64-char sha256 hex>",
  "prior_spy_close": 592.41,
  "prior_spy_pct_change": 0.42,
  "premarket_pct": 0.24,
  "premarket_source": "yfinance:SPY_prepost",
  "premarket_snapshot_utc": "2026-01-09T14:09:00Z",
  "realized_vol_20d_pct": 0.89,
  "predictions": {
    "gemini": {
      "model_id": "google/gemini-helium",
      "display_name": "Gemini",
      "raw_model": "google/gemini-helium",
      "mu_pct": 0.48,
      "sigma_pct": 0.72,
      "implied_p_up": 0.747507,
      "implied_direction": "UP",
      "reason": "One concise sentence <= 200 chars referencing the frozen packet.",
      "latency_ms": 2410,
      "usage": {}
    }
  },
  "settlement": {
    "status": "SETTLED",
    "prev_close": 592.41,
    "actual_close": 595.25,
    "actual_pct_change": 0.4794,
    "actual_direction": "UP",
    "settled_at_utc": "2026-01-09T21:15:00Z",
    "results": {
      "gemini": {
        "crps": 0.16826,
        "abs_error_pct": 0.0006,
        "in_1sigma": true,
        "z_score": -0.0008,
        "directional_correct": true,
        "directional_outcome": "HIT"
      }
    },
    "baseline_results": {
      "premarket_flat": { "mu_pct": 0.24, "sigma_pct": 0.89, "crps": 0.2231, "in_1sigma": true }
    }
  }
}
```

### Derived Field Definitions
- **`implied_p_up`**: `Phi(mu_pct / sigma_pct)` (standard normal CDF).
- **`implied_direction`**: `"UP"` if `mu_pct > 0`, `"DOWN"` if `mu_pct < 0`, `"FLAT"` if `mu_pct == 0`.
- **`crps`**: Closed-form Gaussian CRPS in percentage points (lower is better).
- **`in_1sigma`**: `|actual_pct_change - mu_pct| <= sigma_pct` (Gaussian target ~68.3%).
- **`directional_outcome`**: `"HIT"` or `"MISS"` when `sign(mu_pct)` vs `sign(actual_pct_change)` is defined; `"EXCLUDED"` if `actual_pct_change == 0.0` or `mu_pct == 0.0`.

---

## 3. Static Scoreboard Data: `site/data/scoreboard.json`

Consumed directly by `site/app.js`. Top-level fields:
- `schema_version` (`"2.0"`), `brand_name` (`"NextClose"`), `site_url` (`"https://nextclose.ljding.com"`), `mode`, `season`, `prompt_version`, `disclaimer`.
- `summary`: `{total_days, settled_days, pending_days, flat_actual_days, mean_abs_spy_move_pct, premarket_flat_crps, avg_model_coverage_1sigma, target_coverage_1sigma}`.
- `latest`: Latest session's metadata + all 4 models' `mu_pct`, `sigma_pct`, `implied_p_up`, `implied_direction`, `reason`, and settlement metrics.
- `models`: Ranked ascending by `mean_crps` (with `crpss`, `mae_pct`, `coverage_1sigma`, `mean_sigma_pct`, `directional_hit_rate`, `dir_wins`, `dir_losses`, `dir_excluded`, `streak_label`).
- `baselines`:
  1. `premarket_flat` ("Pre-market holds flat", primary baseline): `mu = premarket_pct`, `sigma = max(realized_vol_20d_pct, 0.20)`.
  2. `always_up` ("Always Up (+0.04%)"): `mu = +0.04`, `sigma = max(realized_vol_20d_pct, 0.20)`.
  3. `same_as_yesterday` ("Same as Yesterday"): `mu = prior_spy_pct_change`, `sigma = max(realized_vol_20d_pct, 0.20)`.
- `cumulative_crps_series`: Day-by-day running mean CRPS for all 4 models + `premarket_flat`.
- `history`: Newest-first session rows powering both the history table and the interactive daily error-bar chart selector.

---

## 4. Shareable X Drafts & Error-Bar Chart (`drafts/`, git-ignored)

### Morning Pre-Market Draft (`drafts/YYYY-MM-DD-morning.txt`)
```text
NextClose · Day 10 (2026-01-09, 9:10 ET)
Pre-mkt SPY: +0.24% (20d vol 0.92%)
Gemini: +0.48% ± 0.72% (p↑ 75%)
GPT: +0.30% ± 0.68% (p↑ 67%)
Grok: -0.10% ± 0.95% (p↑ 46%)
Claude: +0.22% ± 0.80% (p↑ 61%)
nextclose.ljding.com · experiment, not financial advice
```

### Evening Post-Close Draft (`drafts/YYYY-MM-DD-evening.txt`)
```text
NextClose · Day 10 Close (2026-01-09)
SPY Close-to-Close: +0.48% (Pre-mkt +0.24%)
Best today: Gemini (CRPS 0.168, in 1σ)
CRPS: GPT 0.341 · Gemini 0.368 · Claude 0.389 · Grok 0.412 · Flat 0.395
nextclose.ljding.com · experiment, not financial advice
```

### Daily Error-Bar Chart (`drafts/YYYY-MM-DD-chart.svg`)
Zero-dependency dark-mode SVG comparing all 4 models' `μ ± 1σ` horizontal bands and `Pre-market holds flat` against the dashed 9:10 AM ET pre-market marker (morning) and the gold realized 4:00 PM ET SPY close line + `IN 1σ` / `CRPS` badges (evening).
