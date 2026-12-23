# AI Market Arena (Season 1)

**AI Market Arena** is a strictly fair, no-web-search blind daily prediction benchmark. Every trading day after the 4:00 PM ET close, four frontier AI models (**Gemini**, **GPT**, **Grok**, **Claude**) receive the **exact same frozen daily market data packet** (verified by canonical JSON SHA-256) and identical prompt (`temperature = 0`), and predict whether `SPY` will close **UP** or **DOWN** on the next trading day with confidence (`50..100`) and a one-sentence rationale.

> **Disclaimer:** AI Market Arena is an independent experimental benchmark for research and evaluation only — **not financial advice**.

---

## Architecture

```text
config/models.json          # Season 1 metadata + 4 pinned OpenRouter model IDs (temperature=0)
arena/
  calendar_utils.py         # NYSE trading day & holiday calendar helpers
  data_packet.py            # Frozen daily market packet + SHA-256 (Massive -> Yahoo fallback, macro, RSS)
  prompt.py                 # Single shared Season 1 prompt & strict JSON validator
  adapters.py               # Decoupled OpenRouterAdapter (live) & MockAdapter (offline deterministic)
  scoring.py                # Adjusted-close settlement, VOID handling, Hit Rate, Brier, BSS, 3 baselines
  pipeline.py               # End-to-end CLI (`run`, `settle`, `build-scoreboard`) + X draft generator
data/packets/               # Frozen canonical packets (`YYYY-MM-DD.json`)
predictions/                # Auditable daily model predictions & settlements (`YYYY-MM-DD.json`)
drafts/                     # Git-ignored daily X post drafts (`YYYY-MM-DD-post.txt`)
site/                       # Zero-dependency static scoreboard website (GitHub / Cloudflare Pages ready)
docs/output-schema.md       # Output schema reference for scoreboard & social templates
tests/                      # Unit & end-to-end tests
```

---

## Quick Start (Local Setup & Offline Dry Run)

Requires Python 3.11+.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 1. Run an Offline Mock Pipeline (Zero API Spend)

Simulate a 5-day dry run ending on a specific trading date (builds frozen packets, generates deterministic predictions, settles prior days, rebuilds `site/data/scoreboard.json`, and writes `drafts/YYYY-MM-DD-post.txt`):

```bash
python3 -m arena.pipeline run --mock --date 2026-01-09 --seed-days 5
```

Or run a single mock trading day:

```bash
python3 -m arena.pipeline run --mock --date 2026-01-12
```

### 2. Preview the Static Scoreboard Locally

```bash
python3 -m http.server --directory site 8000
# Open http://localhost:8000
```

### 3. Run the Test Suite

```bash
python3 -m unittest discover -s tests -v
# or with pytest if installed:
pytest -v
```

---

## Live Mode (OpenRouter + Market Data)

1. Edit pinned OpenRouter model IDs if desired in `config/models.json`.
2. Export API keys (never commit `.env` files):

```bash
export OPENROUTER_API_KEY="sk-or-..."
# Optional: Massive API for primary SPY adjusted daily bars (falls back cleanly to Yahoo Finance if unset)
export MASSIVE_API_KEY="..."
```

3. Before starting a clean live dry run or Season 1 launch, clear any prior mock artifacts:

```bash
rm -f data/packets/*.json predictions/*.json drafts/*.txt
python3 -m arena.pipeline build-scoreboard
```

4. Run a live daily cycle after 4:00 PM ET:

```bash
python3 -m arena.pipeline run --live
```

Optional tomorrow calendar events can be supplied in `data/calendar/YYYY-MM-DD.json` or `config/calendar.json` (keyed by `YYYY-MM-DD`).

---

## Scoring Methodology

- **Settlement**: Split/dividend-adjusted `SPY` closing price (`close_t` vs `close_{t-1}`).
  - `close_t > close_{t-1}` → `UP` (`y = 1`)
  - `close_t < close_{t-1}` → `DOWN` (`y = 0`)
  - Exact `0.00%` (`close_t == close_{t-1}`) → `VOID` (excluded from all denominators and streaks)
- **Probability Mapping**: `p_up = confidence / 100` if `UP`, else `(100 - confidence) / 100`.
- **Metrics**:
  - **Hit Rate**: `wins / settled`
  - **Brier Score**: `mean((p_up - y)^2)` (lower is better; `0.000` perfect, `0.250` coin flip)
  - **Brier Skill Score (BSS)**: `1 - BS / (p_bar * (1 - p_bar))` where `p_bar` is the empirical up-day base rate (`null` if all settled days share the same outcome)
  - **Streak**: Consecutive wins (`W#`) or losses (`L#`) across non-VOID settled days
- **Three Baselines**:
  1. **Always Up**: Predicts `UP` every day with `p_up = 1.0`.
  2. **Same as Today**: Momentum baseline predicting tomorrow matches today's `SPY` direction (`p_up = 1.0` if today > 0, `0.0` if today < 0).
  3. **Coin Flip**: Analytical `p_up = 0.50` every day (exact Brier `0.250`, expected Hit Rate `50%`).

---

## Deploying the Static Scoreboard

`site/` is a self-contained static directory with zero external runtime dependencies. Point GitHub Pages or Cloudflare Pages directly at `site/` (no build step required).
