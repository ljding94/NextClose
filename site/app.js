"use strict";

const $ = (id) => document.getElementById(id);
const catalog = [
  ["gpt", "GPT", "openai", "#089d80"],
  ["claude", "Claude", "claude-color", "#dc7652"],
  ["gemini", "Gemini", "gemini-color", "#4285ed"],
  ["grok", "Grok", "grok", "#42485a"],
  ["deepseek", "DeepSeek", "deepseek-color", "#3665dd"],
  ["kimi", "Kimi", "kimi-color", "#158ba2"],
  ["glm", "GLM", "zai", "#9f507d"],
  ["meta", "Meta", "meta-color", "#006ed4"],
  ["baseline", "Baseline", "baseline", "#7954b9"],
];
let forecasters = catalog;
let roster = new Map();
const modelNames = new Map([
  ["deepseek/deepseek-v4-pro-0813", "DeepSeek V4 Pro"],
  ["moonshotai/kimi-k3.1-pro", "Kimi K3.1 Pro"],
  ["z-ai/glm-5.4", "GLM 5.4"],
  ["meta/muse-wonder", "Meta Muse Wonder"],

  ["openai/gpt-6.3-astra", "GPT-6.3 Astra"],
  ["anthropic/claude-opus-5.6", "Claude Opus 5.6"],
  ["google/gemini-4-carbon", "Gemini 4 Carbon"],
  ["openai/gpt-6.2-sol", "GPT-6.2 Sol"],
  ["anthropic/claude-sonnet-5.6", "Claude Sonnet 5.6"],
  ["google/gemini-helium", "Gemini Helium"],
  ["x-ai/grok-4.7", "Grok 4.7"],
]);

// Read the selected day's model ID so older forecasts keep their original names.
function modelLabel(prediction, fallback) {
  const id = prediction.model_id;
  const label = document.createElement("span");
  label.textContent = modelNames.get(id) || id || fallback;
  return label.innerHTML;
}

const usd = (n) => (Number.isFinite(n) ? "$" + n.toFixed(2) : "—");
const pct = (n) => (Number.isFinite(n) ? (n > 0 ? "+" : "") + n.toFixed(2) + "%" : "—");
const tone = (n) => (n > 0 ? "up" : n < 0 ? "down" : "");
const dateText = (d, year = false) =>
  new Date(d + "T12:00:00").toLocaleDateString("en-US", {
    month: "short",
    day: "numeric",
    year: year ? "numeric" : undefined,
  });
const clock = (m) => Math.floor(m / 60) + ":" + String(m % 60).padStart(2, "0");
const icon = (file) => `<img src="icons/${file}.svg" alt="">`;
let feed = { daily: [], intraday: [], halfDays: [], stale: [] };
let previews = [], historyRows = [],
  days = [],
  selected = null,
  selectedLineup = null,
  span = "1D",
  focused = null,
  limit = 10;
let row, closeMinute, points, prior, quote, usingDaily;
let loading = false;

function baselineReason(record) {
  if (record.mode === "preview") return "The baseline holds the prior evening’s SPY price through the close. The range uses recent daily volatility.";
  let assumption = "The baseline assumes SPY keeps its 9:10 a.m. pre-market move through the close.";
  if (record.premarket_source === "historical_open_gap_proxy") {
    assumption = "This replay uses the opening gap as a proxy for the pre-market move. The baseline assumes SPY closes at its opening price.";
  } else if (record.premarket_source === "unavailable_flat_fallback") {
    assumption = "Pre-market data was unavailable, so the baseline uses the previous close.";
  } else if (record.premarket_source === "yfinance:ES=F_fallback") {
    assumption = "The baseline assumes SPY closes with the morning percentage move in S&P 500 futures.";
  }
  const volatility = record.premarket_flat_baseline.sigma_source === "vix_1d_implied"
    ? "one day of volatility implied by the VIX"
    : "recent daily volatility";
  return assumption + " The range uses " + volatility + ".";
}

function forecast(record, id) {
  const p = id === "baseline" ? record?.premarket_flat_baseline : record?.predictions?.[id];
  if (!record?.prior_spy_close || !Number.isFinite(p?.mu_pct) || !Number.isFinite(p?.sigma_pct)) return null;
  const scale = record.prior_spy_close / 100;
  const price = scale * (100 + p.mu_pct);
  const width = scale * p.sigma_pct;
  return { ...p, price, low: price - width, high: price + width };
}

async function read(url) {
  const response = await fetch(url, { cache: "no-store" });
  if (!response.ok) throw new Error(url);
  return response.json();
}

