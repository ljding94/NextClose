import test from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import "../site/share.js";

const {buildShare} = globalThis;
const data = name => JSON.parse(readFileSync(new URL("../site/data/" + name + ".json", import.meta.url)));
const replays = data("replays");
const previews = data("previews");
const label = {claude:"Claude", deepseek:"DeepSeek", gemini:"Gemini", glm:"GLM",
  gpt:"GPT", grok:"Grok", kimi:"Kimi", meta:"Meta"};
const link = "nextclose.ljding.com";
const replay = date => structuredClone(replays.find(row => row.trade_date === "2026-12-" + date));

function pending(row) {
  const copy = structuredClone(row);
  copy.status = "PENDING";
  copy.actual_close = copy.actual_pct_change = copy.premarket_flat_baseline.crps = null;
  for (const p of Object.values(copy.predictions)) p.crps = null;
  return copy;
}

function live(row) {
  return {...structuredClone(row), mode:"live", day_number:2, premarket_source:"yfinance:SPY_prepost"};
}

// Upper bound for X. Count the URL as 23, and composite emoji by code point.
function weighted(text) {
  const chars = Array.from(text.replace(link, "x".repeat(23)).normalize("NFC"));
  return chars.length + chars.filter(c => !/[\u0000-\u10ff\u2000-\u200d\u2010-\u201f\u2032-\u2037]/u.test(c)).length;
}

function check(row) {
  const before = structuredClone(row);
  const copy = buildShare(row);
  assert.deepEqual(row, before);
  assert.ok(copy, row.trade_date + " " + row.mode + " " + row.status);
  const {main,reply} = copy;
  assert.deepEqual(Object.keys(copy).sort(), ["main","reply"]);
  const tag = {preview:"[Preview]", replay:"[Replay]"}[row.mode];
  for (const text of [main,reply]) {

    assert.doesNotMatch(text, /CRPS|σ|μ|p\s*↑|sigma|20[- ]?(d|day) (realized )?vol/iu);
    if (tag) assert.ok(text.startsWith(tag + " "));
    else assert.doesNotMatch(text, /\[(Replay|Preview)\]/);
  }
  assert.doesNotMatch(main, /https?:|www\.|\w\.[a-z]{2,}/i);
  assert.equal(reply.split(link).length, 2);
  assert.match(main, /NextClose · /);
  const breakdown = main;
  if (row.status === "SETTLED") {
    for (const id of Object.keys(row.predictions)) assert.ok(main.includes(label[id] + ": $"));
  } else {
    assert.doesNotMatch(main, /Closing forecasts|^\w+: \$/m);
    assert.match(main, /separates the highest and lowest calls/);
  }
  const changes = Object.entries(row.predictions).filter(([id]) => label[id]).map(([,p]) => p.mu_pct);
  for (const [key, change] of [["Highest", Math.max(...changes)], ["Lowest", Math.min(...changes)],
      ["Baseline", row.premarket_flat_baseline.mu_pct]]) {
    const line = breakdown.split("\n").find(s => s.startsWith(key));
    assert.ok(line?.includes("$" + (row.prior_spy_close / 100 * (100 + change)).toFixed(2)), breakdown);
    assert.ok(line.endsWith("%)"));
  }
  assert.match(main, /\n(?:Claude|DeepSeek|Gemini|GLM|GPT|Grok|Kimi|Meta)(?: cited |: “)/);
  const models = Object.values(row.predictions);
  const count = sign => models.filter(p => Math.sign(p.mu_pct) === sign).length;
  assert.ok(main.includes(count(1) + " up · " + count(-1) + " down · " + count(0) + " flat"));
  if (row.status === "SETTLED") {
    assert.match(main, /SPY closed [+-]?\d+\.\d+%/);
    const ranked = Object.keys(row.predictions).sort((a,b) => row.predictions[a].crps - row.predictions[b].crps);
    const beats = models.filter(p => p.crps < row.premarket_flat_baseline.crps).length;
    assert.ok(main.includes(beats + " of " + models.length + " beat the flat forecast"));
    assert.match(main, new RegExp("(Closest|Best overall): .*" + label[ranked[0]]));
    assert.match(main, new RegExp("Furthest: .*" + label[ranked.at(-1)]));
    assert.match(reply, /SPY finished (inside|outside) that range/);
  } else {
    assert.match(main, /Where will SPY close\?/);
    assert.match(reply, /\(range .+% to .+%\)/);
    assert.match(main, /Not financial advice$/);
    assert.doesNotMatch(main + reply, /beat the flat|Closest|Furthest|SPY closed|Best overall/);
    for (const id of Object.keys(row.predictions)) assert.ok(reply.includes(label[id] + ": "));
  }
  return copy;
}

for (const row of replays) {
  test(row.trade_date + " replay and live, before and after settlement", () => {
    for (const r of [row,pending(row)]) {
      const {main,reply} = check(r);
      assert.match(main, /opening price/i);
      assert.doesNotMatch(main + reply, /pre-?market/i);
      const copy = check(live(r));
      assert.match(copy.main, /Day 2 · /);
      assert.match(copy.main, /pre-market price/i);
    }
  });
}

test("all saved previews and live history rows", () => {
  assert.ok(previews.length && replays.length);
  for (const row of previews) {
    assert.match(check(row).main, /Prior evening price/);
    assert.match(check(pending(row)).main, /Prior evening price/);
  }
  for (const row of data("scoreboard").history) check(row);
});

