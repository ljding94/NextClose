// Copy-only formatter for a dashboard history row. No network, DOM or clipboard access.
(() => {
  "use strict";

  const names = new Map(Object.entries({
    claude: "Claude", deepseek: "DeepSeek", gemini: "Gemini", glm: "GLM",
    gpt: "GPT", grok: "Grok", kimi: "Kimi", meta: "Meta",
  }));
  const scoreboard = "nextclose.ljding.com";

  // X v3 single-weight ranges. Counting composite emoji by code point is
  // conservative. The only URL we generate is the scoreboard in the reply.
  function weight(text) {
    let count = 0;
    for (const char of text.normalize("NFC")) {
      const n = char.codePointAt(0);
      count += n <= 0x10ff || (n >= 0x2000 && n <= 0x200d) ||
        (n >= 0x2010 && n <= 0x201f) || (n >= 0x2032 && n <= 0x2037) ? 1 : 2;
    }
    return count;
  }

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

  function rationale(call, budget, mode) {
    const reason = call.reason.trim();
    const quote = call.name + ': “' + reason + '”';
    const quotable = !jargon.test(reason.normalize("NFKC")) && !/\b(?:proxy|vol|VIX|CPI|ETFs?|risk-off|risk-on)\b|±/i.test(reason) &&
      (mode === "live" || !/pre-?market/i.test(reason));
    if (quotable && weight(quote) <= budget) return quote;

    const cues = factors.filter(([pattern]) => pattern.test(reason)).map(([, cue]) => cue);
    if (/\byields?\b/i.test(reason) && !cues.some((cue) => cue.endsWith("yields"))) {
      cues.unshift("bond yields");
    }
    for (let n = Math.min(2, cues.length); n; n--) {
      const line = call.name + " cited " + cues.slice(0, n).join(" and ") + ".";
      if (weight(line) <= budget) return line;
    }
    if (!quotable) return null;
    // Shorten long plain-language excerpts only at a word boundary.
    const words = reason.split(/\s+/);
    while (words.length > 2) {
      words.pop();
      const line = call.name + ': “' + words.join(" ") + '…”';
      if (weight(line) <= budget) return line;
    }
    return null;
  }

  function describe(group) {
    const labels = group.map((p) => p.name);
    if (group.length > 3) return group.length + " AIs tied";
    const same = group.every((p) => p.mu_pct === group[0].mu_pct);
    return labels.join(" & ") + (same ? " " + percent(group[0].mu_pct) : " (tie)");
  }

  function buildShare(record) {
    if (!record || typeof record !== "object") return null;
    const { mode, status, trade_date: date, predictions, premarket_flat_baseline: flat } = record;
    const settled = status === "SETTLED";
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
    const title = tag + "NextClose · " + label + (settled ? " result 🔔" : " ☀️");
    const reference = source[0].toUpperCase() + source.slice(1) + ": " + percent(flat.mu_pct);
    const signoff = "\n\nNot financial advice";
    const footer = "\n\nLive scoreboard: " + scoreboard;
    let main, reply;
    if (settled) {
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
      const lines = [title, "SPY closed " + percent(actual), tally, ""];
      if (low === high) {
        lines.push("All " + calls.length + " AIs tied overall.", "Closest price: " + describe(nearest));
      } else {
        lines.push((closest ? "Closest: " : "Best overall: ") + describe(best));
        if (!closest) lines.push("Closest price: " + describe(nearest));
        lines.push("Furthest: " + describe(worst));
      }
      lines.push(beat + " of " + calls.length + " beat the flat forecast (" + source + ").", "");
      const prefix = lines.join("\n") + "\n";
      const why = rationale(lead, 280 - weight(prefix), mode);
      if (!why) return null;
      main = prefix + why;
      const inside = distance(lead) <= lead.sigma_pct + 1e-12;
      reply = tag + lead.name + " called " + percent(lead.mu_pct) + " (" + range(lead) + ").\n" +
        "SPY finished " + (inside ? "inside" : "outside") + " that range.\n" + reference +
        "\n\nWe compared each call and range with a forecast that the move would hold." + footer;
    } else {
      // Pick the largest departure from the source price, using no settlement fields.
      const lead = calls.reduce((a, b) =>
        Math.abs(b.mu_pct - flat.mu_pct) > Math.abs(a.mu_pct - flat.mu_pct) ? b : a);
      const prefix = [title, "Where will SPY close?", tally, reference, "",
        lead.name + ": " + percent(lead.mu_pct) + " (" + range(lead) + ")", ""].join("\n");
      const why = rationale(lead, 280 - weight(prefix + signoff), mode);
      if (!why) return null;
      main = prefix + why + signoff;
      reply = tag + "SPY calls for " + day + ":\n" +
        calls.map((p) => p.name + ": " + percent(p.mu_pct)).join("\n") + footer;
    }
    // Reserve 23 characters for the shortened URL even though its label is shorter.
    if (weight(main) > 280 || weight(reply) - scoreboard.length + 23 > 280 ||
        jargon.test(main) || jargon.test(reply)) return null;
    return { main, reply };
  }

  globalThis.buildShare = buildShare;
})();
