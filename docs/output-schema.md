# NextClose — Output Schema Reference (Season 1)

This document defines the JSON, PNG, and plain-word X draft artifacts produced by `arena.pipeline` for **NextClose** (`nextclose.ljding.com`, Season 1 pre-market `μ ± 1σ` continuous benchmark).

---

## 1. Frozen Pre-Market Packet: `data/packets/YYYY-MM-DD.json`

Frozen at `09:10 ET` (`cutoff_utc`) on `trade_date` after 8:30 AM ET macro releases and before the 9:30 AM ET cash open.

- **`packet_sha256`**: SHA-256 hex digest of `canonical_json(payload)`.
- **`payload.market_session`**: `"regular_1600_et"` or `"half_day_1300_et"` (e.g., Dec 24, Black Friday, July 3).
- **`payload.vix_1d_implied_pct`**: `round(vix_close / sqrt(252), 4)` (1-day implied ±1σ % move; `null` if VIX unavailable).
- **`payload.trailing_20d_vol_pct`** (also `realized_vol_20d_pct`): Trailing 20-day sample std dev of `SPY` Close-to-Close % returns (floored at `0.20%`).
- **`payload.spy_history`**: Last 20 completed NYSE trading days (ending on `prior_close_date`) of split-adjusted `SPY` closes & daily % changes.
- **`payload.spy_premarket`**: `{"prior_close", "premarket_price", "premarket_pct", "premarket_source", "snapshot_utc"}`.
- **`payload.international`**: Overnight indices (`^N225` Nikkei, `^GDAXI` DAX).
- **`payload.premarket_etfs`**: `QQQ`, `IWM`, `TLT` prior close + pre-market % moves (`<= cutoff_utc`).
- **`payload.macro`**: `^VIX`, `^TNX`, `DX-Y.NYB`, `CL=F`, `BTC-USD`.
- **`payload.today_calendar`**: Scheduled macro/earnings releases for `trade_date` from `config/calendar.json` or `data/calendar/YYYY-MM-DD.json`.
- **`payload.headlines`**: Top 5–10 deduplicated RSS headlines **strictly filtered by `published_utc <= cutoff_utc`** (missing, naive, or post-cutoff timestamps are dropped).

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
  "trade_date": "2026-01-16",
  "prior_close_date": "2026-01-15",
  "cutoff_et": "2026-01-16 09:10 ET",
  "cutoff_utc": "2026-01-16T14:10:00Z",
  "created_at_utc": "2026-01-16T14:10:12Z",
  "mode": "mock",
  "prompt_version": "s1-v2.2-nextclose",
  "packet_path": "data/packets/2026-01-16.json",
  "packet_sha256": "<64-char sha256 hex>",
  "prior_spy_close": 592.41,
  "prior_spy_pct_change": 0.42,
  "premarket_pct": 0.24,
  "premarket_source": "yfinance:SPY_prepost",
  "premarket_snapshot_utc": "2026-01-16T14:09:00Z",
  "realized_vol_20d_pct": 0.89,
  "predictions": {
    "gemini": {
      "model_id": "google/gemini-4-carbon",
      "display_name": "Gemini",
      "raw_model": "google/gemini-4-carbon",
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
    "settled_at_utc": "2026-01-16T21:15:00Z",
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
- `latest`: Latest session metadata + all configured models' `mu_pct`, `sigma_pct`, `implied_p_up`, `implied_direction`, `reason`, and settlement metrics.
- `models`: Ranked ascending by `mean_crps` (with `crpss`, `mae_pct`, `coverage_1sigma`, `mean_sigma_pct`, `directional_hit_rate`, `dir_wins`, `dir_losses`, `dir_excluded`, `streak_label`).
- `baselines`:
  1. `premarket_flat` ("Pre-market holds flat", primary baseline): `mu = premarket_pct`, `sigma = VIX / sqrt(252)` (fallback: `trailing_20d_vol_pct`, floor `0.20%`; records `sigma_source`).
  2. `always_up` ("Always Up (+0.04%)"): `mu = +0.04`, same volatility anchor (`sigma_source`).
  3. `same_as_yesterday` ("Same as Yesterday"): `mu = prior_spy_pct_change`, same volatility anchor (`sigma_source`).
- `cumulative_crps_series`: Day-by-day running mean CRPS for all configured models + `premarket_flat`.
- `history`: Newest-first session rows powering both the history table and the interactive daily error-bar chart selector.

---

## 4. Plain-Word X Drafts & Mobile-Readable PNG Charts (`drafts/`, git-ignored)

All main X posts use plain words only (**no `CRPS`, `σ`, `sigma`, `p↑`, `20d vol`, or external links**). External URL (`nextclose.ljding.com`) appears only in the morning self-reply and bio.

### Morning Pre-Market Draft (`drafts/YYYY-MM-DD-morning.txt`, <= 280 chars)
```text
NextClose · Day 10 ☀️
Where will the S&P 500 close today? 8 AIs called it before the bell:

Gemini: -0.5%
GPT: -0.4%
Grok: -0.4%
Claude: +0.1%
DeepSeek: +0.2%
Kimi: -0.1%
GLM: +0.3%
Meta: +0.1%
Pre-market: -0.2%

Not financial advice
```
Attach **`drafts/YYYY-MM-DD-morning-chart.png`** (1200×675 px, 150 DPI): 8 colored `[mu - sigma, mu + sigma]` range bars with point-estimate dots + vertical dashed `Pre-market` marker.

### Morning Self-Reply (`drafts/YYYY-MM-DD-morning-reply.txt`)
```text
Why they called it:
Gemini: "[reason]"
GPT: "[reason]"
Grok: "[reason]"
Claude: "[reason]"
Live scoreboard: nextclose.ljding.com
```

### Evening Post-Close Quote-Post (`drafts/YYYY-MM-DD-evening.txt`)
Ranked strictly by **today's single-day CRPS**. Uses `🎯 Closest:` when the lowest single-day CRPS model also has the smallest point-estimate miss (`|y - mu|`), or automatically switches to `🎯 Best overall:` when they differ.
```text
NextClose · Day 9 result 🔔
SPY closed +1.2% (pre-market was +0.7%)

🎯 Closest: Claude (called +0.9%, inside its range)
😬 Furthest: Grok (called -0.4%)
Beat "pre-market holds flat": 2 of 4 AIs
```
Attach **`drafts/YYYY-MM-DD-evening-chart.png`** (1200×675 px, 150 DPI): same 4 range bars + `Pre-market` marker + prominent gold vertical `SPY CLOSED` line highlighting which models landed inside their range.

### Weekly Recap (`drafts/week-NN-recap.txt` + `drafts/week-NN-cumulative.png`)
Generated automatically on Friday close or via `python3 -m arena.pipeline weekly --week N`:
```text
NextClose · Week 1 📊
SPY this week: +1.4%

Overall (accuracy + honest ranges):
🥇 GPT
🥈 Gemini
🥉 Claude
4️⃣ Grok
"Pre-market holds flat": #3 of 5

🎯 Smallest average miss: GPT (0.4 pts)
📏 Landed inside its range: GPT 4/5 days
😮 Call of the week: Claude, "[reason]"
```
Attach **`drafts/week-NN-cumulative.png`** (1200×675 px, 150 DPI): ranked horizontal bar comparison of all configured models vs. `"Pre-market holds flat"` baseline with plain-English average miss & in-range callouts.
