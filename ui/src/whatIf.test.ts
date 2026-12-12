import { expect, it } from "vitest";
import type { TraceNode } from "./api";
import { simulate } from "./whatIf";

const read: TraceNode = {
  type: "op", id: "original", label: "a.txt", children: [], kind: "file_read",
  category: "results", direct_tokens: 40, last_seen_turn: 4,
};
function turn(index: number, children: TraceNode[] = []): TraceNode {
  return { type: "turn", id: `turn:${index}`, label: `${index}`, session_id: 1, turn_index: index,
    children, input_tokens: 100, total_tokens: 105, cached_read_tokens: 40, cache_write_tokens: 10,
    cost_usd: 0.001, input_rates: [10, 1], usage_source: "provider" };
}

it("keeps identity without rules and above the output size", () => {
  for (const limit of [null, 40, 100]) {
    const result = simulate([turn(0, [read])], limit, true);
    expect(result.forecast).toEqual({ regular: 50, cached: 40, total: 105, cost: 0.001 });
    expect(result.changes).toEqual([]);
  }
});

it("removes a repeat once and stops both reductions at compaction and session boundaries", () => {
  const repeat = { ...read, id: "again", repeat_of: read.id };
  const result = simulate([turn(1, [repeat]), turn(0, [read]), turn(2),
    { ...turn(3), is_compaction: true }, { ...turn(4), session_id: 2 }], 20, true);
  expect(result.changes.map(change => change.removed)).toEqual([20, 40]);
  expect(result.baseline).toEqual({ regular: 250, cached: 200, total: 525, cost: 0.005 });
  expect(result.forecast.total).toBe(399);
  expect(result.forecast.regular).toBe(180);
  expect(result.forecast.cached).toBe(144);
  expect(result.forecast.cost).toBeCloseTo(0.004244, 10);
});

it("excludes missing evidence, truncated turns and calls; keeps unpriced input", () => {
  const result = simulate([{ ...turn(0, [{ ...read, last_seen_turn: undefined },
    { ...read, category: "tool_call" }, { ...read, is_error: true }, read]), cost_usd: null },
    { ...turn(1), usage_source: "truncated" }, { ...turn(2), cached_read_tokens: undefined }], 0, true);
  expect(result.changes.map(change => change.op)).toEqual([read]);
  expect(result.omitted).toBe(2);
  expect(result.unknown).toBe(1);
  expect(result.forecast.regular).toBe(33);
  expect(result.forecast.cached).toBe(27);
  expect(result.baseline.cost).toBeNull();
  expect(result.forecast.cost).toBeNull();
});

it("bounds savings to reconstructed share and expires a result after its last turn", () => {
  const result = simulate([turn(0, [{ ...read, direct_tokens: 100, last_seen_turn: 0 },
    { ...read, kind: "msg", category: "messages", direct_tokens: 100 }]), turn(1)], 0, false);
  expect(result.forecast.regular).toBe(75);
  expect(result.forecast.cached).toBe(60);
});