async function refresh() {
  if (loading) return;
  loading = true;
  $("refresh").disabled = true;
  try {
    const [data, scores, archived, previewData] = await Promise.allSettled([
      read("/api/market").catch(async () => {
        if (feed.intraday.length) return { ...feed, saved: true };
        return read("data/market.json");
      }),
      read("data/scoreboard.json"),
      read("/api/replays").then((rows) => rows.length ? rows : read("data/replays.json"))
        .catch(() => read("data/replays.json")),
      read("data/previews.json"),
    ]);
    if (Array.isArray(previewData.value)) previews = previewData.value;
    if (data.value) feed = data.value;
    else feed.stale = ["daily", "intraday"];
    if (scores.value?.models) roster = new Map(scores.value.models.map(m => [m.id, m]));
    // Keep live and archived scores separate even when dates overlap.
    const records = new Map();
    const live = (scores.value?.history || []).map((r) => ({ ...r, mode: r.mode || scores.value.mode }));
    for (const r of [...live, ...(archived.value || []).slice().reverse()]) {
      if (r.lineup === "Original") continue;
      const key = r.trade_date + lineupKey(r);
      if (!records.has(key)) records.set(key, r);
    }
    if (scores.value || archived.value) {
      historyRows = [...records.values()].sort((a, b) => b.trade_date.localeCompare(a.trade_date));
    }
    days = [
      ...new Set([feed.day, ...previews.map(r => r.trade_date), ...historyRows.map((r) => r.trade_date), ...feed.daily.map((r) => r[0])]),
    ]
      .filter(Boolean)
      .sort()
      .reverse();
    $("date").replaceChildren(...days.map((d) => new Option(dateText(d, true), d)));
    $("status").textContent = feed.saved ? "Saved prices" : feed.status || "Price feed offline";
    $("status").classList.toggle("open", !feed.saved && ["Market open", "Pre-market"].includes(feed.status));
    if (selected && !days.includes(selected)) selected = null;
    render();
    renderHistory();
  } finally {
    loading = false;
    $("refresh").disabled = false;
  }
}

function selectDay(d, lineup = selectedLineup) {
  selectedLineup = lineup;
  const explicitRun = historyRows.some(r => r.trade_date === d && lineupKey(r) === lineup && r.mode !== "live");
  selected = d === days[0] && !explicitRun ? null : d;
  focused = null;
  reasonDismissed = false;
  span = "1D";
  render();
  renderHistory();
}

function render() {
  const day = selected || days[0];
  $("date").value = day;
  $("prev").disabled = !day || days.indexOf(day) >= days.length - 1;
  $("next").disabled = !day || days.indexOf(day) <= 0;
  const matches = historyRows.filter((r) => r.trade_date === day);
  row = (selected && matches.find(r => lineupKey(r) === selectedLineup)) ||
    matches.find(r => r.mode === "live") || matches[0] || previews.find(r => r.trade_date === day);
  forecasters = catalog.filter(([id]) => id === "baseline" ||
    (row ? row.predictions?.[id] : roster.has(id))).map(method => namedMethod(method, row));
  closeMinute = row?.market_session === "half_day_1300_et" || feed.halfDays.includes(day) ? 780 : 960;
  const settled = row?.actual_close;
  // Express past bars in the selected session's dollars. Only use the
  // adjustment factor, never the eventual close, to scale intraday trades.
  const raw = feed.daily.filter(([d]) => d <= day);
  const last = raw.at(-1);
  const anchor = last?.[0] === day && settled != null ? settled : last?.[1];
  const scale = last?.[2] ? anchor / last[2] : 1;
  const factors = new Map(raw.map(([d, price, adj]) => [d, adj ? (adj / price) * scale : 1]));
  const daily = raw.map(([d, price, adj]) => [d, adj ? adj * scale : price]);
  const intraday = feed.intraday.map(([d, m, p]) => [d, m, p * (factors.get(d) || 1)]);
  const intra = intraday.filter(([d]) => d === day);
  prior = row?.prior_spy_close ?? daily.filter(([d]) => d < day).at(-1)?.[1];
  const final =
    day && feed.day && (day < feed.day || (day === feed.day && feed.status === "Market closed"));
  const dailyPrice = daily.at(-1)?.[0] === day ? daily.at(-1)[1] : null;
  quote = settled ?? (final ? dailyPrice : null) ?? intra.at(-1)?.[2] ?? dailyPrice;
  usingDaily = span !== "1D" && span !== "5D";
  if (span === "1D") {
    points = intra.map(([, m, p]) => [m, p, clock(m)]);
    if (final && quote != null && intra.length) points.push([closeMinute, quote, clock(closeMinute)]);
  } else if (span === "5D") {
    const sessions = [...new Set([...daily.map(([d]) => d), day])].slice(-5);
    points = intraday
      .filter(([d, m]) => sessions.includes(d) && (m >= 570 || d === day))
      .map(([d, m, p], i) => [i, p, dateText(d) + " · " + clock(m), d]);
    if (new Set(points.map((p) => p[3])).size < sessions.length) usingDaily = true;
  }
  if (usingDaily && day) {
    const start = new Date(day + "T12:00:00Z");
    const dayNumber = start.getUTCDate();
    start.setUTCMonth(start.getUTCMonth() - (span === "1Y" ? 12 : parseInt(span)), 1);
    const monthEnd = new Date(Date.UTC(start.getUTCFullYear(), start.getUTCMonth() + 1, 0));
    start.setUTCDate(Math.min(dayNumber, monthEnd.getUTCDate()));
    const slice =
      span === "5D" ? daily.slice(-5) : daily.filter(([d]) => d > start.toISOString().slice(0, 10));
    points = slice.map(([d, p], i) => [i, p, dateText(d), d]);
    if (quote != null && points.at(-1)?.[3] !== day)
      points.push([points.length, quote, dateText(day), day]);
  }
  if (!day) points = [];
  if (span !== "1D" && !quote && points.length) {
    // Avoid attributing the prior session's quote to a pending trading day.
    $("price").title = "Waiting for this session’s first trade";
  } else $("price").title = "";
  if (span !== "1D" && quote != null && points.at(-1)?.[3] === day) points.at(-1)[1] = quote;
  for (const b of $("windows").children) b.setAttribute("aria-pressed", b.textContent === span);
  $("price").textContent = usd(quote);
  const base = span === "1D" ? prior : points[0]?.[1];
  $("change").textContent =
    base && quote != null
      ? `${quote >= base ? "+" : "−"}${usd(Math.abs(quote - base))} (${pct(100 * (quote / base - 1))})`
      : "";
  $("change").className = tone(quote - base);
  const source = [];
  if (settled != null) source.push("Adjusted close");
  else if (final && quote != null) source.push("Market close");
  else if (intra.length) source.push("As of " + clock(intra.at(-1)[1]) + " ET");
  if (points.length) source.push("Yahoo Finance", usingDaily ? "Daily" : "5 min");
  if (!final && points.length) source.push("May be delayed");
  if (span === "1D" && !points.length && forecasters.some(([id]) => forecast(row, id))) source.push("No intraday bars");
  if (feed.saved) source.push("Saved prices through " + dateText(feed.day, true));
  else if (feed.stale.length) source.push("Feed unavailable or stale");
  $("source").textContent = source.join(" · ") || "Waiting for prices";
  renderPublication(row, forecasters);
  $("mode").classList.toggle("live", row?.mode === "live");
  $("mode").textContent = { preview:"Preview", live:"9:10 ET", replay: "Replay", mock: "Mock", mixed: "Mixed" }[row?.mode] || "";
  $("forecast-title").textContent = ["preview", "replay", "live"].includes(row?.mode) ? "Closing forecasts" : "Pre-market forecasts";
  document.querySelector(".explain").textContent = row ? "±1σ range · ~68%" : "";
  renderAgents();
  draw();
}

