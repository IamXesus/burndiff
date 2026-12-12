import { useEffect, useState } from "react";

export interface Run {
  id: number;
  run_ids: number[];
  label: string;
  source: string;
  flow: string | null;
  version: string | null;
}

export interface Metrics {
  total_tokens: number;
  input_tokens: number;
  cached_tokens: number;
  uncached_tokens: number;
  cache_write_tokens: number;
  output_tokens: number;
  cost_usd: number | null;
  cache_hit_percent: number;
  quadratic_tool_tokens: number;
  quadratic_tool_waste_tokens: number;
  turns: number;
  re_reads: number;
  cache_busts_count: number;
  cache_bust_wasted_tokens?: number;
  cache_bust_cost_usd?: number | null;
}

export type Metric = keyof Metrics;

export interface FlameNode {
  name: string;
  quadratic_tokens: number;
  quadratic_cost_usd: number;
  direct_tokens: number;
  cost_known?: boolean;
  children: Record<string, FlameNode>;
}

export interface BudgetBreakdown {
  cached_tokens: number;
  uncached_non_bust_tokens: number;
  output_tokens: number;
  bust_budget_tokens: number;
  bust_budget_cost_usd: number | null;
}

export interface Culprit {
  stage: string;
  category: string;
  name: string;
  direct_tokens: number;
  turns_alive: number;
  quadratic_tokens: number;
  quadratic_cost_usd: number | null;
  run_percent: number;
  tags: string[];
}

export interface WasteSummary {
  tokens: number;
  cost_usd: number | null;
}

export interface Session {
  id: number;
  is_sidechain: boolean;
  stages: string[];
}

export interface ToolOutputExplosionFinding {
  stage: string;
  location: string;
  category?: string;
  preview?: string;
  quadratic_tokens: number;
  saved_tokens: number;
  saved_cost_usd: number | null;
  direct_tokens?: number;
  turns?: number;
  first_seen_turn?: number;
  last_seen_turn?: number;
  session_percent?: number;
  run_percent?: number;
}

export interface FileRereadFinding {
  target_path: string;
  count: number;
  post_compaction: boolean;
  cross_subagent: boolean;
  saved_tokens: number;
  saved_cost_usd: number | null;
  stage: string;
  stages: string[];
  turns: number;
  preview?: string;
  category: string;
}

export interface ThrashingLoopFinding {
  tool_name: string;
  count: number;
  repeated_args: boolean;
  saved_tokens: number;
  saved_cost_usd: number | null;
  stage: string;
  stages: string[];
  turns: number;
  preview?: string;
  category: string;
}

export interface SchemaTaxFinding {
  session_id: number;
  input_percent: number;
  unused_tools: string[];
  saved_tokens: number;
  saved_cost_usd: number | null;
  stage: string;
  stages: string[];
  turns: number;
  preview?: string;
  category: string;
}

export interface Findings {
  tool_output_explosion: ToolOutputExplosionFinding[];
  file_reread: FileRereadFinding[];
  thrashing_loop: ThrashingLoopFinding[];
  schema_tax: SchemaTaxFinding[];
}

export interface RunDetail extends Run {
  metrics: Metrics;
  stages: Record<string, Metrics>;
  flamegraph: FlameNode;
  findings: Findings;
  culprits: Culprit[];
  waste_summary: WasteSummary;
  budget_breakdown: BudgetBreakdown;
  sessions: Session[];
}

export interface TimelineTurn {
  id: number;
  session_id: number;
  is_sidechain: number | boolean;
  turn_index: number;
  run_turn_number: number;
  stage: string;
  timestamp: string | null;
  provider: string;
  model: string | null;
  input_tokens: number;
  cached_read_tokens: number;
  cache_write_tokens: number;
  uncached_tokens: number;
  output_tokens: number;
  bust_budget_tokens: number;
  cost_usd: number | null;
  cache_bust_cost_usd: number | null;
  latency_ms: number | null;
  cache_bust_confirmed: 0 | 1;
  cache_bust_reason: string | null;
  cache_bust_wasted_tokens: number | null;
  is_compaction: number | boolean;
  usage_source: string;
}

export interface RunTimelineResponse {
  run_id: number;
  turns: TimelineTurn[];
}

