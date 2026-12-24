import calendar from "./calendar.json" with { type: "json" };

const eastern = new Intl.DateTimeFormat("sv-SE", {
  timeZone: "America/New_York", year: "numeric", month: "2-digit",
  day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23"
});
function exchangeTime(date) {
  const [day, time] = eastern.format(date).split(" ");
  return [day, Number(time.slice(0, 2)) * 60 + Number(time.slice(3))];
}
const close = day => calendar.halfDays.includes(day) ? 780 : 960;

export function session(date) {
  const [today, minute] = exchangeTime(date);
  let day = today;
  while ((day === today && minute < 240) || [0, 6].includes(new Date(day).getUTCDay()) ||
         calendar.holidays.includes(day)) {
    day = new Date(Date.parse(day) - 86400000).toISOString().slice(0, 10);
  }
  const status = day !== today || minute >= close(day) ? "Market closed" :
    minute < 570 ? "Pre-market" : "Market open";
  return { day, status };
}

export function bars(result, intraday) {
  if (result.meta.symbol !== "SPY") throw Error("Unexpected symbol");
  const prices = result.indicators.quote[0].close;
  const adjusted = result.indicators.adjclose?.[0]?.adjclose;
  const rows = new Map();
  result.timestamp.forEach((seconds, i) => {
    const price = prices[i];
    if (!Number.isFinite(price) || price <= 0) return;
    const [day, minute] = exchangeTime(seconds * 1000);
    const p = +price.toFixed(4);
    if (intraday) {
      if (minute >= 240 && minute < close(day)) rows.set(day + ":" + minute, [day, minute, p]);
    } else {
      const adj = adjusted?.[i];
      rows.set(day, [day, p, Number.isFinite(adj) && adj > 0 ? +adj.toFixed(4) : p]);
    }
  });
  if (!rows.size) throw Error("No prices");
  return [...rows.values()];
}

async function load(intraday) {
  const params = intraday ? "range=1mo&interval=5m&includePrePost=true" :
    "range=2y&interval=1d&includePrePost=false";
  const res = await fetch("https://query1.finance.yahoo.com/v8/finance/chart/SPY?" + params, {
    headers: { "User-Agent": "Mozilla/5.0", Accept: "application/json" },
    signal: AbortSignal.timeout(6500)
  });
  if (!res.ok) throw Error("SPY upstream HTTP " + res.status);
  return bars((await res.json()).chart.result[0], intraday);
}

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    if (url.pathname === "/api/replays")
      return env.ASSETS.fetch(new URL("/data/replays.json", url).href);
    if (url.pathname !== "/api/market") return env.ASSETS.fetch(request);
    if (request.method !== "GET") return new Response(null, { status: 405 });
    const key = new Request(new URL("/api/market", url));
    const cache = caches.default;
    const hit = await cache.match(key);
    if (hit) return hit;
    try {
      const [intraday, daily] = await Promise.all([load(true), load(false)]);
      const current = session(new Date());
      const response = Response.json({
        ...current, intraday, daily, halfDays: calendar.halfDays, stale: []
      }, { headers: { "Cache-Control": "public, max-age=55" } });
      ctx.waitUntil(cache.put(key, response.clone()));
      return response;
    } catch (error) {
      console.error(error.message);
      return Response.json({ error: "Market data unavailable" }, { status: 503 });
    }
  }
};