function renderAgents() {
  const available = forecasters.filter(([id]) => forecast(row, id));
  if (!available.some(([id]) => id === focused)) focused = null;
  // A shared scale keeps the widths and the SPY marker comparable across forecasts.
  const bounds = available.flatMap(([id]) => {
    const p = forecast(row, id);
    return [p.low, p.high];
  });
  // Only the market marker moves. Keep the scale fixed to the morning packet.
  const low = Math.min(...bounds),
    high = Math.max(...bounds);
  const position = (value) => (high === low ? 50 : (100 * (value - low)) / (high - low));
  $("reference").textContent =
    available.length && quote != null ? (row.actual_close != null ? "SPY close" : "SPY price") : "";
  const waiting = !available.length && $("date").value === feed.day && roster.size > 0;
  $("availability").hidden = !waiting;
  $("availability").textContent = waiting ?
    (feed.status === "Market closed" ? "No forecasts were published for this session." :
      "Waiting for the morning forecasts. The data cutoff is 9:10 a.m. ET.") : "";

  if (row?.mode === "preview") {
    $("availability").hidden = false;
    const time = new Date(row.created_at_utc).toLocaleString("en-US", {
      timeZone: "America/New_York", month: "short", day: "numeric", hour: "numeric", minute: "2-digit"
    });
    $("availability").textContent = "Generated " + time + " ET with the original four models. Excluded from Season 1 standings.";
  }
  const activeSlot = document.activeElement?.dataset.slot;
  const reason = $("reason");
  // Preserve the shared explanation when rebuilding the buttons on refresh.
  document.querySelector(".forecasts").closest(".panel").after(reason);
  $("agents").innerHTML =
    available
      .map(([id, name, file, color]) => {
        const p = forecast(row, id);
        return `<button class="agent" style="--accent:${color}" data-slot="${id}" title="±1σ: ${usd(p.low)} – ${usd(p.high)}" aria-pressed="${id === focused}" aria-expanded="${id === focused}" aria-controls="reason">
      <span class="agent-name">${icon(file)}<span>${modelLabel(p, name)}</span></span>
      <span class="estimate"><b>${usd(p.price)}</b><span class="delta ${tone(p.mu_pct)}">${pct(p.mu_pct)}</span></span>
      <span class="range" aria-hidden="true">
        <span style="left:${position(p.low)}%;right:${100 - position(p.high)}%"></span>
        ${quote == null ? "" : `<i class="${quote < low ? "below" : quote > high ? "above" : ""}" style="left:${Math.min(100,Math.max(0,position(quote)))}%"></i>`}
      </span>
      </button>`;
      })
      .join("") || "<p>No forecasts recorded for this session.</p>";
  if (waiting) {
    $("agents").innerHTML = forecasters.filter(([id]) => roster.has(id)).map(([id,name,file]) =>
      `<div class="roster-item">${icon(file)}${modelLabel(roster.get(id),name)}</div>`).join("");
  }
  if (!available.length && historyRows.length) {
    const link = document.createElement("button");
    const latest = historyRows[0];
    const kind = latest.mode === "replay" ? "replay" : "forecasts";
    link.textContent = `View ${dateText(latest.trade_date, true)} ${kind} →`;
    link.className = "latest";
    link.onclick = () => selectDay(latest.trade_date, lineupKey(latest));
    (waiting ? $("availability") : $("agents").firstChild).append(link);
  }
  if (activeSlot) document.querySelector(`[data-slot="${activeSlot}"]`)?.focus({ preventScroll:true });
  const choice = focused || (!reasonDismissed && available.find(([id]) => id !== "baseline" && row.predictions[id]?.reason)?.[0]);
  $("reason").hidden = !choice;
  if (choice) {
    const p = forecast(row, choice);
    const limits = document.createElement("strong");
    const name = available.find(([id]) => id === choice)[1];
    limits.textContent = (modelNames.get(p.model_id) || name) + " · " + usd(p.low) + " – " + usd(p.high);
    const cue = document.createElement("small");
    cue.textContent = "Tap or click a model to see its reasoning.";
    reason.replaceChildren(limits, choice === "baseline" ? baselineReason(row) : p.reason || "");
    if (focused) {
      const button = $("agents").querySelector('[data-slot="' + focused + '"]');
      reason.style.setProperty("--accent", button.style.getPropertyValue("--accent"));
      button.after(reason);
    } else reason.append(cue);
  }
}