export interface TurnCacheDiff {
  id: number;
  session_id: number;
  is_sidechain?: number | boolean;
  turn_index: number;
  stage: string;
  timestamp: string | null;
  provider?: string;
  model: string | null;
  input_tokens: number;
  cached_read_tokens: number;
  cache_write_tokens: number;
  uncached_tokens: number;
  output_tokens: number;
  bust_budget_tokens?: number;
  cost_usd: number | null;
  latency_ms: number | null;
  usage_source?: string;
  cache_bust_confirmed: 0 | 1;
  cache_bust_reason: string | null;
  cache_bust_jsonpath: string | null;
  cache_bust_diff: string | null;
  cache_bust_wasted_tokens: number | null;
  cache_bust_cost_usd: number | null;
}

export type Statistic = "median" | "p90";
export type MetricValue = number | null | Record<Statistic, number | null>;

export interface ComparisonMetrics {
  a: Record<string, MetricValue>;
  b: Record<string, MetricValue>;
  delta: Record<string, MetricValue>;
}

export interface TopDriver {
  path: [string, string, string];
  stage: string;
  category: string;
  name: string;
  direct_tokens: number;
  quadratic_tokens: number;
  quadratic_cost_usd: number | null;
}

export interface Comparison extends ComparisonMetrics {
  flow: string | null;
  mode: "single" | "group";
  a_ref: string;
  b_ref: string;
  a_run_ids: number[];
  b_run_ids: number[];
  stages: Record<string, ComparisonMetrics>;
  flamegraphs: Record<"a" | "b", FlameNode>;
  top_drivers: TopDriver[];
}

export type Resource<T> =
  | { status: "loading" }
  | { status: "ready"; data: T }
  | { status: "error"; reason: "network" | "format" | number; retry: () => void };

function validRead(url: string, value: unknown): boolean {
  const path = url.split("?")[0];
  const list = Array.isArray;
  const record = (item: unknown): item is Record<string, unknown> =>
    typeof item === "object" && item !== null && !list(item);
  const node = (item: TraceNode): boolean => typeof item?.id === "string" && typeof item.label === "string" &&
    list(item.children) && item.children.every(node);
  const runs = (items: unknown) => list(items) && items.every(run => typeof run?.label === "string" && list(run.run_ids));
  if (path === "/api/runs") return runs(value);
  if (!record(value)) return false;
  if (path === "/api/outcomes") return record(value.connection) && typeof value.connection.sidecar === "string" &&
    typeof value.connection.producer === "string" && value.connection.direct === false && record(value.closed) && record(value.pending) && record(value.unknown) &&
    record(value.unlinked) && list(value.trees) && value.trees.every(tree => list(tree?.issues) && record(tree.returns) &&
      list(tree.tasks) && tree.tasks.every((task: unknown) => record(task) && list(task.gitlab) && list(task.attempts) &&
        task.attempts.every(visit => list(visit?.invocations))));
  const problems = (items: unknown) => list(items) && items.every(item =>
    Number.isInteger(item?.run_id) && Number.isInteger(item.turn_id) && Number.isInteger(item.session_id) &&
    Number.isInteger(item.number) && typeof item.target === "string" && /^(turn:\d+|op:\d+:\d+)$/.test(item.target) &&
    ["tool", "command", "provider", "cache", "estimate"].includes(item.kind) &&
    (item.code == null || Number.isInteger(item.code)) && (item.tool == null || typeof item.tool === "string"));
  if (value.problems !== undefined && !problems(value.problems)) return false;
  if (value.problem_groups !== undefined && (!list(value.problem_groups) || !value.problem_groups.every(group =>
    Number.isSafeInteger(group?.events) && Number.isSafeInteger(group.runs) && group.events >= group.runs &&
    group.runs > 0 && problems(group.examples) && group.examples.length > 0))) return false;
  if (path === "/api/meta") return typeof value.has_runs === "boolean" && list(value.sources) && list(value.models);
  if (path === "/api/overview") return record(value.totals) && typeof value.totals.runs === "number" &&
    list(value.timeseries) && value.timeseries.every(record) && runs(value.top_runs) && runs(value.problem_runs) && record(value.waste_summary);
  if (path.endsWith("/trace")) return node(value.root as TraceNode) && record(value.findings) &&
    record(value.flamegraph) && record(value.waste_summary);
  if (path.endsWith("/detail")) return record(value.overview) && list(value.blocks) && value.blocks.every(record) &&
    record(value.cache_diff) && (value.cache_diff.unified_diff == null || typeof value.cache_diff.unified_diff === "string");
  if (path.endsWith("/timeline")) return list(value.turns);
  if (path === "/api/compare") return record(value.a) && record(value.b) && record(value.delta) && record(value.flamegraphs) && list(value.top_drivers);
  return typeof value.id === "number";
}