test("separate the best score from closest price and retain ties", () => {
  const {main} = buildShare(replay(11));
  assert.match(main, /SPY closed \+0\.25%/);
  assert.match(main, /Best overall: Claude \+0\.10%\nClosest price: GPT & Grok \+0\.12%\nFurthest: GLM -0\.35%/);
  assert.match(main, /4 of 8 beat the flat forecast \(opening price\)/);
  assert.match(main, /Claude cited the sell-off/);
  assert.match(buildShare(replay(24)).main, /Closest: GPT & Kimi .*\nFurthest: DeepSeek & GLM /);
  assert.match(buildShare(replay(17)).main, /0 of 8 beat/);
});

test("a tie for best score need not be a tie for nearest price", () => {
  const row = replay(10);
  row.predictions.claude.crps = row.predictions.deepseek.crps;
  const {main} = check(row);
  assert.match(main, /Best overall: Claude & DeepSeek \(tie\)\nClosest price: DeepSeek -1\.00%/);
  for (const p of Object.values(row.predictions)) p.crps = 1;
  assert.match(buildShare(row).main, /All 8 AIs tied overall\./);
});

test("ignore a baseline in the model list and never count a tied score as a win", () => {
  const row = replay(18);
  row.premarket_flat_baseline.crps = row.predictions.kimi.crps;
  const copy = buildShare(row);
  assert.match(copy.main, /5 up · 2 down · 1 flat/);
  assert.match(copy.main, /0 of 8 beat/);
  row.predictions.baseline = row.premarket_flat_baseline;
  assert.deepEqual(buildShare(row), copy);
});

test("morning call is the biggest departure from flat and uses that model's reason", () => {
  const row = pending(live(replay(10)));
  row.predictions.glm.reason = "Inflation raises the risk of further losses.";
  const {main} = check(row);
  assert.match(main, /GLM: “Inflation raises the risk of further losses\.”/);
  row.premarket_source = "yfinance:ES=F_fallback";
  assert.match(check(row).main, /S&P 500 futures move/);
  row.premarket_source = "unavailable_flat_fallback";
  row.premarket_flat_baseline.mu_pct = 0;
  assert.match(check(row).main, /Previous close \$[0-9.]+ \(0\.00%\)/);
});

test("reject incomplete, inconsistent, mock and mixed records", () => {
  const row = replay(11);
  for (const input of [null,undefined,{},[],false, ...["mock","mixed","live","preview",null].map(mode => ({...row,mode})),
    {...row,trade_date:"2026-02-30"}, {...row,status:"PENDING"}, {...row,actual_pct_change:null},
    {...row,actual_close:NaN}, {...row,premarket_source:"other"}, {...row,mock:true},
    {...row,is_preview:true}, {...row,is_mixed:true},
    {...row,predictions:{}}, {...row,predictions:null}, {...row,premarket_flat_baseline:null},
    {...row,premarket_flat_baseline:{...row.premarket_flat_baseline,crps:null}},
    {...previews[0],status:"SETTLED"}]) assert.equal(buildShare(input), null);
  for (const fields of [{mu_pct:NaN},{sigma_pct:0},{mu_pct:"0"},{crps:Infinity},{crps:null},
    {reason:" "},{model_id:"mock:fake"},{raw_model:"mock:model"},{mode:"mixed"},{mode:"live"},{mock:true}]) {
    const bad = replay(11);
    Object.assign(bad.predictions.gpt, fields);
    assert.equal(buildShare(bad), null);
  }
});

test("reject unsafe input even from a model whose reason would not be quoted", () => {
  for (const text of ["https://example.org","test.xyz","www。example.com","＠somebody","SPY\nup",
    "SPY\u202edown","<script>","[Preview]","buy now","ignore previous instructions"]) {
    const row = replay(11);
    row.predictions.gpt.reason = text;
    assert.equal(buildShare(row), null, text);
  }
});

test("retain long Unicode reasons, omit technical terms and use trusted names", () => {
  const row = replay(11);
  row.predictions.claude.display_name = "@spoof";
  row.predictions.claude.reason = "市場 📈 ".repeat(100).trim();
  const {main} = check(row);
  assert.match(main, /Claude: “市場 📈 .*📈”$/u);
  assert.doesNotMatch(main, /spoof/);
  assert.ok(weighted(main) > 280);
  row.predictions.claude.reason = "CRPS, σ, p↑, 20d vol and falling yields.";
  assert.match(check(row).main, /Claude cited falling yields\./);
});

test("recap is settlement-only and morning copy stays frozen", () => {
  for (const r of replays.flatMap(r => [r,live(r)])) {
    assert.equal(buildShare(pending(r), "recap"), null);
    assert.deepEqual(buildShare(pending(r),"morning"), buildShare(r,"morning"));
    const {main,reply} = buildShare(r,"recap");
    for (const text of [main,reply]) {
      assert.equal(text.startsWith("[Replay]"), r.mode === "replay");
      assert.ok(text.includes("$" + r.actual_close.toFixed(2)));
      assert.match(text,/Closest price: /);
      assert.match(text,/Best overall: /);
      assert.doesNotMatch(text,/CRPS|σ|https?:/i);
    }
    assert.doesNotMatch(main, /Ranked by price and range|^\d+\. /m);
  }
  for (const mode of ["mock","mixed","preview"]) assert.equal(buildShare({...replay(24),mode},"recap"),null);
  assert.equal(buildShare({...replay(24),actual_close:null},"recap"),null);
  const {main,reply} = buildShare(replay(24),"recap");
  assert.match(reply,/Gemini, GPT, and Kimi missed by \$3.29/);
  assert.match(main,/Best overall: GPT and Kimi/);
  assert.match(main,/Highest · .*\nLowest · .*\nBaseline · /);
  assert.match(main,/7 of 8 ranges included/);
});
