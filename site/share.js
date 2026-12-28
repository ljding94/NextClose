// Copy-only formatter for a dashboard history row. No network, DOM or clipboard access.
(() => {
  "use strict";

  const names = new Map(Object.entries({
    claude: "Claude", deepseek: "DeepSeek", gemini: "Gemini", glm: "GLM",
    gpt: "GPT", grok: "Grok", kimi: "Kimi", meta: "Meta",
  }));
  const scoreboard = "nextclose.ljding.com";

  function sourceFor(record) {
    const source = record.premarket_source;
    if (record.mode === "replay") {
      return source === "historical_open_gap_proxy" ? "opening price" : null;
    }
    if (record.mode === "preview") {
      return source === "yfinance:SPY_prepost" ? "prior evening price" : null;
    }
    if (record.mode !== "live") return null;
    switch (source) {
      case "yfinance:SPY_prepost": return "pre-market price";
      case "yfinance:ES=F_fallback": return "S&P 500 futures move";
      case "unavailable_flat_fallback": return "previous close";
      default: return null;
    }
  }

  const jargon = /crps|[σμ]|\bsigma\b|\bp\s*↑|\b20[- ]?(?:d|day)\s+(?:realized\s+)?vol|\b(?:mu|sigma)_pct\b/iu;
  const unsafe = /[\p{Cc}\p{Cf}\p{Cs}\u2028\u2029\ufffe\uffff@#]|<\/?[a-z]|\[\s*(?:replay|preview)\s*\]|\b(?:ignore (?:all |previous )*instructions|guaranteed|buy now|sell now)\b/iu;
  const link = /:\/\/|\b(?:https?|www|javascript|data):|\bwww\.|[\p{L}\d-][.。｡]\p{L}{2,}|\b(?:\d{1,3}\.){3}\d{1,3}\b/iu;

  function safeReason(reason) {
    if (typeof reason !== "string" || !reason.trim() || reason.length > 1000) return false;
    const text = reason.normalize("NFKC");
    return !unsafe.test(text) && !link.test(text);
  }

  function validCall(p, settled, mode) {
    return p && !p.mock && !p.is_mock && (p.mode == null || p.mode === mode) &&
      Number.isFinite(p.mu_pct) && Math.abs(p.mu_pct) <= 25 &&
      Number.isFinite(p.sigma_pct) && p.sigma_pct >= 0.05 && p.sigma_pct <= 15 &&
      (!settled || (Number.isFinite(p.crps) && p.crps >= 0));
  }

  function percent(n, digits = 2) {
    // Keep small nonzero calls consistent with the up/down tally.
    const value = Math.abs(n) < 0.0000001 ? 0 : n;
    const precision = value && Math.abs(value) < 0.5 * 10 ** -digits ? 4 : digits;
    return (value > 0 ? "+" : "") + value.toFixed(precision) + "%";
  }

  function range(p) {
    const bound = n => percent(Number(n.toFixed(1)), 1);
    return "range " + bound(p.mu_pct - p.sigma_pct) + " to " + bound(p.mu_pct + p.sigma_pct);
  }

  // Use a short attributed paraphrase of a factor actually mentioned in the
  // rationale. Never pass a model's links, handles or scoring terms into copy.
  const factors = [
    [/QQQ -[0-9.]+%/i, "a drop in QQQ"],
    [/\btrade truce\b/i, "the trade truce"],
    [/\bchip[- ](?:curb|export|restriction)/i, "chip export concerns"],
    [/\bCPI\b/i, "inflation data"],
    [/\bsell-?off\b/i, "the sell-off"],
    [/\bAI-driven equity weakness\b/i, "weakness in AI stocks"],
    [/\bFed\b/i, "news about the Fed"],
    [/\bchip caution\b/i, "concerns about chip stocks"],
    [/\b(?:falling|easing|lower) (?:Treasury )?yields\b/i, "falling yields"],
    [/\b(?:rising|higher) (?:Treasury )?yields\b/i, "rising yields"],
    [/\b(?:half-day|early close)\b/i, "the shorter trading day"],
    [/\bmixed ETFs?\b/i, "mixed moves across funds"],
    [/\b(?:empty calendar|no (?:scheduled )?events)\b/i, "a quiet calendar"],
    [/\b(?:rebound|bounce)\b/i, "a rebound"],
    [/\b(?:VIX|volatility)\b/i, "expected price swings"],
  ];

  function rationale(call, mode) {
    const reason = call.reason.trim();
    const quote = call.name + ': “' + reason + '”';
    const quotable = !jargon.test(reason.normalize("NFKC")) && !/\b(?:proxy|vol|VIX|CPI|ETFs?|risk-off|risk-on)\b|±/i.test(reason) &&
      (mode === "live" || !/pre-?market/i.test(reason));
    if (quotable) return quote;

    const cues = factors.filter(([pattern]) => pattern.test(reason)).map(([, cue]) => cue);
    if (/\byields?\b/i.test(reason) && !cues.some((cue) => cue.endsWith("yields"))) {
      cues.unshift("bond yields");
    }
    return cues.length ? call.name + " cited " + cues.slice(0, 3).join(" and ") + "." : "";
  }

  function describe(group) {
    const labels = group.map((p) => p.name);
    if (group.length > 3) return group.length + " AIs tied";
    const same = group.every((p) => p.mu_pct === group[0].mu_pct);
    return labels.join(" & ") + (same ? " " + percent(group[0].mu_pct) : " (tie)");
  }

  function buildShare(record, edition = "auto") {
    if (!record || typeof record !== "object") return null;
    const { mode, status, trade_date: date, predictions, premarket_flat_baseline: flat } = record;
    const settled = status === "SETTLED";
    if (edition === "recap" && (!settled || !["live", "replay"].includes(mode))) return null;
    const source = sourceFor(record);
    if (!source || typeof date !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(date) || !Number.isFinite(Date.parse(date)) ||
        new Date(date).toISOString().slice(0, 10) !== date || !validCall(flat, settled, mode)) return null;
    if (record.is_mock || record.mock || record.mixed || record.is_mixed ||
        (record.is_replay && mode !== "replay") || (record.is_preview && mode !== "preview")) return null;
    if (mode === "preview" ? !["UNSCORED", "PENDING"].includes(status) : !settled && status !== "PENDING") return null;
    const actual = record.actual_pct_change;
    if (settled ? !Number.isFinite(actual) || actual <= -100 : actual != null || record.actual_close != null) return null;
    if (record.actual_close != null && (!Number.isFinite(record.actual_close) || record.actual_close <= 0)) return null;
    if (!predictions || typeof predictions !== "object" || Array.isArray(predictions)) return null;

    const calls = [];
    for (const [id, p] of Object.entries(predictions)) {
      if (id === "baseline" || id === "premarket_flat") continue;
      if (!names.has(id) || !validCall(p, settled, mode) || !safeReason(p.reason) ||
          [p.model_id, p.raw_model].some((v) => v != null &&
            (typeof v !== "string" || /^(mock|mixed)\b/i.test(v.trim())))) return null;
      calls.push({ ...p, name: names.get(id) });
    }
    if (calls.length < 2) return null;
    const up = calls.filter((p) => p.mu_pct > 0).length;
    const down = calls.filter((p) => p.mu_pct < 0).length;
    const tally = up + " up · " + down + " down · " + (calls.length - up - down) + " flat";
    const tag = mode === "live" ? "" : mode === "replay" ? "[Replay] " : "[Preview] ";
    const day = new Date(date).toLocaleDateString("en-US", {
      month: "short", day: "numeric", year: "numeric", timeZone: "UTC",
    });
    const label = mode === "live" && Number.isSafeInteger(record.day_number) && record.day_number > 0
      ? "Day " + record.day_number + " · " + day : day;
    const title = tag + "NextClose · " + label + (settled && edition !== "morning" ? " result 🔔" : " ☀️");
    const prior = record.prior_spy_close;
    if (!Number.isFinite(prior) || prior <= 0) return null;
    const value = n => "$" + ((prior / 100) * (100 + n)).toFixed(2) + " (" + percent(n) + ")";
    const ordered = [...calls].sort((a,b) => b.mu_pct - a.mu_pct);
    const top = ordered[0].mu_pct, bottom = ordered.at(-1).mu_pct;
    const origin = source[0].toUpperCase() + source.slice(1);
    const line = (label, n) => label + " · " +
      ordered.filter(p => p.mu_pct === n).map(p => p.name).join(" & ") + " " + value(n);
    const overview = [line("Highest", top), line("Lowest", bottom),
      "Baseline · " + origin + " " + value(flat.mu_pct)].join("\n");
    const above = calls.filter(p => p.mu_pct > flat.mu_pct).length;
    const below = calls.filter(p => p.mu_pct < flat.mu_pct).length;
    const equal = calls.length - above - below;
    const spread = "$" + ((top - bottom) * prior / 100).toFixed(2);
    const comparison = spread + " separates the highest and lowest calls. " +
      above + " above the baseline, " + below + " below" + (equal ? ", " + equal + " equal" : "") + ".";
    const forecasts = ordered.map(p => p.name + ": " + value(p.mu_pct)).join("\n");
    const ranges = ordered.map(p => p.name + ": " + percent(p.mu_pct) + " (" + range(p) + ")").join("\n");
    const signoff = "\n\nNot financial advice";
    const footer = "\n\nLive scoreboard: " + scoreboard;
    let main, reply;
    if (settled && edition !== "morning") {
      const distance = (p) => Math.abs(p.mu_pct - actual);
      const min = Math.min(...calls.map(distance));
      const nearest = calls.filter((p) => distance(p) - min < 1e-8);
      const low = Math.min(...calls.map((p) => p.crps));
      const high = Math.max(...calls.map((p) => p.crps));
      const best = calls.filter((p) => p.crps === low);
      const worst = calls.filter((p) => p.crps === high);
      const beat = calls.filter((p) => p.crps < flat.crps).length;
      const lead = best.find((p) => nearest.includes(p)) || best[0];
      const closest = best.every((p) => nearest.includes(p));
      const close = Number.isFinite(record.actual_close) ? " ($" + record.actual_close.toFixed(2) + ")" : "";
      if (edition === "recap") {
        if (!close || calls.length !== names.size) return null;
        const ranked = [...calls].sort((a,b) => a.crps - b.crps);
        const winners = group => new Intl.ListFormat("en").format(group.map(p => p.name));
        const correct = calls.filter(p => Math.sign(p.mu_pct) === Math.sign(actual)).length;
        const covered = calls.filter(p => distance(p) <= p.sigma_pct + 1e-12).length;
        const gap = "$" + (min * prior / 100).toFixed(2);
        const result = "SPY closed at $" + record.actual_close.toFixed(2) + " (" + percent(actual) + ").";
        const point = "Closest price: " + winners(nearest) + (min === 0 ? " hit the close exactly." : " missed by " + gap + ".");
        const overall = "Best overall: " + winners(best) + " (price and range).";
        const baseline = beat + " of " + calls.length + " beat the " + source + " baseline.";
        const reply = [tag + day + " · " + result, point, overall, baseline].join("\n");
        const main = [tag + "NextClose · Daily recap · " + label, result, "",
          "Forecasts: " + tally, correct + " of " + calls.length + " got the direction right.",
          covered + " of " + calls.length + " ranges included the close.", "",
          point, overall, baseline, "", overview, "",
          "Ranked by price and range", ...ranked.map(p =>
            (ranked.findIndex(q => q.crps === p.crps) + 1) + ". " + p.name + " " + value(p.mu_pct)),
          "", rationale(lead, mode)].join("\n").trim();
        return { main, reply };
      }
      const lines = [title, "SPY closed " + percent(actual) + close, tally, "", overview, ""];
      if (low === high) {
        lines.push("All " + calls.length + " AIs tied overall.", "Closest price: " + describe(nearest));
      } else {
        lines.push((closest ? "Closest: " : "Best overall: ") + describe(best));
        if (!closest) lines.push("Closest price: " + describe(nearest));
        lines.push("Furthest: " + describe(worst));
      }
      lines.push(beat + " of " + calls.length + " beat the flat forecast (" + source + ").", "");
      main = [...lines, "Closing forecasts", forecasts, "", rationale(lead, mode)].join("\n").trim();
      const inside = distance(lead) <= lead.sigma_pct + 1e-12;
      const outcome = lead.name + " " + range(lead) + ". SPY finished " +
        (inside ? "inside" : "outside") + " that range.";
      reply = tag + "SPY calls · " + day + "\n" + ranges + "\n" + outcome + footer;
    } else {
      // Pick the largest departure from the source price, using no settlement fields.
      const lead = calls.reduce((a, b) =>
        Math.abs(b.mu_pct - flat.mu_pct) > Math.abs(a.mu_pct - flat.mu_pct) ? b : a);
      main = [title, "Where will SPY close?", tally, "", overview, "", comparison,
        "", "Closing forecasts", forecasts, "", rationale(lead, mode)].join("\n").trim() + signoff;
      reply = tag + "SPY calls for " + day + ":\n" + ranges + footer;
    }
    if (jargon.test(main) || jargon.test(reply)) return null;
    return { main, reply };
  }

  globalThis.buildShare = buildShare;
})();
