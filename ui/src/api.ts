import { useEffect, useState } from "react";

export interface Run {
  id: number;
  run_ids: number[];
  label: string;
  source: string;
  flow: string | null;
  version: string | null;
}

export const metrics = {
  total_tokens: "Total tokens",
  input_tokens: "Input tokens",
  cached_tokens: "Cache read tokens",
  uncached_tokens: "Uncached input",
  cache_write_tokens: "Cache write tokens",
  output_tokens: "Output tokens",
  cost_usd: "Cost",
  cache_hit_percent: "Cache hit rate",
  quadratic_tool_tokens: "Quadratic tool tokens",
  quadratic_tool_waste_tokens: "Tool replay tokens",
  turns: "Model calls",
  re_reads: "File re-reads",
  cache_busts_count: "Cache busts",
};

export type Metric = keyof typeof metrics;
export type Metrics = Record<Metric, number | null>;

export const flameMetrics = {
  quadratic_tokens: "Quadratic Tokens",
  cost_usd: "Cost $",
  direct_tokens: "Direct Tokens",
};

export type FlameMetric = keyof typeof flameMetrics;

export interface FlameNode {
  name: string;
  quadratic_tokens: number;
  quadratic_cost_usd: number;
  direct_tokens: number;
  children: Record<string, FlameNode>;
}

export interface Session {
  id: number;
  is_sidechain: boolean;
  stages: string[];
}

export interface RunDetail extends Run {
  metrics: Metrics;
  stages: Record<string, Metrics>;
  flamegraph: FlameNode;
  sessions: Session[];
  findings: Findings;
}

export interface Turn {
  id: number;
  turn_index: number;
  input_tokens: number;
  cached_read_tokens: number;
  cache_bust_confirmed: 0 | 1;
  cache_bust_reason: string | null;
  stage: string;
}

export interface CacheDiff {
  cache_bust_reason: string | null;
  cache_bust_jsonpath: string | null;
  cache_bust_diff: string | null;
  cache_bust_wasted_tokens: number | null;
  cache_bust_cost_usd: number | null;
}

export interface Findings {
  tool_output_explosion: {
    stage: string;
    location: string;
    preview: string;
    quadratic_tokens: number;
    saved_tokens: number;
    saved_cost_usd: number;
  }[];
  file_reread: {
    target_path: string;
    stages: string[];
    count: number;
    post_compaction: boolean;
    cross_subagent: boolean;
  }[];
  thrashing_loop: {
    tool_name: string;
    stage: string;
    count: number;
    repeated_args: boolean;
  }[];
  schema_tax: {
    session_id: number;
    input_percent: number;
    unused_tools: string[];
  }[];
}

export type Statistic = "median" | "p90";
export type MetricValue = number | null | Record<Statistic, number | null>;

type ComparisonMetrics = Record<"a" | "b" | "delta", Record<Metric, MetricValue>>;

export interface Comparison extends ComparisonMetrics {
  mode: "single" | "group";
  a_run_ids: number[];
  b_run_ids: number[];
  stages: Record<string, ComparisonMetrics>;
  flamegraphs: Record<"a" | "b", FlameNode>;
}

type Resource<T> =
  | { status: "loading" }
  | { status: "ready"; data: T }
  | { status: "error"; message: string };

export function useResource<T>(path: string | null): Resource<T> {
  const [result, setResult] = useState<{ path: string; resource: Resource<T> }>();

  useEffect(() => {
    if (path === null) return;
    const controller = new AbortController();
    const update = (resource: Resource<T>) => {
      if (!controller.signal.aborted) setResult({ path, resource });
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
        update({ status: "ready", data: await response.json() as T });
      } catch (error) {
        update({ status: "error", message: String(error instanceof Error ? error.message : error) });
      }
    }

    void load(path);
    return () => controller.abort();
  }, [path]);

  return result && result.path === path ? result.resource : { status: "loading" };
}
