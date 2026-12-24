# NextClose (Season 1)

**NextClose** (`nextclose.ljding.com`) is a strictly fair, no-web-search blind pre-market daily prediction benchmark. Every trading morning at **9:10 AM ET** (after 8:30 AM ET macro releases and before the 9:30 AM ET open), four frontier AI models (**Gemini**, **GPT**, **Grok**, **Claude**) receive the **exact same frozen pre-market data packet** (verified by canonical JSON SHA-256 and strict RSS `published_utc <= cutoff_utc` filtering) and output a continuous Gaussian forecast **`μ ± 1σ`** for today's official `SPY` Close-to-Close % change. At **4:15 PM ET**, forecasts are settled against `SPY`'s adjusted close and scored with closed-form **Gaussian CRPS**.

> **Disclaimer:** NextClose is an independent experimental benchmark for research and evaluation only — **not financial advice**.

---

## Architecture

```text
config/models.json          # NextClose Season 1 config + 4 pinned OpenRouter model IDs (temperature=0)
arena/
  calendar_utils.py         # NYSE trading day & holiday calendar helpers
  data_packet.py            # Pre-market 09:10 ET frozen packet + SHA-256 + hard RSS look-ahead guard
  prompt.py                 # Single shared s1-v2-nextclose prompt (mu_pct, sigma_pct, reason) & validator
  adapters.py               # OpenRouterAdapter (live) & MockAdapter (offline deterministic)
  scoring.py                # Closed-form Gaussian CRPS, CRPSS, MAE, +/-1-sigma coverage, 3 baselines
  chart.py                  # Zero-dependency shareable daily error-bar SVG chart generator
  pipeline.py               # CLI (`run`, `settle`, `build-scoreboard`) + morning/evening X drafts
data/packets/               # Frozen pre-market canonical packets (`YYYY-MM-DD.json`)
predictions/                # Auditable daily forecasts & evening settlements (`YYYY-MM-DD.json`)
drafts/                     # Git-ignored morning/evening X drafts & daily error-bar SVGs
site/                       # Zero-dependency static NextClose website (GitHub / Cloudflare Pages ready)
docs/output-schema.md       # Complete JSON, SVG, and X draft schema reference
tests/                      # Unit & end-to-end test suite
```

---

## Quick Start (Local Setup & Offline Dry Run)

Requires Python 3.11+.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 1. Run a 10-Day Offline Mock Pipeline (Zero API Spend)

```bash
python3 -m arena.pipeline run --mock --date 2026-01-16 --seed-days 10
```

This builds frozen pre-market packets, runs all 4 models in deterministic mock mode, settles completed trading days, updates `site/data/scoreboard.json`, and generates plain-words X drafts (`drafts/YYYY-MM-DD-morning.txt`, `drafts/YYYY-MM-DD-morning-reply.txt`, `drafts/YYYY-MM-DD-evening.txt`, `drafts/week-NN-recap.txt`) plus mobile-readable 1200×675 PNG charts (`drafts/YYYY-MM-DD-morning-chart.png`, `drafts/YYYY-MM-DD-evening-chart.png`, `drafts/week-NN-cumulative.png`).

Generate or refresh a weekly recap on demand:

```bash
python3 -m arena.pipeline weekly --week 1
```

### 2. Preview NextClose Locally

```bash
python3 -m http.server --directory site 8765
# Open http://127.0.0.1:8765
```

### 3. Run the Test Suite

```bash
python3 -m unittest discover -s tests -v
```

---

## Live Daily Loop (OpenRouter + Market Data)

1. Confirm pinned OpenRouter model IDs in `config/models.json`.
2. Export API keys (never commit `.env` files):

```bash
export OPENROUTER_API_KEY="sk-or-..."
# Optional: Massive API for primary SPY adjusted daily bars (falls back to Yahoo Finance if unset)
export MASSIVE_API_KEY="..."
```

3. Clear any mock data before launching a clean live run:

```bash
find data/packets predictions drafts -type f \( -name '*.json' -o -name '*.txt' -o -name '*.svg' \) -delete
python3 -m arena.pipeline build-scoreboard
```

4. **Morning (~9:10 AM ET):** freeze packet, query all 4 models, emit `drafts/YYYY-MM-DD-morning.txt`, `drafts/YYYY-MM-DD-morning-reply.txt`, & `drafts/YYYY-MM-DD-morning-chart.png` (skips NYSE holidays & weekends with exit code 0):

```bash
python3 -m arena.pipeline predict --live
```

5. **Evening (~4:15 PM ET):** settle today's predictions against official adjusted SPY close (including 1:00 PM ET early-close half-days), update `site/data/scoreboard.json`, emit `drafts/YYYY-MM-DD-evening.txt` & `drafts/YYYY-MM-DD-evening-chart.png`:

```bash
python3 -m arena.pipeline score --live
```

---

## Scoring Methodology

- **Target:** Official adjusted Close-to-Close % change of `SPY`: `((close_t / close_{t-1}) - 1) * 100`.
- **Forecast Output:** `{"mu_pct": float, "sigma_pct": float, "reason": str}` where `sigma_pct` is a symmetric **±1σ (~68.3%)** interval half-width (`0.05 <= sigma_pct <= 15.0`).
- **Volatility Anchor:** Frozen packet provides `vix_1d_implied_pct = VIX / sqrt(252)` alongside `trailing_20d_vol_pct` and `market_session` (`regular_1600_et` vs `half_day_1300_et`).
- **Derived Direction:** `implied_p_up = Phi(mu_pct / sigma_pct)`; `implied_direction` is `UP` (`mu > 0`), `DOWN` (`mu < 0`), or `FLAT` (`mu == 0`).
- **Primary Score — Closed-Form Gaussian CRPS** (lower is better, in % pts):
  `CRPS(N(mu, sigma^2), y) = sigma * (z * (2 * Phi(z) - 1) + 2 * phi(z) - 1 / sqrt(pi))`, where `z = (y - mu) / sigma`.
- **CRPS Skill Score (CRPSS):** `1 - mean_crps_model / mean_crps_premarket_flat` (positive beats the pre-market baseline).
- **Secondary Metrics:** MAE (`mean(|y - mu|)`), ±1σ Coverage (`mean(|y - mu| <= sigma)`, target ~68.3%), Mean σ, and Derived Directional Hit Rate (excluding `actual == 0.00%` or `mu == 0.00%`).
- **Anti-Freebie Baselines** (using `VIX / sqrt(252)` when VIX is available, falling back to trailing 20-day realized SPY volatility, floor `0.20%`):
  1. **Pre-market holds flat** (primary): `mu = premarket_pct`
  2. **Always Up (+0.04%)**: `mu = +0.04%`
  3. **Same as Yesterday**: `mu = prior_spy_pct_change`
