# NextClose (Season 1)

**NextClose** (`nextclose.ljding.com`) is a strictly fair, no-web-search blind pre-market daily prediction benchmark. Every trading morning at **9:10 AM ET** (after 8:30 AM ET macro releases and before the 9:30 AM ET open), eight AI models (**Gemini**, **GPT**, **Grok**, **Claude**, **DeepSeek**, **Kimi**, **GLM**, **Meta**) receive the **exact same frozen pre-market data packet** (verified by canonical JSON SHA-256 and strict RSS `published_utc <= cutoff_utc` filtering) and output a continuous Gaussian forecast **`μ ± 1σ`** for today's official `SPY` Close-to-Close % change. At **4:15 PM ET**, forecasts are settled against `SPY`'s adjusted close and scored with closed-form **Gaussian CRPS**.

> **Disclaimer:** NextClose is an independent experimental benchmark for research and evaluation only — **not financial advice**.

---

## Architecture

```text
config/models.json          # NextClose Season 1 config + 8 pinned OpenRouter model IDs (temperature=0)
arena/
  calendar_utils.py         # NYSE trading day & holiday calendar helpers
  data_packet.py            # Pre-market 09:10 ET frozen packet + SHA-256 + hard RSS look-ahead guard
  prompt.py                 # Single shared s1-v2.2-nextclose prompt (mu_pct, sigma_pct, reason) & validator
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

This builds frozen pre-market packets, runs all 8 models in deterministic mock mode, settles completed trading days, updates `site/data/scoreboard.json`, and generates plain-words X drafts (`drafts/YYYY-MM-DD-morning.txt`, `drafts/YYYY-MM-DD-morning-reply.txt`, `drafts/YYYY-MM-DD-evening.txt`, `drafts/week-NN-recap.txt`) plus mobile-readable 1200×675 PNG charts (`drafts/YYYY-MM-DD-morning-chart.png`, `drafts/YYYY-MM-DD-evening-chart.png`, `drafts/week-NN-cumulative.png`).

Generate or refresh a weekly recap on demand:

```bash
python3 -m arena.pipeline weekly --week 1
```

### 2. Preview NextClose Locally

```bash
python3 -m arena.dashboard
# Open http://127.0.0.1:8765
```

The local dashboard polls once a minute for Yahoo Finance SPY bars, including five-minute pre-market prices. Quotes can be delayed. The 1D chart covers 4 a.m. ET to the scheduled close. Intraday history is limited to the last month. Longer ranges use daily bars. Historical prices use the selected session’s adjustment basis. Forecast dollars equal the previous adjusted close times `1 + mu_pct/100`. The ±1σ range uses `sigma_pct` on that same base.

Select a history date to inspect a session or a forecast to read its rationale. The baseline assumes the pre-market move holds through the close. Historical replays use the opening gap as a proxy.

The results table highlights the closest return estimate in green and the lowest daily CRPS in blue. Hover, focus or tap a CRPS label for its definition. Standings compare all settled dates with scores for every method in the selected run, including days beyond the first page. Ties count for every closest forecast. The lowest mean CRPS wins. Each model receives this objective in the shared system prompt.

The dashboard reads the morning predictions from the scoreboard, including pending sessions. During the day only the market quote changes. The right-hand rows compare the frozen ranges on one scale. An arrow at either end means SPY is outside the displayed scale. Select a model to isolate its range and read the reasoning. A second prediction run cannot replace a saved live session.

The local server reads the flagship replay from `/api/replays`. Static hosting uses `site/data/replays.json`. Unpublished forecasts are left blank. The dashboard never calls a model. Cloudflare Workers serves intraday prices at `/api/market` in production. A dated snapshot is shown if the feed fails.

Agent logos from [Lobe Icons](https://github.com/lobehub/lobe-icons), version 1.107.0, [MIT license](site/icons/LICENSE.txt).

### 3. Run the Test Suite

```bash
python3 -m unittest discover -s tests -v
```

---

## Historical flagship replay, December 10–23, 2026

The original replay compared **80 forecasts across 10 completed sessions**, with one baseline per day. Each model received the same frozen packet for a given date, including the same headlines, and the same `s1-v2.2-nextclose` prompt. The replay uses the 9:30 a.m. opening price as a proxy for the 9:10 a.m. quote. These retrospective results cannot establish live pre-market performance.

| Method | Mean CRPS ↓ | Closest days ↑ | Lowest CRPS days ↑ |
|---|---:|---:|---:|
| GPT-6.3 Astra | 0.712720 | 1 | 1 |
| Claude Opus 5.6 | 0.712775 | 1 | 4 |
| DeepSeek V4 Pro (0813) | 0.731295 | 4 | 3 |
| Gemini 4 Carbon | 0.731348 | 0 | 0 |
| Pre-market holds flat | 0.739911 | 3 | 1 |
| Kimi K3.1 Pro | 0.741730 | 1 | 1 |
| Meta Muse Wonder | 0.747970 | 0 | 0 |
| Grok 4.7 | 0.796971 | 1 | 0 |
| GLM 5.4 | 0.828704 | 1 | 0 |

The closest-day counts include ties. GPT and Claude finished less than 0.0001 percentage points apart in mean CRPS. Ten sessions provide little evidence for a lasting difference.

### Recorded OpenRouter usage

| Calls with reported usage | Count | Cost (USD) |
|---|---:|---:|
| Original flagship forecasts | 40 | $0.63020640 |
| Additional forecasts, including successful retries | 40 | $0.35590205 |
| Failed DeepSeek attempts | 7 | $0.05998108 |
| **Total** | **87** | **$1.04608953** |

The expansion cost **$0.41588313** including failures. Seven DeepSeek attempts used all 2,048 completion tokens on reasoning. The successful retries on December 10, 14, 15, 17, 18, 21 and 23 used an 8,192-token limit. All other forecasts used the 2,048-token limit. This exception affects comparability. The December 24 replay added eight forecasts at an 8,192-token ceiling for $0.0923114. The dashboard now covers 11 replay dates and 88 forecasts. The original four-model preview is separate from scored runs.

### Rebuild the static replay without model calls

The original four forecasts per day remain in `drafts/replay-flagship-news/records/`. The dashboard joins DeepSeek, Kimi, GLM and Meta from `drafts/replay-flagship-additions/responses/` by date, model ID, prompt version and packet hash. The earlier non-flagship lineup stays outside this comparison. The local archives are git-ignored, so a fresh checkout can display the exported snapshot without those files.

```bash
python3 -m arena.dashboard --export-replay
```

The export writes only dashboard fields and scores to `site/data/replays.json`. With the supplementary manifest present it checks the lineup before replacing the snapshot. It leaves the live scoreboard, predictions, packets and raw replay records untouched. To audit costs, sum each original record’s `predictions.*.usage.cost` once, then add `requests[].usage.cost` from each saved addition and the usage entries in `failures.jsonl`. The original response checkpoints duplicate costs already included in the records.

---

## Scheduled production runs

[NextClose daily](https://github.com/ljding94/NextClose/actions/workflows/daily.yml) runs on `main` in America/New_York time. GitHub stores `OPENROUTER_API_KEY` as an Actions secret. The job skips weekends and exchange holidays.

- UTC triggers include earlier hours to tolerate delayed scheduling. Each runner selects its operation by actual Eastern time. Only arrivals from 8:40 through 9:19 a.m. can start the forecast job. The first eligible job prepares the runner and waits for 9:10 a.m. ET. It uses completed five-minute bars through the cutoff, prior international closes and timestamp-filtered news. A delayed job must start model requests before 9:20 and finish before 9:30. The first saved forecast for a date is final.
- The first eligible run from 4:15 p.m. ET settles pending records with adjusted SPY closes, including on early-close days. Additional UTC triggers retry pending settlements at 4:35 p.m. ET and later in the evening. Settlement never calls models.
- The designated Eastern-time Mac checks for a missing morning job at 9:02 a.m. and pending settlement at 4:16 p.m. The morning check stops at 9:05 so the independent Orca monitor can review exceptions. Both local triggers require a logged-in, awake Mac and authenticated GitHub CLI access. See [installation and recovery](docs/daily-incident.md#december-30-morning-failover).
- Successful changes to packets, forecasts and the scoreboard are pushed to GitHub for Cloudflare deployment. GitHub scheduling and deployment can introduce delays. The workflow fails if a required close is missing or an eight-model forecast is incomplete.
- In **Run workflow**, choose **check** to test the pipeline, Git access, model catalog, credentials and SPY history without paid inference. **forecast** and **settle** use the production time and duplicate guards. A failed paid invocation can incur charges before the full result is saved.

## Live Daily Loop (OpenRouter + Market Data)

1. The pinned OpenRouter lineup in `config/models.json` is GPT-6.3 Astra, Claude Opus 5.6, Gemini 4 Carbon, Grok 4.7, DeepSeek V4 Pro (0813), Kimi K3.1 Pro, GLM 5.4 and Meta Muse Wonder. Each model receives one shared packet per trading day with an 8,192-token completion limit and low reasoning effort. The baseline uses no model tokens. Historical forecasts retain the model IDs recorded when they ran.
2. Export API keys (never commit `.env` files):

```bash
export OPENROUTER_API_KEY="sk-or-..."
# Optional: Massive API for primary SPY adjusted daily bars (falls back to Yahoo Finance if unset)
export MASSIVE_API_KEY="..."
```

3. Keep mock runs in a separate working directory using `--root` with a copy of `config/models.json`. Preserve live records and the replay archive.

4. **Morning (~9:10 AM ET):** freeze packet, query all 8 models, emit `drafts/YYYY-MM-DD-morning.txt`, `drafts/YYYY-MM-DD-morning-reply.txt`, & `drafts/YYYY-MM-DD-morning-chart.png` (skips NYSE holidays & weekends with exit code 0):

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