let reasonDismissed = false;
function toggleAgent(id) {
  reasonDismissed = focused === id;
  focused = focused === id ? null : id;
  renderAgents();
  draw();
  document.querySelector('[data-slot="' + id + '"]')?.focus({ preventScroll: true });
}

// Compare like-for-like runs. Model changes start a new set of standings.
function lineupKey(record) {
  return JSON.stringify([record.mode, record.prompt_version, ...catalog.map(([id]) => record.predictions?.[id]?.model_id)]);
}

function scoreDay(record, methods) {
  const values = methods.map(([id]) => forecast(record, id));
  const settled = record.status === "SETTLED" && Number.isFinite(record.actual_pct_change);
  const errors = values.map((p) => settled && p ? Math.abs(p.mu_pct - record.actual_pct_change) : Infinity);
  const scores = values.map((p) => settled && Number.isFinite(p?.crps) ? p.crps : Infinity);
  const closest = errors.map((error) => error - Math.min(...errors) < 1e-8);
  const best = scores.map((score) => Number.isFinite(score) && score === Math.min(...scores));
  return { record, values, closest, scores, best, complete: scores.every(Number.isFinite) };
}

function summarize(results, methods) {
  const settled = results.filter((d) => d.complete);
  const n = settled.length;
  const wins = methods.map((_, i) => settled.filter((d) => d.closest[i]).length);
  const means = methods.map((_, i) => settled.reduce((sum, d) => sum + d.scores[i], 0) / (n || 1));
  const best = Math.min(...means);
  const most = Math.max(...wins);
  return { n, wins, means, best, most };
}

function renderStandings({ n, wins, means, best, most }) {
  if (!n) {
    $("standings").replaceChildren();
    return;
  }
  const cells = (items) => items.map((item) => `<td>${item}</td>`).join("");
  $("standings").innerHTML =
    '<tr><th scope="row" colspan="2">Closest days ↑</th>' +
    cells(wins.map((v) => `<span class="${v === most ? "closest" : ""}">${v}/${n}</span>`)) +
    '</tr><tr><th scope="row" colspan="2"><button class="crps-help" aria-describedby="crps-tip">Mean CRPS ↓</button></th>' +
    cells(means.map((v) => `<span ${Math.abs(v-best)<1e-12 ? 'class="best" title="Best overall forecast"' : ""}>${v.toFixed(4)}</span>`)) +
    "</tr>";
}

function renderWinners(results, methods, reset) {
  const strip = $("winners");
  strip.hidden = !results.length;
  const left = reset ? 0 : strip.scrollLeft;
  const labels = '<div class="win-label"><strong>Daily wins</strong><span>Closest</span><span>CRPS ↓</span></div>';
  strip.innerHTML = labels + results.map(d => {
    const day = d.record.trade_date;
    const groups = [d.closest, d.best].map(flags => methods.filter((_,i) => d.complete && flags[i]));
    const names = groups.map(group => group.map(m => m[0] === "baseline" ? flatSource(d.record) + " flat" : m[1]).join(", ") || "Pending");
    const title = dateText(day,true) + " · Closest " + names[0] + " · Lowest CRPS " + names[1];
    const badges = groups.map(group => '<span>' + (group.map(m => icon(m[2])).join("") || "—") + '</span>');
    return `<button data-day="${day}" title="${title}" aria-label="${title}" ${row === d.record ? 'aria-current="date"' : ""}>
      <strong>${dateText(day)}</strong>${badges.join("")}</button>`;
  }).join("");
  const current = strip.querySelector('[aria-current="date"]');
  strip.scrollLeft = reset && current ? current.offsetLeft - strip.firstChild.offsetWidth : left;
}


const compactHistory = matchMedia("(max-width: 680px)");
let historySelection, historyLineup;
compactHistory.addEventListener("change", renderHistory);

