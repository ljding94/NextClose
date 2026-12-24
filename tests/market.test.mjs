import test from "node:test";
import assert from "node:assert/strict";
import {session, bars} from "../worker/market.mjs";

test("exchange calendar and daylight saving", () => {
  assert.deepEqual(session(new Date("2026-12-25T15:00Z")), {day:"2026-12-24", status:"Market closed"});
  assert.equal(session(new Date("2026-12-24T18:00Z")).status, "Market closed");
  assert.equal(session(new Date("2026-06-09T13:10Z")).status, "Pre-market");
  assert.equal(session(new Date("2026-06-09T13:30Z")).status, "Market open");
});
test("filter after hours on half days, preserve adjusted daily close", () => {
  const result = {meta:{symbol:"SPY"},timestamp:["17:55","18:00"].map(t=>Date.parse("2026-12-24T"+t+"Z")/1000),
    indicators:{quote:[{close:[735,736]}],adjclose:[{adjclose:[734,735]}]}};
  assert.deepEqual(bars(result,true), [["2026-12-24",775,735]]);
  assert.deepEqual(bars(result,false), [["2026-12-24",736,735]]);
});