export function useResource<T>(path: string | null): Resource<T> {
  const [revision, retry] = useState(0);
  const [result, setResult] = useState<{ path: string; revision: number; resource: Resource<T> }>();

  useEffect(() => {
    if (path === null) return;
    const controller = new AbortController();
    const update = (resource: Resource<T>) => {
      if (!controller.signal.aborted) setResult({ path, revision, resource });
    };

    async function load(url: string) {
      const fail = (reason: "network" | "format" | number) => update({ status: "error", reason,
        retry: () => retry(value => value + 1) });
      try {
        const response = await fetch(url, { signal: controller.signal });
        if (!response.ok) return fail(response.status);
        const data = await response.json();
        if (!validRead(url, data)) return fail("format");
        update({ status: "ready", data });
      } catch (error) {
        fail(error instanceof SyntaxError ? "format" : "network");
      }
    }

    void load(path);
    return () => controller.abort();
  }, [path, revision]);

  return result && result.path === path && result.revision === revision ? result.resource : { status: "loading" };
}

export interface Filters {
  source: string;
  model: string;
  period: "24h" | "7d" | "30d" | "all";
  hideNoise: boolean;
}

export function filterQuery(filters: Filters, search = ""): string {
  const params = new URLSearchParams({
    period: filters.period,
    hide_noise: String(filters.hideNoise),
  });
  if (filters.source) params.set("source", filters.source);
  if (filters.model) params.set("model", filters.model);
  if (search.trim()) params.set("q", search.trim());
  return params.toString();
}

export interface UsageSummary extends Omit<BudgetBreakdown, "bust_budget_cost_usd"> {
  cost_usd: number | null;
  cost_partial: boolean;
  unpriced_turns: number;
  turns: number;
  sessions_count: number;
  total_tokens: number;
  cache_hit_percent: number;
  cache_busts_count: number;
  cache_bust_wasted_tokens: number;
}

export interface RunSummary extends Run, UsageSummary {
  sources: string[];
  models: string[];
  stages: string[];
  run_kind: string | null;
  kandev_task_id: string | null;
  is_single_turn: boolean;
  started_at: string | null;
  last_turn_at: string | null;
  waste_tokens?: number;
}

export interface DashboardMeta {
  local?: boolean;
  has_runs: boolean;
  sources: string[];
  models: string[];
}

export interface Problem {
  kind: "tool" | "command" | "provider" | "cache" | "estimate";
  run_id: number;
  session_id: number;
  turn_id: number;
  number: number;
  target: string;
  code?: number | null;
  tool?: string | null;
  tokens?: number | null;
  reason?: string | null;
}

export type ProblemGroup = { events: number; runs: number; examples: Problem[] };

export interface Overview {
  problem_groups?: ProblemGroup[];
  problems?: Problem[];
  totals: UsageSummary & { runs: number };
  timeseries: (UsageSummary & { timestamp: string })[];
  top_runs: RunSummary[];
  problem_runs: RunSummary[];
  facets: { sources: string[]; models: string[] };
  waste_summary: WasteSummary & { cost_partial: boolean; unpriced_turns: number };
}

export interface TraceNode {
  repeat_of?: string | null;
  cached_read_tokens?: number;
  cache_write_tokens?: number;
  usage_source?: string;
  input_rates?: [number, number] | null;
  session_id?: number;
  turn_index?: number;
  input_tokens?: number;
  category?: "instructions" | "skills" | "messages" | "results" | "tool_call" | "tool_schema" | "thinking" | "image" | "other";
  last_seen_turn?: number;
  id: string;
  type: "task" | "stage" | "session" | "turn" | "op";
  label: string;
  children: TraceNode[];
  source?: string;
  model?: string | null;
  stage?: string;
  kind?: string;
  preview?: string;
  context_id?: string | null;
  timestamp?: string | null;
  duration_ms?: number | null;
  offset_ms?: number;
  turn_id?: number;
  total_tokens?: number;
  direct_tokens?: number | null;
  turns?: number;
  cost_usd?: number | null;
  cost_partial?: boolean;
  cache_bust?: boolean;
  waste?: boolean;
  is_error?: boolean;
  is_compaction?: boolean;
  from_exec?: boolean;
}

export interface Trace extends Run {
  problems?: Problem[];
  sources: string[];
  root: TraceNode;
  flamegraph: FlameNode;
  findings: Findings;
  culprits: Culprit[];
  waste_summary: Overview["waste_summary"];
}

export interface TurnDetail {
  overview: Omit<TurnCacheDiff, "cache_bust_jsonpath" | "cache_bust_diff"> & {
    source: string;
    context_id: string | null;
  };
  blocks: TraceNode[];
  cache_diff: { json_path: string | null; unified_diff: string | null };
}