function renderCompactHistory(results, methods, summary, price) {
  const { n, wins, means, best, most } = summary;
  const left = tableViewport.scrollLeft;
  const unit = price ? usd : pct;
  const latest = results[0].record;
  const type = {live:"Live", replay:"Replay", mock:"Mock"}[latest.mode] || "History";
  $("history-period").textContent = type + " · " + n + (n === 1 ? " settled day" : " settled days") + " · " + [...new Set(results.map(d => d.record.trade_date.slice(0, 4)))].reverse().join("–");
  $("swipe").hidden = results.length <= 2;
  $("history-pages").hidden = false;
  $("more").hidden = true;
  $("standings").replaceChildren();
  const dates = results.map(({record:r}) => {
    const actual = price ? r.actual_close : r.actual_pct_change;
    return `<th scope="col"><button data-day="${r.trade_date}" aria-label="View ${dateText(r.trade_date,true)} chart">${dateText(r.trade_date)}</button>
      <small>${actual == null ? "Pending" : unit(actual)}</small></th>`;
  });
  $("columns").innerHTML = `<tr><th scope="col">Model<small>${price ? "SPY close" : "SPY return"} →</small></th>
    <th scope="col">Closest<small>Days ↑</small></th>
    <th scope="col">Mean<small><button class="crps-help" aria-describedby="crps-tip">CRPS ↓</button></small></th>
    ${dates.join("")}</tr>`;
  $("rows").innerHTML = methods.map(([id,name,file], i) => {
    const full = modelLabel(latest.predictions?.[id] || {}, name);
    const version = id === "baseline" ? "Flat" : full.startsWith(name) ? full.slice(name.length).replace(/^-/, "") : full;
    const cells = results.map(d => {
      const p = d.values[i];
      const value = p ? unit(price ? p.price : p.mu_pct) : "—";
      return `<td${id === "baseline" ? ' title="' + flatSource(d.record) + ' flat"' : ""}><span class="${d.closest[i] ? "closest" : ""}">${value}</span>
        <small><span class="${d.best[i] ? "best" : ""}">${Number.isFinite(d.scores[i]) ? d.scores[i].toFixed(4) : "—"}</span></small></td>`;
    });
    return `<tr><th scope="row"><span>${icon(file)}<span>${id === "baseline" ? name.replace(/ flat$/, "") : name}${version ? "<small>"+version+"</small>" : ""}</span></span></th>
      <td><span class="${n && wins[i] === most ? "closest" : ""}">${n ? wins[i] + "/" + n : "—"}</span></td>
      <td><span class="${n && means[i] === best ? "best" : ""}">${n ? means[i].toFixed(4) : "—"}</span></td>
      ${cells.join("")}</tr>`;
  }).join("");
  $("scroll-hint").hidden = true;
  tableViewport.scrollLeft = left;
}

function renderHistory() {
  hideDefinition();
  const price = $("unit").value === "price";
  const priceCell = (n) => Number.isFinite(n) ? `<span class="currency">$</span>${n.toFixed(2)}` : "—";
  const groups = new Map();
  for (const r of historyRows) {
    const key = lineupKey(r);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(r);
  }
  const options = Array.from(groups, ([key, records]) => {
    const latest = records[0];
    const type = { mock:"Mock", replay:"Replay", mixed:"Mixed", live:"Pre-market" }[latest.mode] || "History";
    const model = latest.predictions?.gpt?.model_id;
    const version = latest.lineup || (latest.mode === "live" ? "Flagships" : "") || modelNames.get(model) || model || dateText(latest.trade_date, true);
    const prompt = latest.prompt_version?.match(/v[0-9.]+/)?.[0];
    return new Option([type, version, prompt].filter(Boolean).join(" · "), key);
  });
  const picker = $("lineup");
  picker.replaceChildren(...options);
  picker.hidden = groups.size < 2;
  if (row && groups.has(lineupKey(row))) picker.value = lineupKey(row);
  const records = groups.get(picker.value) || [];
  const reset = historySelection !== row?.trade_date || historyLineup !== picker.value;
  historySelection = row?.trade_date;
  historyLineup = picker.value;
  const methods = catalog.filter(([id]) => id === "baseline" || records[0]?.predictions?.[id])
    .map(method => namedMethod(method, records[0]));
  const mixedSources = new Set(records.map(flatSource)).size > 1;
  if (mixedSources) methods.at(-1)[1] = "Daily source flat";
  const results = records.map(record => scoreDay(record, methods));
  const compact = compactHistory.matches && results.length > 0;
  const table = document.querySelector(".history table");
  table.classList.toggle("wide", !compact && methods.length > 5);
  table.classList.toggle("compact", compact);
  $("replay-note").hidden = results[0]?.record.premarket_source !== "historical_open_gap_proxy";
  const summary = summarize(results, methods);
  renderWinners(results, methods, reset);
  if (compact) {
    renderCompactHistory(results, methods, summary, price);
    if (reset) {
      const index = Math.max(0, records.indexOf(row));
      tableViewport.scrollLeft = index * $("columns").querySelector("th:last-child").getBoundingClientRect().width;
    }
    return;
  }
  $("history-pages").hidden = true;
  renderStandings(summary);
  $("columns").innerHTML =
    "<tr><th>Date</th><th>SPY<span class=full> close</span></th>" +
    methods.map(([,name,file]) =>
      `<th aria-label="${name}"><span>${icon(file)}<span class="model">${name}</span></span></th>`
    ).join("") + "</tr>";
  $("rows").innerHTML =
    results.slice(0, limit).map(({ record:r, values, scores, best, closest }) => {
      const actual = price ? r.actual_close : r.actual_pct_change;
      const mode = { mock: "Mock", replay: "Replay", mixed: "Mixed" }[r.mode];
      const label = dateText(r.trade_date, r.trade_date.slice(0, 4) !== days[0]?.slice(0, 4));
      const scored = scores.some(Number.isFinite);
      return (
        `<tr><td><button data-day="${r.trade_date}"${r === row ? ' aria-current="date"' : ""}>${label}</button>${mode ? "<small>" + mode + "</small>" : ""}</td>
        <td>${actual == null ? "Pending" : price ? priceCell(actual) : pct(actual)}
        ${scored ? '<div class="daily-score"><button class="crps-help" aria-describedby="crps-tip">CRPS ↓</button></div>' : ""}</td>` +
        values.map((p, j) => {
          const point = price ? priceCell(p?.price) : pct(p?.mu_pct);
          const score = Number.isFinite(scores[j]) ? scores[j].toFixed(4) : "—";
          return `<td><span ${closest[j] ? 'class="closest" title="Closest estimate"' : ""}>${point}</span>
            ${scored ? `<div class="daily-score"><span ${best[j] ? 'class="best" title="Lowest CRPS"' : ""}>${score}</span></div>` : ""}
          </td>`;
        }).join("") + "</tr>"
      );
    }).join("") || '<tr><td colspan="7">No recorded predictions yet.</td></tr>';
  $("more").hidden = results.length <= limit;
  updateTableView();
}

