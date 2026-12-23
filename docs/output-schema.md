# AI Market Arena — Output Schema Reference (Season 1)

This document defines the JSON and text artifacts produced by `arena.pipeline` so downstream consumers (scoreboard website, Brand Coach X threads, and weekly recaps) have stable contracts.

---

## 1. Daily Prediction Record: `predictions/YYYY-MM-DD.json`

Written once per trading day (`as_of_date`) immediately after the 4:00 PM ET market close, then updated in place when the next trading day (`target_date`) settles.

```json
{
  "schema_version": "1.0",
  "season": 1,
  "season_name": "Season 1",
  "day_number": 5,
  "as_of_date": "2026-01-09",
  "target_date": "2026-01-12",
  "created_at_utc": "2026-01-09T21:15:00Z",
  "mode": "mock",
  "prompt_version": "s1-v1",
  "packet_path": "data/packets/2026-01-09.json",
  "packet_sha256": "<64-char sha256 hex of canonical packet payload>",
  "as_of_spy_close": 592.41,
  "as_of_spy_pct_change": 0.42,
  "predictions": {
    "gemini": {
      "model_id": "google/gemini-2.5-pro",
      "display_name": "Gemini",
      "raw_model": "google/gemini-2.5-pro",
      "direction": "UP",
      "confidence": 62,
      "p_up": 0.62,
      "reason": "One-sentence explanation grounded in the frozen packet.",
      "latency_ms": 842,
      "usage": { "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0 }
    }
  },
  "settlement": {
    "status": "PENDING",
    "prev_close": 592.41,
    "actual_close": null,
    "actual_pct_change": null,
    "actual_direction": null,
    "settled_at_utc": null,
    "results": {}
  }
}
```

### Field Notes
- **`predictions`**: Always keyed by the 4 canonical Arena slots (`gemini`, `gpt`, `grok`, `claude`).
- **`p_up`**: `confidence / 100` if `direction == "UP"`, else `(100 - confidence) / 100`.
- **`settlement.status`**:
  - `"PENDING"`: `target_date` close not yet observed.
  - `"SETTLED"`: `actual_close != prev_close`; `actual_direction` is `"UP"` or `"DOWN"`. Each slot entry in `settlement.results[slot]` contains `{"outcome": "WIN"|"LOSS", "correct": true|false, "brier": <float>}`.
  - `"VOID"`: exact `0.00%` close (`actual_close == prev_close`); `actual_direction` is `"VOID"`, and each slot entry has `{"outcome": "VOID", "correct": null, "brier": null}`. Excluded from all denominators and streaks.

---

## 2. Static Scoreboard Data: `site/data/scoreboard.json`

Consumed directly by `site/app.js` for the public static leaderboard.

