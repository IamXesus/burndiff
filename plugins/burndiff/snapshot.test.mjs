import assert from "node:assert/strict";
import test from "node:test";
import { profiler, snapshot } from "./snapshot.ts";

const tokens = {
  threadId: "alpha", seq: 3, type: "thread/tokenUsage/updated",
  data: { providerThreadId: "session", tokenUsage: { total: { totalTokens: 700 } } },
};
const context = {
  threadId: "alpha", seq: 4, type: "thread/contextWindowUsage/updated",
  data: { providerThreadId: "session", contextWindowUsage: {
    usedTokens: 90, modelContextWindow: 100, estimated: true, cost: { amount: 0, currency: "USD" },
  } },
};

function fixture(...rows) {
  return { async list({ threadId, types, order, limit }) {
    assert.equal(threadId, "alpha");
    assert.equal(order, "desc");
    assert.equal(limit, 1);
    assert.equal(types.length, 1);
    assert.ok([tokens.type, context.type].includes(types[0]));
    return rows.filter(row => row.type === types[0]);
  } };
}

test("duplicate cumulative events never add up; reported zero is not missing", async () => {
  const report = await snapshot(fixture(tokens, tokens, context, context), "alpha");
  assert.match(report, /Reported cost: 0 USD · 700 cumulative tokens · Estimated context: 90 \/ 100/);
  assert.match(report, /Summarize/);
});

test("foreign rows and empty responses do not leak totals or invent prices", async () => {
  const foreign = [tokens, context].map(row => ({ ...row, threadId: "beta" }));
  for (const events of [fixture(...foreign), fixture()]) {
    assert.equal(await snapshot(events, "alpha"), "Cost unavailable · Token total unavailable · Context unavailable");
  }
});

test("a provider switch discards the older session in either order", async () => {
  const other = { ...tokens, data: { ...tokens.data, providerThreadId: "previous" } };
  assert.doesNotMatch(await snapshot(fixture(other, context), "alpha"), /700/);
  assert.equal(await snapshot(fixture({ ...other, seq: 5 }, context), "alpha"),
    "Cost unavailable · 700 cumulative tokens · Context unavailable");
});

test("only deliberate numeric local IDs can change the fixed profiler link", () => {
  assert.equal(profiler("", false), "http://127.0.0.1:8788/#runs");
  assert.equal(profiler("42", false), "http://127.0.0.1:8788/#runs/42");
  assert.equal(profiler("", true), "http://127.0.0.1:8788/#compare");
  for (const value of ["alpha", "0", "1?secret", "//example.org"]) assert.throws(() => profiler(value, false));
});