const tableViewport = document.querySelector(".scroll");
function updateTableView() {
  const overflow = !compactHistory.matches && tableViewport.scrollWidth > tableViewport.clientWidth + 1;
  $("scroll-hint").hidden = !overflow;
  if (overflow) {
    const dateWidth = $("columns").querySelector("th").getBoundingClientRect().width;
    tableViewport.style.setProperty("--date-width", dateWidth + "px");
  }
}

// Reserve a separate column for the forecasts so nearby estimates never overlap.
function draw() {
  const svg = $("chart");
  const w = svg.clientWidth,
    h = svg.clientHeight;
  if (!w || !h) return;
  $("tip").hidden = true;
  const small = w < 600,
    top = small ? 22 : 30,
    bottom = h - (small ? 23 : 32),
    edge = w - (small ? 54 : 74),
    left = 4;
  const models = forecasters.filter(([id]) => forecast(row, id));
  // Compact close strip. Selecting a row isolates one full-size interval.
  const shown = focused ? models.filter(([id]) => id === focused) : models;
  const overlay = span === "1D" && shown.length > 0;
  const proxy = row?.premarket_source === "historical_open_gap_proxy";
  const baseline = forecast(row, "baseline");
  const key = $("forecast-key");
  key.hidden = !overlay;
  if (overlay) {
    const kind = row.mode === "preview" ? "Prior evening" : proxy || row.mode === "replay" ? "Replay" :
      row.mode === "mock" ? "Mock" : row.mode === "mixed" ? "Mixed" : "Pre-market";
    const source = flatSource(row);
    const [id, name, , color] = shown[0];
    key.style.setProperty("--level", focused ? color : "#57687e");
    const estimate = forecast(row, id);
    const fullName = modelNames.get(estimate.model_id) || estimate.model_id || name;
    key.firstElementChild.textContent = kind + (focused
      ? " · " + fullName + " " + usd(estimate.price)
      : " close forecasts");
    key.lastElementChild.textContent = baseline && !focused
      ? source + " flat " + usd(baseline.price) : proxy || focused === "baseline" ? source : "";
  }
  // Keep the eight model icons and baseline legible on a phone.
  const lane = shown.length ? Math.min(edge - 110, Math.max(60, shown.length * (small ? 20 : 19))) : 0;
  const end = edge - lane;
  const values = points.map((p) => p[1]);
  if (quote != null) values.push(quote);
  if (span === "1D" && prior) values.push(prior);
  for (const [id] of models) {
    const p = forecast(row, id);
    values.push(p.low, p.high);
  }
  const min = Math.min(...values),
    max = Math.max(...values);
  const mid = values.length ? (min + max) / 2 : 0;
  const range = Math.max(0.5, (max - min) * 1.13);
  const y = (p) => top + (bottom - top) * (0.5 + (mid - p) / range);
  // A shaded, compressed pre-market segment leaves room for regular trading.
  const x = (v) => {
    let fraction = v / Math.max(1, points.length - 1);
    if (span === "1D") {
      const open = small ? 0.29 : 330 / (closeMinute - 240);
      fraction = v <= 570 ? open * (v - 240) / 330 :
        open + (1 - open) * (v - 570) / (closeMinute - 570);
    }
    return left + (end - left) * fraction;
  };
  const stroke =
    quote != null && quote < (span === "1D" ? prior : points[0]?.[1]) ? "#d1525c" : "#009b77";
  const line = (x1, y1, x2, y2, style = "") =>
    `<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" stroke="#e8edef" ${style}/>`;
  const label = (x, y, t, a = "middle", extra = "") =>
    `<text x="${x}" y="${y}" text-anchor="${a}" ${extra}>${t}</text>`;
  let s = `<defs><linearGradient id="wash" x2="0" y2="1"><stop stop-color="${stroke}" stop-opacity=".18"/><stop offset="1" stop-color="${stroke}" stop-opacity=".006"/></linearGradient></defs>`;
  if (span === "1D") {
    s += `<rect x="${left}" y="${top}" width="${x(570) - left}" height="${bottom - top}" fill="#f6f8fa"/>`;
    s += label((left + x(570)) / 2, small ? 14 : 16, x(570) > 72 ? "Pre-market" : "Pre");
    if (small && end > 105) s += label((x(570) + end) / 2, 14, "Regular");
    s += line(x(570), top, x(570), bottom, 'stroke-dasharray="4 4"');
    const ticks = end < 155 ? [570, closeMinute] : small
      ? [240, 570, closeMinute]
      : [240, 390, 570, ...(closeMinute === 960 ? [720, 840] : []), closeMinute];
    for (const t of ticks)
      s += label(x(t), bottom + (small ? 16 : 22), clock(t), t === 240 ? "start" : t === closeMinute ? "end" : "middle");
  } else {
    const n = Math.min(end - left < 150 ? 2 : small ? 3 : 6, points.length);
    const ticks =
      span === "5D" && !small
        ? points.filter((p, i) => p[3] !== points[i - 1]?.[3])
        : Array.from(
            { length: n },
            (_, i) => points[Math.round((i * (points.length - 1)) / Math.max(1, n - 1))],
          );
    ticks.forEach((p, i) => {
      s += label(
        x(p[0]),
        bottom + 22,
        dateText(p[3]),
        i === 0 ? "start" : i === ticks.length - 1 ? "end" : "middle",
      );
    });
  }
  if (lane) {
    s += `<rect x="${end}" y="${top}" width="${lane}" height="${bottom - top}" rx="6" fill="#f6f8fb"/>`;
    s += label(end + lane / 2, 16, lane < 56 ? "Est." : "Forecasts");
    if (!overlay) s += label(end + lane / 2, bottom + 22, clock(closeMinute) + " ET");
  }
  if (values.length) {
    const raw = range / (small ? 6 : 5),
      mag = 10 ** Math.floor(Math.log10(raw));
    const step = [1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10].find((k) => k * mag >= raw) * mag;
    for (let t = Math.ceil((mid - range / 2) / step) * step; t <= mid + range / 2; t += step) {
      if (quote != null && Math.abs(y(t) - y(quote)) < 19) continue;
      s += line(left, y(t), edge, y(t)) + label(w - 8, y(t) + 4, t.toFixed(2), "end");
    }
  }
  if (overlay) {
    // Draw constant closing estimates from the cutoff, never a synthetic price path.
    const start = x(row.mode === "preview" ? 240 : proxy ? 570 : 550);
    for (const [id, , , color] of shown) {
      const cy = y(forecast(row, id).price);
      const strong = focused || id === "baseline";
      s += `<path data-level="${id}" d="M${start} ${cy}H${end}" stroke="${color}"
        stroke-width="${strong ? 2 : 1.5}" stroke-dasharray="${strong ? "7 4" : "3 4"}"
        opacity="${strong ? 1 : 0.72}" pointer-events="none"/>`;
    }
  }
  if (points.length) {
    const path = points
      .map(([t, p], i) => (i ? "L" : "M") + x(t).toFixed(2) + " " + y(p).toFixed(2))
      .join(" ");
    const [t, p] = points.at(-1);
    s += `<path d="${path} V${bottom} H${x(points[0][0])}Z" fill="url(#wash)"/>
          <path d="${path}" stroke="${stroke}" stroke-width="2.2" fill="none" stroke-linejoin="round"/>
          <circle cx="${x(t)}" cy="${y(p)}" r="5" fill="${stroke}" stroke="white" stroke-width="2"/>`;
  } else if (!overlay) {
    s += label((left + end) / 2, top + 30, small ? "No bars available" : "No prices for this interval");
  }
  if (quote != null) {
    const cy = y(quote);
    s += `<line x1="${left}" x2="${edge}" y1="${cy}" y2="${cy}" stroke="${stroke}" stroke-opacity=".6" stroke-dasharray="4 4"/>
          <rect x="${edge + 2}" y="${cy - 11}" width="${w - edge - 6}" height="22" rx="5" fill="${stroke}"/>`;
    s += label((edge + w) / 2 - 1, cy + 4, quote.toFixed(2), "middle", 'class="tag"');
  }
  // Let taps anywhere in a model's narrow column select it, including between dashes.
  shown.forEach(([id], i) => {
    const width = lane / shown.length;
    s += `<rect data-pick="${id}" x="${end + width*i}" y="${top}" width="${width}" height="${bottom-top}" fill="transparent" cursor="pointer"/>`;
  });
  shown.forEach(([id, name, file, color], i) => {
    const p = forecast(row, id),
      cx = end + (lane * (i + 0.5)) / shown.length,
      cy = y(p.price);
    const r = Math.min(14, lane / (shown.length * 2.2)),
      a = y(p.high),
      b = y(p.low);
    if (r < 5) {
      s += `<g data-agent="${id}"><path d="M${cx} ${a}V${b}" stroke="${color}" stroke-width="2" opacity=".55"/>
        <circle cx="${cx}" cy="${cy}" r="${r}" fill="${color}"/></g>`;
      return;
    }
    s += `<g data-agent="${id}" style="cursor:pointer" opacity="${focused && id !== focused ? 0.23 : 1}">
      <title>${modelLabel(p, name)}: ${usd(p.price)} · ${usd(p.low)} – ${usd(p.high)}</title>
      <path d="M${cx} ${a}V${b}" stroke="${color}" stroke-width="${r}" opacity=".13" stroke-linecap="round"/>
      <path d="M${cx} ${a}V${b} M${cx - 5} ${a}h10 M${cx - 5} ${b}h10" stroke="${color}" stroke-width="2" stroke-linecap="round"/>
      <circle cx="${cx}" cy="${cy}" r="${r}" fill="white" stroke="${color}" stroke-width="1.5"/>
      <image href="icons/${file}.svg" x="${cx - r * 0.72}" y="${cy - r * 0.72}" width="${r * 1.44}" height="${r * 1.44}"/></g>`;
  });
  svg.innerHTML = s + '<g id="cursor" pointer-events="none"></g>';
  svg.setAttribute(
    "aria-label",
    "SPY " +
      span +
      " price chart, " +
      points.length +
      " points. " +
      (overlay ? key.innerText + ". " : "") +
      shown.length +
      " forecasts with one standard deviation ranges listed below.",
  );
  function clear() {
    $("cursor").replaceChildren();
    $("tip").hidden = true;
  }
  svg.onpointerleave = clear;
  svg.onpointermove = (e) => {
    const mouse = e.clientX - svg.getBoundingClientRect().left;
    if (lane && mouse > end && mouse < edge) {
      clear();
      const [id, name] = shown[Math.floor((mouse - end) * shown.length / lane)];
      const p = forecast(row, id);
      const tip = $("tip");
      tip.textContent = (modelNames.get(p.model_id) || p.model_id || name) + " · " + usd(p.price);
      tip.hidden = false;
      tip.style.left = Math.max(0, Math.min(w - tip.offsetWidth, mouse - tip.offsetWidth / 2)) + "px";
      tip.style.top = (y(p.price) < 55 ? y(p.price) + 14 : y(p.price) - 48) + "px";
      return;
    }
    if (!points.length || mouse < x(points[0][0]) - 4 || mouse > x(points.at(-1)[0]) + 4) return clear();
    const [t, p, time] = points.reduce((a, b) =>
      Math.abs(x(a[0]) - mouse) < Math.abs(x(b[0]) - mouse) ? a : b,
    );
    $("cursor").innerHTML =
      line(x(t), top, x(t), bottom, 'style="stroke:#83979b" stroke-dasharray="3 3"') +
      `<circle cx="${x(t)}" cy="${y(p)}" r="5" fill="${stroke}" stroke="white" stroke-width="2"/>`;
    const tip = $("tip");
    tip.hidden = false;
    tip.textContent = time + "  ·  " + usd(p);
    tip.style.left = Math.min(w - tip.offsetWidth, Math.max(0, x(t) - tip.offsetWidth / 2)) + "px";
    tip.style.top = (y(p) < 55 ? y(p) + 14 : y(p) - 48) + "px";
  };
}

