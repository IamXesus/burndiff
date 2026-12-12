import type { Tree } from "./pages/OutcomesPage";

export const dimensions = ["workflow", "backend", "step", "visit", "package", "model", "effort"] as const;
export type Filters = Partial<Record<typeof dimensions[number], string>>;
export const missing = "\u2014";

export function describe(tree: Tree) {
  const attempts = tree.tasks.flatMap(task => task.attempts);
  const flows = new Set(attempts.map(item => item.workflow_id).filter(Boolean));
  const revisions = new Set(attempts.map(item => item.config_revision).filter(Boolean));
  const versions = new Set(attempts.map(item => item.workflow_version || missing));
  const mixed = flows.size > 1 || revisions.size > 1 || [...versions].filter(value => value !== missing).length > 1;
  const missingChildren = tree.issues.includes("missing_children");
  const unknown = missingChildren || !attempts.length || attempts.some(item => !item.workflow_id || !item.config_revision);
  const workflow = attempts[0]?.workflow_id;
  const revision = attempts[0]?.config_revision;
  const key = mixed ? "mixed" : unknown ? "unknown" : JSON.stringify([workflow, revision]);
  const rows = tree.tasks.flatMap(task => task.attempts.flatMap(item =>
    (item.invocations.length ? item.invocations : [null]).map(call => ({
      workflow: item.workflow_id || missing, backend: item.backend_build || missing,
      step: item.workflow_step_id || missing, visit: String(item.visit ?? missing),
      package: String(task.package ?? missing), model: call?.model || missing, effort: call?.effort || missing,
    }))));
  const profiles = rows.map(row => [row.backend, row.model, row.effort]);
  const profile = profiles.some(row => row.includes(missing)) ? null :
    JSON.stringify([workflow, [...new Set(profiles.map(row => JSON.stringify(row)))].sort()]);
  const complete = !tree.issues.includes("missing_calls") && tree.calls === tree.priced;
  const kindsKnown = !missingChildren && attempts.length > 0 && attempts.every(item => item.kind !== "unknown");
  const returns = attempts.filter(item => item.kind === "return").length;
  return { tree, key, revision, workflow, versions: [...versions], rows, profile,
    cost: complete ? tree.known_usd : null,
    returns: kindsKnown ? returns : null,
    retries: kindsKnown ? attempts.filter(item => item.kind === "retry").length : null,
    rework: !kindsKnown || !complete ? null : returns ? tree.returns.known_usd : 0,
  };
}

type Delivery = ReturnType<typeof describe>;

export function cohorts(items: Delivery[], filters: Filters, matched: boolean) {
  const selected = items.filter(item => item.rows.some(row =>
    dimensions.every(key => !filters[key] || filters[key] === row[key])));
  const shared = new Map<string, Set<string>>();
  for (const { key, profile, tree } of selected) {
    if (!profile || key === "mixed" || key === "unknown" || !["delivered", "failed"].includes(tree.state)) continue;
    if (!shared.has(profile)) shared.set(profile, new Set());
    shared.get(profile)!.add(key);
  }
  const groups = new Map<string, Delivery[]>();
  for (const item of selected) {
    if (matched && (!item.profile || (shared.get(item.profile)?.size ?? 0) < 2 ||
      item.key === "mixed" || item.key === "unknown")) continue;
    if (!groups.has(item.key)) groups.set(item.key, []);
    groups.get(item.key)!.push(item);
  }
  return new Map([...groups].sort(([left], [right]) => left < right ? -1 : left > right ? 1 : 0));
}

export function distribution(values: (number | null | undefined)[]) {
  const sorted = values.filter((value): value is number => value != null).sort((left, right) => left - right);
  const count = sorted.length;
  return { count, total: values.length,
    median: count ? (sorted[Math.floor((count - 1) / 2)] + sorted[Math.floor(count / 2)]) / 2 : null,
    p90: count >= 10 ? sorted[Math.ceil(count * .9) - 1] : null,
  };
}

export function summarize(group: Delivery[]) {
  const closed = group.filter(item => ["delivered", "failed"].includes(item.tree.state));
  const released = closed.filter(item => item.tree.state === "delivered");
  const known = closed.filter(item => item.cost != null);
  const perRelease = released.length && known.length === closed.length
    ? known.reduce((sum, item) => sum + item.cost!, 0) / released.length : null;
  const classified = closed.filter(item => item.returns != null);
  const metrics = {
    cost: distribution(released.map(item => item.cost)),
    time: distribution(released.map(item => item.tree.release_seconds)),
    elapsed: distribution(closed.map(item => item.tree.elapsed_seconds)),
    retries: distribution(closed.map(item => item.retries)),
    rework: distribution(closed.map(item => item.rework)),
  };
  const above = (value: number | null | undefined, threshold: number | null) =>
    value != null && threshold != null && value > threshold;
  const outliers = closed.filter(item =>
    (item.tree.state === "delivered" && (above(item.cost, metrics.cost.p90) || above(item.tree.release_seconds, metrics.time.p90))) ||
    above(item.tree.elapsed_seconds, metrics.elapsed.p90) || above(item.retries, metrics.retries.p90) || above(item.rework, metrics.rework.p90));
  return { ...metrics, closed: closed.length, released: released.length, priced: known.length, perRelease,
    small: closed.length < 10, classified: classified.length, outliers,
    returned: classified.filter(item => item.returns! > 0).length,
    ranked: [...group].sort((left, right) => (right.cost ?? -1) - (left.cost ?? -1)),
  };
}