```json
{
  "schema_version": "1.0",
  "generated_at_utc": "2026-01-09T21:15:00Z",
  "mode": "mock",
  "season": 1,
  "season_name": "Season 1",
  "benchmark_ticker": "SPY",
  "settlement_basis": "adjusted_close",
  "decision_cutoff_et": "16:00",
  "prompt_version": "s1-v1",
  "disclaimer": "AI Market Arena is a blind daily prediction experiment for research and benchmarking only — not financial advice.",
  "summary": {
    "total_days": 5,
    "settled_days": 4,
    "void_days": 0,
    "pending_days": 1,
    "base_rate_up": 0.5,
    "climatology_brier": 0.25
  },
  "latest": {
    "day_number": 5,
    "as_of_date": "2026-01-09",
    "target_date": "2026-01-12",
    "packet_sha256": "<sha256>",
    "as_of_spy_close": 592.41,
    "as_of_spy_pct_change": 0.42,
    "status": "PENDING",
    "predictions": [
      {
        "slot": "gemini",
        "display_name": "Gemini",
        "model_id": "google/gemini-2.5-pro",
        "color": "#4285F4",
        "direction": "UP",
        "confidence": 62,
        "p_up": 0.62,
        "reason": "...",
        "outcome": "PENDING",
        "correct": null,
        "brier": null
      }
    ]
  },
  "models": [
    {
      "rank": 1,
      "id": "grok",
      "display_name": "Grok",
      "kind": "model",
      "model_id": "x-ai/grok-3",
      "color": "#F59E0B",
      "wins": 3,
      "losses": 1,
      "voids": 0,
      "settled": 4,
      "hit_rate": 0.75,
      "brier_score": 0.2114,
      "brier_skill_score": 0.1544,
      "streak": 2,
      "streak_label": "W2",
      "avg_confidence": 64.2
    }
  ],
  "baselines": [
    { "id": "always_up", "display_name": "Always Up", "kind": "baseline" },
    { "id": "same_as_today", "display_name": "Same as Today", "kind": "baseline" },
    { "id": "coin_flip", "display_name": "Coin Flip", "kind": "baseline" }
  ],
  "cumulative_series": [
    {
      "day_number": 1,
      "as_of_date": "2026-01-05",
      "target_date": "2026-01-06",
      "actual_direction": "UP",
      "actual_pct_change": 0.41,
      "wins": { "gemini": 1, "gpt": 0, "grok": 1, "claude": 0, "always_up": 1, "same_as_today": 1 }
    }
  ],
  "history": []
}
```

### Baseline Definitions
1. **`always_up`**: Predicts `UP` every settled day with `p_up = 1.0`. Hit Rate = empirical market up-day rate.
2. **`same_as_today`**: Momentum baseline predicting tomorrow's direction equals today's (`as_of_spy_pct_change`) SPY direction (`p_up = 1.0` if today > 0, `0.0` if today < 0; flat `0.00%` prior days are excluded).
3. **`coin_flip`**: Analytical 50/50 reference (`p_up = 0.50` daily → exact Brier Score `0.25`, expected Hit Rate `0.50`, `wins = null`).
4. **BSS Reference**: Brier Skill Score uses the empirical market base-rate climatology `p_bar = mean(y)` with reference Brier `p_bar * (1 - p_bar)`. Returns `null` when `p_bar` is `0.0` or `1.0` (zero variance).

---

## 3. Daily X Post Draft: `drafts/YYYY-MM-DD-post.txt`

Ignored by git (`drafts/` is in `.gitignore`). Generated after every pipeline run in Brand Coach's 5-line Season 1 format:

```text
🏟 AI Market Arena, Day N
Gemini: ⬆️ 62% · GPT: ⬇️ 55% · Grok: ⬆️ 70% · Claude: ⬇️ 58%
Yesterday: SPY +0.4% → Gemini & Grok +1
Scoreboard: Grok 8 · Claude 7 · Gemini 6 · GPT 5 · "Always up" 7
(experiment, not financial advice)
```

### Template Edge Cases
- **Line 2 (Today's calls)**: Always rendered in canonical slot order (`Gemini · GPT · Grok · Claude`), using `⬆️` for `UP` and `⬇️` for `DOWN`.
- **Line 3 (Yesterday's settlement)**:
  - Day 1 (no prior settled day): `Yesterday: Season opener — awaiting first close`
  - Flat `0.00%` close: `Yesterday: SPY +0.0% → VOID (flat close)`
  - 0 winners: `Yesterday: SPY -0.6% → No winners`
  - 1 winner: `Yesterday: SPY +0.4% → Grok +1`
  - 2 winners: `Yesterday: SPY +0.4% → Gemini & Grok +1`
  - 3+ winners: `Yesterday: SPY +0.4% → Gemini, Grok & Claude +1`
- **Line 4 (Scoreboard)**: Models sorted descending by wins (tie-break: higher Hit Rate, lower Brier Score), followed by `· "Always up" <wins>`.
- **Line 5 (Disclaimer)**: Always `(experiment, not financial advice)`.
- **Character budget**: Typical length is 205–245 characters, fitting comfortably inside X's 280-character limit with room for a short link if desired.