const definition = $("crps-tip");
function hideDefinition() {
  definition.hidden = true;
}
function showDefinition(button) {
  definition.hidden = false;
  const rect = button.getBoundingClientRect();
  const width = definition.offsetWidth;
  const height = definition.offsetHeight;
  const left = Math.min(innerWidth - width - 12, Math.max(12, rect.left + (rect.width - width) / 2));
  const top = rect.top > height + 12 ? rect.top - height - 6 : rect.bottom + 6;
  definition.style.left = left + "px";
  definition.style.top = top + "px";
}

// The table is regenerated on each refresh, so delegate events to the section.
const historyPanel = document.querySelector(".history");
for (const event of ["pointerover", "focusin", "click"]) {
  historyPanel.addEventListener(event, (e) => {
    const button = e.target.closest(".crps-help");
    if (button) showDefinition(button);
  });
}
for (const event of ["pointerout", "focusout"]) {
  historyPanel.addEventListener(event, (e) => {
    if (e.target.closest(".crps-help") && e.pointerType !== "touch") hideDefinition();
  });
}
document.addEventListener("pointerdown", (e) => {
  if (!e.target.closest(".crps-help")) hideDefinition();
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") hideDefinition();
});
window.addEventListener("scroll", hideDefinition, true);
window.addEventListener("resize", hideDefinition);

