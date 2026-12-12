import type { Tree } from "./pages/OutcomesPage";
import type { simulate } from "./whatIf";
import { describe, summarize } from "./workflow";

export type Scenario = { runIds: number[]; cap: number | null; dedupe: boolean; result: ReturnType<typeof simulate> };
type Delivery = ReturnType<typeof describe>;
const visits = (item: Delivery) => item.tree.tasks.flatMap(task => task.attempts);
const calls = (item: Delivery) => visits(item).flatMap(visit => visit.invocations);

export function revisions(trees: Tree[], { runIds, result }: Scenario) {
  if (!Array.isArray(runIds) || !runIds.length || !runIds.every(Number.isSafeInteger)) return;
  const ids = new Set(runIds);
  const items = trees.map(describe);
  const linked = items.filter(item => calls(item).some(call => ids.has(call.run_id)));
  const source = linked[0];
  if (linked.length !== 1 || ["mixed", "unknown"].includes(source.key)) return;
  const turns = new Set(calls(source).filter(call => ids.has(call.run_id)).map(call => call.turn_id));
  if (turns.size !== result.included + result.omitted || !result.changes.length ||
      result.changes.some(({ turn }) => turn.turn_id == null || !turns.has(turn.turn_id))) return;
  const groups = new Map<string, Delivery[]>();
  for (const item of items) {
    if (item.workflow !== source.workflow || ["mixed", "unknown"].includes(item.key)) continue;
    if (!groups.has(item.key)) groups.set(item.key, []);
    groups.get(item.key)!.push(item);
  }
  const baseline = groups.get(source.key)!;
  groups.delete(source.key);
  return { baseline, groups };
}

function measure(group: Delivery[]) {
  const stats = summarize(group);
  const runs = new Set(group.flatMap(item => calls(item).map(call => call.run_id)).filter(Number.isSafeInteger));
  return {
    roots: group.length, closed: stats.closed, releases: stats.released, priced: stats.priced,
    classified: stats.classified, returned: stats.returned, usdPerRelease: stats.perRelease,
    acceptance: stats.closed ? stats.released / stats.closed : null,
    returnRate: stats.classified ? stats.returned / stats.classified : null,
    links: [...runs].map(id => `#runs/${id}`),
  };
}

export function verify(before: Delivery[], after: Delivery[], { runIds, cap, dedupe, result }: Scenario) {
  const runId = runIds[0];
  const baseline = measure(before), followUp = measure(after);
  const all = [...before, ...after];
  const gaps: string[] = [], regressions: string[] = [];
  if (baseline.closed < 10 || followUp.closed < 10) gaps.push("small");
  if (all.some(item => item.tree.issues.length || !item.tree.calls || !["delivered", "failed"].includes(item.tree.state) || item.returns == null) ||
      baseline.usdPerRelease == null || followUp.usdPerRelease == null || result.omitted) gaps.push("incomplete");
  if (!before[0].profile || all.some(item => item.profile !== before[0].profile)) gaps.push("profile");
  const end = before.flatMap(visits).reduce((max, visit) => Math.max(max, Date.parse(visit.ended_at ?? "")), -Infinity);
  if (!Number.isFinite(end) || after.flatMap(visits).some(visit => !(Date.parse(visit.started_at ?? "") >= end))) gaps.push("order");
  if (baseline.acceptance != null && followUp.acceptance != null && followUp.acceptance < baseline.acceptance) regressions.push("acceptance");
  if (baseline.returnRate != null && followUp.returnRate != null && followUp.returnRate > baseline.returnRate) regressions.push("returns");
  const saved = baseline.usdPerRelease == null || followUp.usdPerRelease == null ? null : baseline.usdPerRelease - followUp.usdPerRelease;
  if (saved != null && saved < 0) regressions.push("cost");
  const attempts = all.flatMap(visits);
  const split = before.flatMap(visits).length;
  const configuration = ["instructions", "skills", "tools", "delegation"].map(field => {
    const values = attempts.map(visit => visit.fingerprints?.[field]);
    const status = values.some(value => !value) ? "unknown" :
      new Set(values.slice(0, split)).size > 1 || new Set(values.slice(split)).size > 1 ? "mixed" :
      values[0] === values[split] ? "same" : "changed";
    return { field, status };
  });
  return {
    schema: "burndiff.verification.v1", configuration, distinctRevisions: true,
    criteria: { minClosedPerRevision: 10, acceptance: "not lower", returnRate: "not higher", usdPerRelease: "lower",
      conditions: "complete closed trees, same observed build/model/effort profile, follow-up after baseline" },
    projection: { run: `#runs/${runId}`, cap, dedupe, baseline: result.baseline, forecast: result.forecast,
      omitted: result.omitted, included: result.included, savedTokens: result.baseline.total - result.forecast.total,
      assumptions: "Live successful results; exact repeats before caps; proportional regular/cached input; writes, output and price tier fixed. Application not verified.",
      findings: result.changes.map(({ turn, op, removed, repeat }) => ({
        kind: repeat ? "repeated_read" : "oversized_result", removed, directTokens: op.direct_tokens,
        link: /^op:\d+:\d+$/.test(op.id) ? `#runs/${runId}/${op.id}` : `#runs/${runId}/turn:${turn.turn_id}`,
      })),
    },
    observed: { baseline, followUp, savedEstimatedUsdPerRelease: saved }, gaps, regressions,
    verdict: gaps.length ? "insufficient" : regressions.length ? "regression" : saved! > 0 ? "met" : "unchanged",
  };
}
