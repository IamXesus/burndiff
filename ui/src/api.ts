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
  preview: string;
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
  preview: string;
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
  preview: string;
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
  preview: string;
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
  | { status: "error"; message: string };

export function useResource<T>(path: string | null, revision = 0): Resource<T> {
  const [result, setResult] = useState<{ path: string; revision: number; resource: Resource<T> }>();

  useEffect(() => {
    if (path === null) return;
    const controller = new AbortController();
    const update = (resource: Resource<T>) => {
      if (!controller.signal.aborted) setResult({ path, revision, resource });
    };

    async function load(url: string) {
      try {
        const response = await fetch(url, { signal: controller.signal });
        if (!response.ok) {
          const body = await response.json().catch(() => null);
          throw new Error(
            typeof body?.detail === "string" ? body.detail : `HTTP ${response.status}`,
          );
        }
        update({ status: "ready", data: (await response.json()) as T });
      } catch (error) {
        if (!controller.signal.aborted) {
          update({
            status: "error",
            message: String(error instanceof Error ? error.message : error),
          });
        }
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
  has_runs: boolean;
  sources: string[];
  models: string[];
}

export interface Overview {
  totals: UsageSummary & { runs: number };
  timeseries: (UsageSummary & { timestamp: string })[];
  top_runs: RunSummary[];
  problem_runs: RunSummary[];
  facets: { sources: string[]; models: string[] };
  waste_summary: WasteSummary & { cost_partial: boolean; unpriced_turns: number };
}

export interface TraceNode {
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
  blocks: (TraceNode & { truncated: boolean })[];
  cache_diff: { json_path: string | null; unified_diff: string | null };
}
