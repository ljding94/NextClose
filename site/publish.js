"use strict";

function flatSource(r) {
  if (r?.mode === "preview") return "Prior evening";
  switch (r?.premarket_source) {
    case "historical_open_gap_proxy": return "SPY open";
    case "unavailable_flat_fallback": return "Prior close";
    case "yfinance:ES=F_fallback": return "ES futures";
    case "yfinance:SPY_prepost": return "Pre-market";
    default: return "Reference";
  }
}

function namedMethod(method, record) {
  if (method[0] !== "baseline") return method;
  return ["baseline", flatSource(record) + " flat", ...method.slice(2)];
}

const evidenceCache = new Map();
async function findCommit(r) {
  const path = "predictions/" + r.trade_date + ".json";
  const repo = "ljding94/NextClose";
  const commits = await read("https://api.github.com/repos/" + repo + "/commits?path=" + path);
  const eastern = new Intl.DateTimeFormat("sv-SE", { timeZone:"America/New_York",
    year:"numeric", month:"2-digit", day:"2-digit", hour:"2-digit", minute:"2-digit", hourCycle:"h23" });
  for (const commit of commits) {
    const timestamp = eastern.format(new Date(commit.commit.committer.date));
    if (!timestamp.startsWith(r.trade_date + " ") || timestamp.slice(-5) >= "09:30") continue;
    if (!/^[a-f0-9]{40}$/.test(commit.sha)) continue;
    const file = await read("https://raw.githubusercontent.com/" + repo + "/" + commit.sha + "/" + path);
    if (file.mode !== "live" || file.trade_date !== r.trade_date || file.packet_sha256 !== r.packet_sha256) continue;
    if (!Object.entries(r.predictions).every(([id,p]) =>
      ["model_id","mu_pct","sigma_pct","reason"].every(k => file.predictions?.[id]?.[k] === p[k]))) continue;
    return { url: "https://github.com/" + repo + "/commit/" + commit.sha, timestamp };
  }
}

function showEvidence(r) {
  const box = $("evidence");
  box.replaceChildren();
  const details = $("forecast-details");
  if (details.dataset.day !== r?.trade_date) details.open = false;
  details.dataset.day = r?.trade_date || "";
  details.hidden = r?.mode !== "live" || !/^[a-f0-9]{64}$/.test(r.packet_sha256);
  if (details.hidden) return;
  const input = document.createElement("a");
  input.href = "https://github.com/ljding94/NextClose/blob/main/data/packets/" + r.trade_date + ".json";
  input.textContent = "Input SHA-256 · " + r.packet_sha256.slice(0,12);
  input.title = r.packet_sha256;
  box.append(input);
  const key = r.trade_date + r.packet_sha256;
  if (!evidenceCache.has(key)) evidenceCache.set(key, findCommit(r).catch(() => null));
  evidenceCache.get(key).then(found => {
    if (!found) { evidenceCache.delete(key); return; }
    if (!input.isConnected) return;
    const link = document.createElement("a");
    link.href = found.url;
    link.textContent = "Git commit · " + found.timestamp + " ET";
    box.append(link);
  });
}

async function copyText(value, label, status = "copy-status", manual = "manual-copy") {
  try {
    await navigator.clipboard.writeText(value);
    $(status).textContent = label + " copied.";
    $(manual).hidden = true;
  } catch {
    const box = $(manual);
    box.value = value;
    box.hidden = false;
    box.select();
    $(status).textContent = "Copy the selected text below.";
  }
}

function renderRecap(r, methods) {
  const panel = $("recap");
  const recap = buildShare(r, "recap");
  const pending = r?.mode === "live" && r.status === "PENDING";
  panel.hidden = !pending && !recap;
  const key = [r?.trade_date, r?.mode, r?.status].join("/");
  if (panel.dataset.key !== key) {
    panel.dataset.key = key;
    panel.open = Boolean(recap && (r.mode === "live" || location.hash === "#recap"));
    if (!panel.hidden && location.hash === "#recap") {
      requestAnimationFrame(() => panel.scrollIntoView({block:"start"}));
    }
    $("recap-status").textContent = "";
    $("recap-manual").hidden = true;
    $("recap-manual").value = "";
  }
  $("recap-actions").hidden = !recap;
  $("recap-main").textContent = recap?.main || "";
  $("recap-reply").textContent = recap?.reply || "";
  if (panel.hidden) return;
  $("recap-date").textContent = dateText(r.trade_date,true) + " · " + (pending ? "Awaiting settlement" : r.mode === "live" ? "Results ready" : r.mode);
  $("recap-wait").hidden = !pending;
  if (!recap) return;
  $("recap-copy-reply").onclick = () => copyText(recap.reply, "Reply", "recap-status", "recap-manual");
  $("recap-copy-main").onclick = () => copyText(recap.main, "Post", "recap-status", "recap-manual");
  $("recap-download").onclick = () => downloadForecast(r, methods);
}