$("windows").onclick = (e) => {
  if (e.target.tagName !== "BUTTON") return;
  span = e.target.textContent;
  render();
};
$("prev").onclick = () => selectDay(days[$("date").selectedIndex + 1]);
$("next").onclick = () => selectDay(days[$("date").selectedIndex - 1]);
$("date").onchange = () => selectDay($("date").value);
$("agents").onclick = (e) => {
  const card = e.target.closest("[data-slot]");
  if (card) toggleAgent(card.dataset.slot);
};
$("chart").onclick = (e) => {
  const id = e.target.dataset.pick || e.target.closest("[data-agent]")?.dataset.agent;
  if (id) toggleAgent(id);
};
$("winners").onclick = tableViewport.onclick = (e) => {
  const button = e.target.closest("button[data-day]");
  if (!button) return;
  selectDay(button.dataset.day, $("lineup").value);
  window.scrollTo({
    top: 0,
    behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth",
  });
};
$("more").onclick = () => {
  limit += 20;
  renderHistory();
};
$("lineup").onchange = () => {
  limit = 10;
  const key = $("lineup").value;
  const records = historyRows.filter((r) => lineupKey(r) === key);
  selectDay((records.find((r) => r.trade_date === row?.trade_date) || records[0]).trade_date, key);
};
$("unit").onchange = renderHistory;
$("refresh").onclick = refresh;
new ResizeObserver(() => {
  if ($("columns").firstChild) updateTableView();
}).observe(tableViewport);
new ResizeObserver(() => {
  if (points) draw();
}).observe($("plot"));
refresh();
setInterval(() => {
  if (!document.hidden) refresh();
}, 60000);
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) refresh();
});
