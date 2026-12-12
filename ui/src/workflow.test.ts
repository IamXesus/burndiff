import { expect, it } from "vitest";
import { cohorts, describe, distribution, summarize } from "./workflow";
import type { Tree } from "./pages/OutcomesPage";
import { revisions, verify } from "./verification";
import { simulate } from "./whatIf";

function tree(revision?: string, state = "delivered"): Tree {
  const cost = { calls: 1, priced: 1, known_usd: 3 };
  return { ...cost, root_id: revision ?? "legacy", state, issues: [], elapsed_seconds: 45,
    returns: { calls: 0, priced: 0, known_usd: null }, tasks: [{ task_id: "root", package: 2, gitlab: [],
      attempts: [{ ...cost, id: "first", kind: "retry", workflow_id: "ship", workflow_step_id: "work",
        config_revision: revision, backend_build: "42", visit: 1, configured_model: "configured",
        invocations: [{ run_id: 1, session_id: 1, turn_id: 1, usd: 3, model: "actual", effort: "high" }] }] }] };
}

it("links affected turns only to an unambiguous revision and exports no producer text", () => {
  const result = simulate([{ type: "turn", id: "turn:1", label: "secret", session_id: 1, turn_id: 1, turn_index: 0,
    total_tokens: 110, input_tokens: 100, cached_read_tokens: 0, cache_write_tokens: 0, cost_usd: 3,
    children: [{ type: "op", id: "op:1:0", label: "secret", preview: "secret", children: [], kind: "tool_result",
      direct_tokens: 70, last_seen_turn: 0, category: "results" }] }], 20, false);
  const scenario = { runIds: [1], result, cap: 20, dedupe: false };
  const sample = (id: number) => {
    const item = tree(id <= 10 ? "secret-base" : "secret-follow");
    item.root_id = `secret-${id}`;
    const visit = item.tasks[0].attempts[0];
    visit.invocations[0].run_id = id;
    visit.started_at = "2026-02-01T00:00:00Z";
    visit.ended_at = "2026-02-02T00:00:00Z";
    visit.fingerprints = { tools: (id <= 10 ? "a" : "b").repeat(64) };
    if (id > 10) {
      visit.started_at = "2026-02-03T00:00:00Z";
      visit.ended_at = "2026-02-04T00:00:00Z";
      item.known_usd = 2;
    }
    return item;
  };
  const trees = Array.from({ length: 20 }, (_, index) => sample(index + 1));
  expect(revisions([tree()], scenario)).toBeUndefined();
  expect(revisions([sample(1), sample(1)], scenario)).toBeUndefined();
  expect(revisions(trees, { ...scenario, runIds: [1, 11] })).toBeUndefined();
  const groups = revisions(trees, scenario)!;
  const after = [...groups.groups.values()][0];
  const report = verify(groups.baseline, after, scenario);
  expect(report).toMatchObject({ verdict: "met", projection: { savedTokens: 50, findings: [{ link: "#runs/1/op:1:0" }] },
    observed: { savedEstimatedUsdPerRelease: 1, followUp: { releases: 10 } } });
  expect(report.configuration).toContainEqual({ field: "tools", status: "changed" });
  expect(JSON.stringify(report)).not.toMatch(/secret|aaaaaaa|bbbbbbb|observed-model/);
  after[0].tree.state = "failed";
  expect(verify(groups.baseline, after, scenario)).toMatchObject({ verdict: "regression", regressions: ["acceptance"] });
  after[0].tree.tasks[0].attempts[0].started_at = null;
  expect(verify(groups.baseline, after.slice(0, 1), scenario)).toMatchObject({ verdict: "insufficient",
    gaps: ["small", "incomplete", "order"], regressions: ["acceptance"], observed: { savedEstimatedUsdPerRelease: null } });
});

it("keeps mixed and legacy trees separate even when a single visit matches", () => {
  const changed = tree("v1");
  const attempts = changed.tasks[0].attempts;
  attempts.push({ ...attempts[0], id: "second", visit: 2, config_revision: "v2", kind: "return",
    invocations: [{ ...attempts[0].invocations[0], model: "other" }] });
  const items = [tree("v1"), tree("v2"), changed, tree()].map(describe);
  expect([...cohorts(items, {}, false).keys()]).toEqual(['["ship","v1"]', '["ship","v2"]', "mixed", "unknown"]);
  expect([...cohorts(items, { visit: "2", model: "other" }, false).keys()]).toEqual(["mixed"]);
  expect(cohorts(items, { visit: "2", model: "actual" }, false).size).toBe(0);
  expect(cohorts(items, { model: "configured" }, false).size).toBe(0);
  expect(cohorts(items, { model: "actual", effort: "high", package: "2" }, true).size).toBe(2);
  const different = tree("v3");
  different.tasks[0].attempts[0].backend_build = "43";
  expect(cohorts([items[0], describe(different)], {}, true).size).toBe(0);
  expect(describe({ ...tree("v1"), issues: ["missing_children", "missing_calls"] })).toMatchObject({
    key: "unknown", cost: null, retries: null, returns: null,
  });
});

it("distinguishes release price from closed spend and never divides by zero", () => {
  const failed = describe(tree("v1", "failed"));
  expect(summarize([failed])).toMatchObject({ released: 0, perRelease: null, small: true });
  const delivered = tree("v1");
  delivered.tasks[0].attempts[0].kind = "return";
  delivered.returns = { calls: 1, priced: 1, known_usd: 3 };
  const group = [describe(delivered), failed, describe(tree("v1", "pending"))];
  expect(summarize(group)).toMatchObject({ closed: 2, released: 1, perRelease: 6, returned: 1,
    cost: { median: 3, p90: null }, retries: { median: .5 }, rework: { median: 1.5 }, time: { count: 0, total: 1 } });
  delivered.issues.push("missing_calls");
  expect(summarize([describe(delivered), failed])).toMatchObject({ perRelease: null, priced: 1, cost: { median: null } });
  expect(distribution([null, 10, 1, 2, 3, 4, 5, 6, 7, 8, 9])).toEqual({ median: 5.5, p90: 9, count: 10, total: 11 });
  const sample = Array.from({ length: 10 }, (_, index) => describe({ ...tree("v1"), root_id: `root-${index}`, known_usd: index }));
  expect(summarize(sample).outliers.map(item => item.tree.root_id)).toEqual(["root-9"]);
});