function renderPublication(r, methods) {
  const notice = $("run-notice");
  notice.hidden = r?.mode !== "replay";
  showEvidence(r);
  renderRecap(r, methods);
  const share = $("share");
  const text = typeof buildShare === "function" && r && buildShare(r, "morning");
  share.hidden = !text;
  if (share.dataset.day !== r?.trade_date || $("post").textContent !== (text?.main || "")) {
    $("copy-status").textContent = "";
    $("manual-copy").hidden = true;
    share.open = false;
  }
  if (!text) return;
  share.dataset.day = r.trade_date;
  $("share-date").textContent = dateText(r.trade_date,true) + " · " + r.mode;
  $("post").textContent = text.main;
  $("copy-main").onclick = () => copyText(text.main, "Post");
  $("copy-reply").onclick = () => copyText(text.reply, "Self-reply");
  $("download").onclick = () => downloadForecast(r, methods);
}

function downloadForecast(r, methods) {
  const canvas = document.createElement("canvas");
  canvas.width = 1440;
  canvas.height = 900;
  const c = canvas.getContext("2d");
  const ink = "#11243d";
  function label(value, x, y, size, color=ink, align="left") {
    c.fillStyle = color;
    c.font = "700 " + size + "px Manrope, sans-serif";
    c.textAlign = align;
    c.fillText(value, x, y);
  }
  c.fillStyle = "white";
  c.fillRect(0,0,1440,900);
  c.fillStyle = ink;
  c.fillRect(0,0,1440,125);
  label("NextClose",48,56,39,"#54edc2");
  label("SPY closing forecasts  ·  " + dateText(r.trade_date,true),48,99,26,"white");
  label(r.mode.toUpperCase(),1390,53,28,"white","right");
  const actual = r.status === "SETTLED" && Number.isFinite(r.actual_close) ? r.actual_close : null;
  label(actual == null ? "Awaiting close" : "SPY closed at " + usd(actual),1390,99,27,"white","right");
  const rows = methods.map(([id,name,,color]) => ({name,color,p:forecast(r,id)})).filter(a => a.p);
  const bounds = rows.flatMap(({p}) => [p.low,p.high]);
  if (actual != null) bounds.push(actual);
  const low = Math.min(...bounds), high = Math.max(...bounds);
  const x = price => 660 + 700*(price-low)/(high-low || 1);
  label("Model",48,174,22);
  label("Forecast",425,174,22,ink,"right");
  label("Change",570,174,22,ink,"right");
  label("Predicted range  ·  ±1 standard deviation",660,174,22);
  rows.forEach(({name,color,p},i) => {
    const y = 226 + i*65;
    c.fillStyle = i%2 ? "white" : "#f3f7fb";
    c.fillRect(0,y-32,1440,64);
    label(modelNames.get(p.model_id) || name,48,y+9,25);
    label(usd(p.price),425,y+9,25,ink,"right");
    label(pct(p.mu_pct),570,y+9,23,ink,"right");
    c.fillStyle = color;
    c.fillRect(x(p.low),y-3,x(p.high)-x(p.low),6);
    for (const v of [p.low,p.high]) c.fillRect(x(v)-2,y-12,4,24);
    c.beginPath();
    c.arc(x(p.price),y,11,0,2*Math.PI);
    c.fill();
  });
  if (actual != null) {
    c.strokeStyle = ink;
    c.lineWidth = 3;
    c.setLineDash([6,5]);
    c.beginPath(); c.moveTo(x(actual),194); c.lineTo(x(actual),194+rows.length*65); c.stroke();
  }
  label(usd(low),660,815,21);
  label(usd(high),1360,815,21,ink,"right");
  label(r.mode === "replay" ? "Historical replay using the 9:30 AM ET open. Excluded from live standings." :
    r.mode === "preview" ? "Prior evening preview. Excluded from live standings." : "Shared inputs at 9:10 AM ET.",48,865,22);
  label("nextclose.ljding.com",1390,865,22,ink,"right");
  const a = document.createElement("a");
  a.download = "NextClose-" + r.trade_date + "-" + r.mode + ".png";
  a.href = canvas.toDataURL("image/png");
  a.click();
}
