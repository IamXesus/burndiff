import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";
import { App } from "./App";
import type { Comparison, Metrics, Overview, RunDetail, RunSummary, TimelineTurn, Trace, TraceNode, TurnCacheDiff } from "./api";

const baseMetrics: Metrics = {
  total_tokens: 28650,
  input_tokens: 28300,
  cached_tokens: 8000,
  uncached_tokens: 12300,
  cache_write_tokens: 8000,
  output_tokens: 350,
  cost_usd: 0.05635,
  cache_hit_percent: 28.26855,
  quadratic_tool_tokens: 14000,
  quadratic_tool_waste_tokens: 0,
  turns: 4,
  re_reads: 0,
  cache_busts_count: 1,
  cache_bust_wasted_tokens: 8000,
  cache_bust_cost_usd: 0.0216,
};

const baseRun: RunDetail = {
  id: 1,
  run_ids: [1],
  label: "v1",
  version: "v1",
  source: "demo",
  flow: "kandev-mvp",
  metrics: baseMetrics,
  stages: {
    plan: { ...baseMetrics, total_tokens: 14160, turns: 1, cache_busts_count: 0 },
    review: { ...baseMetrics, total_tokens: 14490, turns: 3, cache_busts_count: 1 },
  },
  flamegraph: {
    name: "v1",
    quadratic_tokens: 14500,
    quadratic_cost_usd: 0.05,
    direct_tokens: 14500,
    cost_known: true,
    children: {
      plan: {
        name: "plan",
        quadratic_tokens: 14000,
        quadratic_cost_usd: 0.048,
        direct_tokens: 14000,
        cost_known: true,
        children: {
          file_read: {
            name: "file_read",
            quadratic_tokens: 14000,
            quadratic_cost_usd: 0.048,
            direct_tokens: 14000,
            cost_known: true,
            children: {},
          },
        },
      },
      review: {
        name: "review",
        quadratic_tokens: 500,
        quadratic_cost_usd: 0.002,
        direct_tokens: 500,
        cost_known: true,
        children: {
          msg: {
            name: "msg",
            quadratic_tokens: 500,
            quadratic_cost_usd: 0.002,
            direct_tokens: 500,
            cost_known: true,
            children: {
              system: {
                name: "system",
                quadratic_tokens: 300,
                quadratic_cost_usd: 0.0012,
                direct_tokens: 300,
                cost_known: true,
                children: {},
              },
              user: {
                name: "user",
                quadratic_tokens: 200,
                quadratic_cost_usd: 0.0008,
                direct_tokens: 200,
                cost_known: true,
                children: {},
              },
            },
          },
        },
      },
    },
  },
  findings: {
    tool_output_explosion: [
      {
        stage: "plan",
        location: "config/example.toml",
        category: "file_read",
        preview: "[server]\nport = 8080",
        quadratic_tokens: 14000,
        saved_tokens: 11000,
        saved_cost_usd: 0.036,
        direct_tokens: 14000,
        turns: 1,
        run_percent: 96.5,
      },
    ],
    file_reread: [],
    thrashing_loop: [],
    schema_tax: [],
  },
  culprits: [
    {
      stage: "plan",
      category: "file_read",
      name: "config/example.toml",
      direct_tokens: 14000,
      turns_alive: 1,
      quadratic_tokens: 14000,
      quadratic_cost_usd: 0.048,
      run_percent: 96.55,
      tags: ["tool_output_explosion"],
    },
  ],
  waste_summary: { tokens: 11000, cost_usd: 0.036 },
  budget_breakdown: {
    cached_tokens: 8000,
    uncached_non_bust_tokens: 12300,
    output_tokens: 350,
    bust_budget_tokens: 8000,
    bust_budget_cost_usd: 0.0216,
  },
  sessions: [
    { id: 1, is_sidechain: false, stages: ["plan"] },
    { id: 3, is_sidechain: false, stages: ["review"] },
    { id: 4, is_sidechain: false, stages: ["review"] },
  ],
};

function makeTurn(overrides: Partial<TimelineTurn> & { id: number }): TimelineTurn {
  return {
    session_id: 1,
    is_sidechain: 0,
    turn_index: 0,
    run_turn_number: 1,
    stage: "plan",
    timestamp: "2026-01-01T00:00:00+00:00",
    provider: "anthropic",
    model: "claude-sonnet-4",
    input_tokens: 14000,
    cached_read_tokens: 0,
    cache_write_tokens: 8000,
    uncached_tokens: 6000,
    output_tokens: 160,
    bust_budget_tokens: 0,
    cost_usd: 0.0504,
    cache_bust_cost_usd: null,
    latency_ms: null,
    cache_bust_confirmed: 0,
    cache_bust_reason: null,
    cache_bust_wasted_tokens: null,
    is_compaction: 0,
    usage_source: "provider",
    ...overrides,
  };
}

function makeDiff(
  turn: TimelineTurn,
  extra: Partial<TurnCacheDiff> = {},
): TurnCacheDiff {
  return {
    id: turn.id,
    session_id: turn.session_id,
    turn_index: turn.turn_index,
    stage: turn.stage,
    timestamp: turn.timestamp,
    model: turn.model,
    input_tokens: turn.input_tokens,
    cached_read_tokens: turn.cached_read_tokens,
    cache_write_tokens: turn.cache_write_tokens,
    uncached_tokens: turn.uncached_tokens,
    output_tokens: turn.output_tokens,
    cost_usd: turn.cost_usd,
    latency_ms: turn.latency_ms,
    cache_bust_confirmed: turn.cache_bust_confirmed,
    cache_bust_reason: turn.cache_bust_reason,
    cache_bust_jsonpath: null,
    cache_bust_diff: null,
    cache_bust_wasted_tokens: turn.cache_bust_wasted_tokens,
    cache_bust_cost_usd: turn.cache_bust_cost_usd,
    ...extra,
  };
}

function mockApi(routes: Record<string, unknown>) {
  const summaries = (routes["/api/runs"] ?? []) as RunSummary[];
  const responses = {
    "/api/meta": {
      has_runs: summaries.length > 0,
      sources: [...new Set(summaries.flatMap((run) => run.sources ?? [run.source]))].sort(),
      models: [...new Set(summaries.flatMap((run) => run.models ?? []))].sort(),
    },
    ...routes,
  } as Record<string, unknown>;
  const request = vi.fn(async (path: string) => {
    if (!(path in responses)) {
      return Response.json({ detail: `Missing test route: ${path}` }, { status: 404 });
    }
    return Response.json(responses[path]);
  });
  vi.stubGlobal("fetch", request);
  return request;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  window.localStorage.clear();
  window.location.hash = "";
  document.documentElement.setAttribute("data-theme", "dark");
  document.documentElement.setAttribute("lang", "en");
});

test("shows local capture instructions for an empty database", async () => {
  const api = mockApi({ "/api/meta": { has_runs: false, sources: [], models: [] } });
  render(<App />);
  expect(
    (await screen.findByRole("heading", { name: "No runs yet" })).textContent,
  ).toBe("No runs yet");
  for (const command of ["demo", "import", "proxy"]) {
    expect(screen.getByText(`burndiff ${command}`).tagName).toBe("CODE");
  }
  expect(api.mock.calls.map(([url]) => url)).not.toContain("/api/runs");
});

test("loads overview metadata and defers the run list until compare opens", async () => {
  const run = listed();
  const api = mockApi({
    "/api/meta": { has_runs: true, sources: ["demo"], models: ["gpt-5.2"] },
    [`/api/overview?${FILTERS}`]: toOverview(run),
    "/api/runs": [run],
  });
  render(<App />);
  await waitFor(() => expect(api.mock.calls.map(([url]) => url)).toContain(`/api/overview?${FILTERS}`));
  expect(api.mock.calls.map(([url]) => url)).toContain("/api/meta");
  expect(api.mock.calls.map(([url]) => url)).not.toContain("/api/runs");

  await userEvent.click(screen.getByRole("link", { name: "Compare" }));
  await waitFor(() => expect(api.mock.calls.map(([url]) => url)).toContain("/api/runs"));
});

test("shows grouped evidence without timers, advice or unavailable deliveries", async () => {
  const run = listed();
  const initial = toOverview(run);
  initial.problem_groups = [{ events: 3, runs: 1, examples: [
    { kind: "command", code: 127, run_id: 1, session_id: 2, turn_id: 3, number: 2, target: "op:3:0" },
  ] }];
  localStorage.setItem("burndiff-experiment-v1", JSON.stringify({ start: 0, events: 1, turns: 2,
    filters: { source: "", model: "", hideNoise: true, period: "all" }, signal: { kind: "command", code: 127 } }));
  const api = mockApi({ "/api/runs": [run], [`/api/overview?${FILTERS}`]: initial });
  render(<App />);
  expect((await screen.findByRole("link", { name: /Run #1/ })).getAttribute("href")).toBe("#runs/1/op:3:0");
  expect(screen.getByText(/events: 3/).textContent).toContain("Observed");
  expect(document.body.textContent).not.toMatch(/experiment|suggested change|deliveries|shipped task/i);
  expect(api.mock.calls.map(([url]) => url).sort()).toEqual(["/api/meta", `/api/overview?${FILTERS}`]);
});

test("toggles Dark/Light theme and EN/RU language and persists to localStorage", async () => {
  mockApi({ "/api/runs": [] });
  const user = userEvent.setup();
  render(<App />);
  await screen.findByRole("heading", { name: "No runs yet" });

  expect(document.documentElement.getAttribute("data-theme")).toBe("dark");
  expect(document.documentElement.getAttribute("lang")).toBe("en");

  await user.click(screen.getByRole("button", { name: "Switch to light theme" }));
  expect(document.documentElement.getAttribute("data-theme")).toBe("light");
  expect(window.localStorage.getItem("burndiff-theme")).toBe("light");

  await user.click(screen.getByRole("button", { name: "Switch language" }));
  expect(document.documentElement.getAttribute("lang")).toBe("ru");
  expect(window.localStorage.getItem("burndiff-lang")).toBe("ru");
  expect(screen.getByRole("heading", { name: "Прогонов пока нет" })).toBeTruthy();

  await user.click(screen.getByRole("button", { name: "Переключить на тёмную тему" }));
  expect(document.documentElement.getAttribute("data-theme")).toBe("dark");
  expect(window.localStorage.getItem("burndiff-theme")).toBe("dark");
});

function toOverview(run: RunSummary): Overview {
  return {
    totals: { ...run, runs: 1 },
    timeseries: [{ ...run, timestamp: "2026-01-01T00:00:00Z" }],
    top_runs: [run],
    problem_runs: [run],
    facets: { sources: run.sources, models: run.models },
    waste_summary: { tokens: 11000, cost_usd: 0.036, cost_partial: false, unpriced_turns: 0 },
  };
}

function listed(run: RunDetail = baseRun): RunSummary {
  return {
    ...run,
    ...run.metrics,
    ...run.budget_breakdown,
    models: ["claude-sonnet-4"], stages: Object.keys(run.stages), sources: [run.source],
    cache_bust_wasted_tokens: run.metrics.cache_bust_wasted_tokens ?? 0,
    sessions_count: run.sessions.length, unpriced_turns: 0, cost_partial: false,
    run_kind: "tagged", kandev_task_id: null, is_single_turn: false,
    started_at: "2026-01-01T00:00:00Z", last_turn_at: "2026-01-01T04:00:00Z",
  };
}

function traceOf(run: RunDetail, turns: TimelineTurn[]): Trace {
  const groups = new Map<number, TraceNode[]>();
  for (const turn of turns) {
    const node: TraceNode = {
      id: `turn:${turn.id}`, type: "turn", turn_id: turn.id, label: String(turn.turn_index + 1),
      model: turn.model, cache_bust: turn.cache_bust_confirmed === 1,
      total_tokens: turn.input_tokens + turn.output_tokens, cost_usd: turn.cost_usd,
      offset_ms: turn.run_turn_number * 100, duration_ms: 50, children: [],
    };
    const nodes = groups.get(turn.session_id) ?? [];
    groups.set(turn.session_id, [...nodes, node]);
  }
  return {
    ...run, sources: [run.source],
    waste_summary: { ...run.waste_summary, cost_partial: false, unpriced_turns: 0 },
    root: { id: `run:${run.id}`, label: run.label, type: "task", turns: turns.length,
      duration_ms: 800, children: [{
        id: "stage:review", type: "stage", label: "review", children:
          [...groups].map(([id, children]) => ({ id: `session:${id}`, type: "session", label: String(id), children })),
      }] },
  };
}

const FILTERS = "period=all&hide_noise=true";

test.each([
  ["network", "No network response"], ["http", "HTTP 503"], ["invalid", "Unexpected response format"],
  ["shape", "Unexpected response format"],
])("redacts %s failures and retries only the overview GET", async (kind, expected) => {
  const user = userEvent.setup();
  const path = `/api/overview?${FILTERS}`;
  const calls: string[] = [];
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    calls.push(`${init?.method ?? "GET"} ${url}`);
    if (url === "/api/meta") return Response.json({ has_runs: true, sources: [], models: [] });
    if (calls.filter(call => call === `GET ${path}`).length > 1) return Response.json(toOverview(listed()));
    if (kind === "network") throw new Error("private-network");
    if (kind === "invalid") return new Response("private-parse");
    return Response.json({ detail: "private-response" }, { status: kind === "http" ? 503 : 200 });
  });
  render(<App />);
  const alert = await screen.findByRole("alert");
  expect(alert.textContent).toContain(expected);
  expect(document.body.textContent).not.toContain("private-");
  await user.click(within(alert).getByRole("button", { name: "Retry read" }));
  await screen.findByRole("heading", { name: "Top runs" });
  expect(calls.sort()).toEqual(["GET /api/meta", `GET ${path}`, `GET ${path}`]);
});

test("links a failed operation to its turn and separates skills across compaction", async () => {
  const user = userEvent.setup();
  const first = makeTurn({ id: 21, turn_index: 0 });
  const second = makeTurn({ id: 22, turn_index: 1 });
  const trace = traceOf(baseRun, [first, second]);
  const turns = trace.root.children[0].children[0].children;
  Object.assign(turns[0], { session_id: 3, turn_index: 0, input_tokens: 100, children: [
    { type: "op", id: "op:21:0", turn_id: 21, label: "Read", kind: "file_read", category: "skills",
      direct_tokens: 17, last_seen_turn: 0, preview: "private-skill", children: [] },
  ] });
  Object.assign(turns[1], { session_id: 3, turn_index: 1, input_tokens: 40, is_compaction: true, children: [
    { type: "op", id: "op:22:0", turn_id: 22, label: "exec_command", kind: "tool_result", category: "results",
      direct_tokens: 10, last_seen_turn: 1, is_error: true, preview: "private-output", children: [] },
  ] });
  trace.problems = [{ kind: "command", run_id: 1, turn_id: 22, session_id: 3, number: 2, target: "op:22:0", code: 7 }];
  const operation = { ...turns[1].children[0], event: "tool_result", tool: "exec_command", exit_code: 7 };
  const previewPath = "/api/runs/1/evidence?target=op:22:0&limit=1&preview=true";
  const before = { id: 21, number: 1, input_tokens: 100, source: "reconstruction", usage_source: "provider" };
  const after = { ...before, id: 22, number: 2, input_tokens: 40 };
  const context = { compactions: [after], cache: { read: 0, write: 0, previous_read: null, previous_write: null, confirmed: false, lost: null, reason: null, section: null } };
  const skill = { category: "skills", first: 1, last: 1, target: "op:21:0", direct_tokens: 17, repeat_tokens: 0, tool: "Read", change: "added", can_cap: true };
  const api = mockApi({ "/api/runs": [listed()], [`/api/overview?${FILTERS}`]: { ...toOverview(listed()), problems: trace.problems },
    "/api/runs/1/context?turn_id=21": { ...before, ...context, previous: null, blocks: [skill] },
    "/api/runs/1/context?turn_id=22": { ...after, ...context, previous: before, blocks: [
      { ...skill, change: "removed" }, { ...skill, category: "results", first: 2, last: 2, target: "op:22:0", direct_tokens: 10, can_cap: false },
    ] },
    "/api/runs/1/summary": listed(),
    "/api/runs/1/evidence?target=op:22:0": { total: 2, offset: 0, limit: 30, turns: turns.map(turn => ({ ...turn, children: [] })),
      target: "op:22:0", operations: { total: 1, offset: 0, limit: 30, items: [operation] } },
    [previewPath]: { total: 2, offset: 1, limit: 1, turns: [{ ...turns[1], children: [] }],
      target: "op:22:0", operations: { total: 1, offset: 0, limit: 1, items: [{ ...operation, preview: "[REDACTED] output" }] } },
    "/api/runs/1/trace": trace, "/api/turns/22/detail?previews=false": { overview: makeDiff(second), blocks: [], cache_diff: {} },
    "/api/turns/21/detail?previews=false": { overview: makeDiff(first), blocks: [], cache_diff: {} } });
  render(<App />);
  await user.click(await screen.findByRole("link", { name: /Session 3 · Turn 2/ }));
  await waitFor(() => expect(document.activeElement?.getAttribute("data-trace-entry")).toBe("op:22:0"));
  expect(document.body.textContent).not.toContain("private-");
  expect(api.mock.calls.map(([url]) => url)).not.toContain("/api/runs/1/trace");
  expect(api.mock.calls.map(([url]) => url)).not.toContain(previewPath);
  expect(screen.getByText("Exit code: 7")).toBeTruthy();
  expect(screen.getByText("Failed. Reason unknown.")).toBeTruthy();
  await user.click(screen.getByRole("button", { name: /Context X-Ray/ }));
  await screen.findByText("Skills · 0");
  expect(screen.getByText("Input change").nextElementSibling?.textContent).toBe("-60");
  expect(api.mock.calls.map(([url]) => url)).not.toContain("/api/runs/1/trace");
  expect(api.mock.calls.map(([url]) => url)).not.toContain(previewPath);
  await user.keyboard("{Escape}");
  const show = screen.getByRole("button", { name: /Show content/ });
  await user.click(show);
  await screen.findByText("[REDACTED] output");
  await user.keyboard("{Escape}");
  expect(document.activeElement).toBe(show);
  expect(screen.queryByText("[REDACTED] output")).toBeNull();
  await user.click(screen.getByRole("button", { name: "Open full trace" }));
  await user.click(await screen.findByRole("button", { name: "Context X-Ray" }));
  await screen.findByText("Skills · 0");
  expect(screen.queryByText("Skills · 17")).toBeNull();
  expect(screen.getByText("Unattributed").nextElementSibling?.textContent).toBe("30");
  await user.selectOptions(screen.getByRole("combobox", { name: "Turn" }), "turn:21");
  expect(await screen.findByText("Skills · 17")).toBeTruthy();
  expect(api.mock.calls.map(([url]) => url)).not.toContain("/api/turns/21/detail?previews=false");
  expect(screen.getByText("Unattributed").nextElementSibling?.textContent).toBe("83");
  expect(document.body.textContent).not.toContain("private-");
});

test("retries only the failed evidence page and never falls back to full trace", async () => {
  window.location.hash = "#runs/1";
  const user = userEvent.setup();
  const path = "/api/runs/1/evidence?offset=0";
  const calls: string[] = [];
  vi.stubGlobal("fetch", async (url: string) => {
    calls.push(url);
    if (url === "/api/meta") return Response.json({ has_runs: true, sources: [], models: [] });
    if (url === "/api/runs/1/summary") return Response.json(listed());
    if (url === path && calls.filter(call => call === path).length === 1) return new Response("private", { status: 503 });
    return Response.json({ total: 31, offset: url === path ? 0 : 30, limit: 30, target: null, operations: null,
      turns: [{ id: "turn:31", type: "turn", label: "31", children: [] }] });
  });
  render(<App />);
  const alert = await screen.findByRole("alert");
  expect(alert.textContent).toContain("503");
  expect(document.body.textContent).not.toContain("private");
  await user.click(within(alert).getByRole("button", { name: "Retry read" }));
  await user.click(await screen.findByRole("link", { name: /Next/ }));
  await screen.findByRole("link", { name: /Previous/ });
  expect(calls.sort()).toEqual(["/api/meta", "/api/runs/1/summary", path, path, "/api/runs/1/evidence?offset=30"].sort());
});

test("breaks tokens into four non-overlapping buckets and opens a run from Overview", async () => {
  const run = { ...listed(), total_tokens: 14160, cached_tokens: 0, uncached_non_bust_tokens: 6000,
    bust_budget_tokens: 8000, output_tokens: 160, cost_partial: true };
  const turn = makeTurn({ id: 1, cost_usd: 0 });
  mockApi({
    "/api/runs": [run],
    [`/api/overview?${FILTERS}`]: toOverview(run),
    "/api/runs/1/trace": traceOf(baseRun, [turn]),
    "/api/turns/1/detail?previews=false": { overview: makeDiff(turn), blocks: [], cache_diff: {} },
  });
  const user = userEvent.setup();
  render(<App />);
  const chart = (await screen.findByRole("heading", { name: "Token breakdown" })).closest("section")!;
  expect(within(chart).getByTitle("6,000").textContent).toContain("42%");
  expect(within(chart).getByTitle("8,000").textContent).toContain("56%");
  expect(within(chart).getByTitle("160").textContent).toContain("1%");
  expect(within(chart).getByTitle("14,160")).toBeTruthy();
  expect(document.body.textContent).not.toContain("$NaN");
  expect(screen.getByText("Partial")).toBeTruthy();
  await user.click(screen.getByRole("link", { name: "v1" }));
  expect(window.location.hash).toBe("#runs/1");
  await user.click(await screen.findByRole("button", { name: "Open full trace" }));
  const inspector = await screen.findByRole("complementary", { name: "Inspector" });
  expect(within(inspector).getByText("$0.00")).toBeTruthy();
});

test("resolves legacy #profiler and inspects overlapping turn indices by global ID", async () => {
  const first = makeTurn({ id: 11, session_id: 3, cost_usd: 0 });
  const confirmed = makeTurn({ id: 12, session_id: 3, turn_index: 1, cache_bust_confirmed: 1,
    cache_bust_reason: "cached_content_changed", cache_bust_wasted_tokens: 8000 });
  const drift = makeTurn({ id: 16, session_id: 4, turn_index: 1, cost_usd: null,
    cache_bust_reason: "prefix_drift_unconfirmed" });
  window.location.hash = "#profiler";
  const background = { ...listed(), id: 2, run_kind: "background" as const };
  const api = mockApi({
    "/api/runs": [background, listed()],
    "/api/runs/1/trace": traceOf(baseRun, [first, confirmed, drift]),
    "/api/turns/11/detail?previews=false": { overview: makeDiff(first), blocks: [], cache_diff: {} },
    "/api/turns/12/detail?previews=false": { overview: makeDiff(confirmed), blocks: [],
      cache_diff: { json_path: "$.cachedContent", unified_diff: "-demo-a\n+demo-b" } },
    "/api/turns/16/detail?previews=false": { overview: makeDiff(drift), blocks: [],
      cache_diff: { json_path: "$.system[0]", unified_diff: "-example\n+revised example" } },
  });
  const user = userEvent.setup();
  render(<App />);
  await user.click(await screen.findByRole("button", { name: "Open full trace" }));
  const waterfall = await screen.findByRole("region", { name: "Trace Waterfall" });
  expect(waterfall.querySelectorAll(".trace-row.turn .badge.amber")).toHaveLength(1);
  const knownButton = waterfall.querySelector<HTMLButtonElement>('[data-trace-entry="turn:12"]')!;
  const driftButton = waterfall.querySelector<HTMLButtonElement>('[data-trace-entry="turn:16"]')!;
  await user.click(knownButton);
  let inspector = screen.getByRole("complementary", { name: "Inspector" });
  await user.click(within(inspector).getByRole("button", { name: "Cache Diff" }));
  expect(await within(inspector).findByText("$.cachedContent")).toBeTruthy();
  expect(within(inspector).getByText("Cache bust")).toBeTruthy();
  expect(within(inspector).getByText("cachedContent resource changed")).toBeTruthy();
  expect(within(inspector).getByText("+demo-b")).toBeTruthy();

  await user.keyboard("{Escape}");
  expect(screen.getByText("Select a turn to inspect its payload.")).toBeTruthy();
  expect(document.activeElement).toBe(knownButton);
  await user.keyboard("{ArrowDown}");
  await user.click(driftButton);
  inspector = screen.getByRole("complementary", { name: "Inspector" });
  await user.click(within(inspector).getByRole("button", { name: "Cache Diff" }));
  expect(await within(inspector).findByText("$.system[0]")).toBeTruthy();
  expect(within(inspector).getByText("unconfirmed prefix drift")).toBeTruthy();
  expect(within(inspector).queryByText("Cache bust")).toBeNull();
  expect(within(inspector).getByText("+revised example")).toBeTruthy();
  await user.click(within(inspector).getByRole("button", { name: "Overview" }));
  expect(within(inspector).getByText("Total spend").nextElementSibling?.textContent).toBe("—");
  expect(api.mock.calls.map(([url]) => url)).toEqual(expect.arrayContaining([
    "/api/turns/12/detail?previews=false", "/api/turns/16/detail?previews=false",
  ]));
});

test("hides background and single-turn runs from Compare until the filter is cleared", async () => {
  const foreground = listed();
  const background = { ...foreground, id: 2, run_ids: [2], label: "Qwen background",
    run_kind: "background" as const };
  const single = { ...foreground, id: 3, run_ids: [3], label: "Single turn", is_single_turn: true };
  window.location.hash = "#compare";
  mockApi({ "/api/runs": [foreground, background, single] });
  const user = userEvent.setup();
  render(<App />);
  await screen.findByText("At least two runs are required to compare.");
  await user.click(screen.getByRole("checkbox", { name: "Hide background and single-turn runs" }));
  const baseline = await screen.findByLabelText<HTMLSelectElement>("Baseline");
  expect(Array.from(baseline.options, (option) => option.value)).toEqual(["1", "2", "3"]);
});

test("renders Compare view for improvement, regression, and group mode (Median/p90)", async () => {
  const run2 = { ...baseRun, id: 2, run_ids: [2], label: "v2", version: "v2" };
  const cmpImproved: Comparison = {
    flow: "kandev-mvp",
    mode: "group",
    a_ref: "v1",
    b_ref: "v2",
    a_run_ids: [1],
    b_run_ids: [2],
    a: {
      total_tokens: { median: 200000, p90: 220000 },
      cost_usd: { median: 0.52, p90: 0.58 },
      cache_hit_percent: { median: 8.1, p90: 10.0 },
      cache_busts_count: { median: 10, p90: 12 },
      turns: { median: 16, p90: 16 },
      cached_tokens: { median: 16000, p90: 18000 },
      uncached_tokens: { median: 100000, p90: 110000 },
      cache_write_tokens: { median: 80000, p90: 88000 },
      output_tokens: { median: 4000, p90: 4000 },
      re_reads: { median: 1, p90: 2 },
    },
    b: {
      total_tokens: { median: 50000, p90: 60000 },
      cost_usd: { median: 0.08, p90: 0.1 },
      cache_hit_percent: { median: 71.1, p90: 75.0 },
      cache_busts_count: { median: 0, p90: 0 },
      turns: { median: 16, p90: 16 },
      cached_tokens: { median: 36000, p90: 40000 },
      uncached_tokens: { median: 6000, p90: 10000 },
      cache_write_tokens: { median: 6400, p90: 8000 },
      output_tokens: { median: 1600, p90: 2000 },
      re_reads: { median: 0, p90: 0 },
    },
    delta: {
      total_tokens: { median: -150000, p90: -160000 },
      cost_usd: { median: -0.44, p90: -0.48 },
      cache_hit_percent: { median: 63.0, p90: 65.0 },
      cache_busts_count: { median: -10, p90: -12 },
      turns: { median: 0, p90: 0 },
      cached_tokens: { median: 20000, p90: 22000 },
      uncached_tokens: { median: -94000, p90: -100000 },
      cache_write_tokens: { median: -73600, p90: -80000 },
      output_tokens: { median: -2400, p90: -2000 },
      re_reads: { median: -1, p90: -2 },
    },
    stages: {
      plan: {
        a: { total_tokens: { median: 120000, p90: 130000 } },
        b: { total_tokens: { median: 30000, p90: 36000 } },
        delta: { total_tokens: { median: -90000, p90: -94000 } },
      },
    },
    flamegraphs: {
      a: baseRun.flamegraph,
      b: {
        ...baseRun.flamegraph,
        name: "v2",
        quadratic_tokens: 7250,
        children: {
          plan: {
            ...baseRun.flamegraph.children.plan,
            quadratic_tokens: 7250,
          },
        },
      },
    },
    top_drivers: [
      {
        path: ["plan", "file_read", "config/example.toml"],
        stage: "plan",
        category: "file_read",
        name: "config/example.toml",
        direct_tokens: -14000,
        quadratic_tokens: -84000,
        quadratic_cost_usd: -0.28,
      },
    ],
  };

  const cmpRegressed: Comparison = {
    ...cmpImproved,
    mode: "single",
    a_ref: "v2",
    b_ref: "v1",
    a: {
      total_tokens: 50000,
      cost_usd: 0.08,
      cache_hit_percent: 71.1,
      cache_busts_count: 0,
      turns: 16,
      cached_tokens: 36000,
      uncached_tokens: 6000,
      cache_write_tokens: 6400,
      output_tokens: 1600,
      re_reads: 0,
    },
    b: {
      total_tokens: 200000,
      cost_usd: 0.52,
      cache_hit_percent: 8.1,
      cache_busts_count: 10,
      turns: 16,
      cached_tokens: 16000,
      uncached_tokens: 100000,
      cache_write_tokens: 80000,
      output_tokens: 4000,
      re_reads: 1,
    },
    delta: {
      total_tokens: 150000,
      cost_usd: 0.44,
      cache_hit_percent: -63.0,
      cache_busts_count: 10,
      turns: 0,
      cached_tokens: -20000,
      uncached_tokens: 94000,
      cache_write_tokens: 73600,
      output_tokens: 2400,
      re_reads: 1,
    },
    stages: {
      plan: {
        a: { total_tokens: 30000 },
        b: { total_tokens: 120000 },
        delta: { total_tokens: 90000 },
      },
    },
    flamegraphs: {
      a: cmpImproved.flamegraphs.b,
      b: cmpImproved.flamegraphs.a,
    },
    top_drivers: [
      {
        path: ["plan", "file_read", "config/example.toml"],
        stage: "plan",
        category: "file_read",
        name: "config/example.toml",
        direct_tokens: 14000,
        quadratic_tokens: 84000,
        quadratic_cost_usd: 0.28,
      },
    ],
  };

  window.location.hash = "#compare";
  mockApi({
    "/api/runs": [baseRun, run2],
    "/api/compare?a=v1&b=v2&flow=kandev-mvp": cmpImproved,
    "/api/compare?a=v2&b=v1&flow=kandev-mvp": cmpRegressed,
  });

  const user = userEvent.setup();
  render(<App />);

  expect(await screen.findByText(/Yes, changes helped/)).toBeTruthy();
  expect(screen.getByText("eliminated completely")).toBeTruthy();
  expect(screen.getByText(/Avg cost \/ turn/)).toBeTruthy();

  // Same-scale flamegraphs: baseline 100%, candidate 50% (7250 / 14500)
  const outers = document.querySelectorAll(".flame-outer");
  expect(outers).toHaveLength(2);
  expect(outers[0].getAttribute("data-outer-pct")).toBe("100.00");
  expect(outers[1].getAttribute("data-outer-pct")).toBe("50.00");

  // Group mode Median/p90 toggle updates TL;DR, Verdict tile, and Metrics table
  await user.click(screen.getByRole("button", { name: "p90" }));
  expect(screen.getAllByText(/−160k/).length).toBeGreaterThanOrEqual(3);

  // Switch to regression (v2 -> v1): candidate B > A
  await user.selectOptions(screen.getByLabelText("Baseline"), "v2");
  await user.selectOptions(screen.getByLabelText("Candidate"), "v1");
  expect(await screen.findByText(/Regression detected/)).toBeTruthy();
  const outersReg = document.querySelectorAll(".flame-outer");
  expect(outersReg[0].getAttribute("data-outer-pct")).toBe("50.00");
  expect(outersReg[1].getAttribute("data-outer-pct")).toBe("100.00");
});

test("searches and sorts runs and sends sidebar filters to the API", async () => {
  const a = listed();
  const b = { ...a, id: 2, label: "Review alpha", total_tokens: 200 };
  window.location.hash = "#runs";
  const api = mockApi({
    "/api/runs": [a, b],
    [`/api/runs?${FILTERS}`]: [a, b],
    [`/api/runs?${FILTERS}&q=Review`]: [b],
    [`/api/runs?period=all&hide_noise=false&q=Review`]: [b],
  });
  const user = userEvent.setup();
  render(<App />);
  await screen.findByRole("link", { name: "Review alpha" });
  const sort = screen.getByRole("button", { name: "Run" });
  await user.click(sort);
  expect(sort.closest("th")?.getAttribute("aria-sort")).toBe("ascending");
  expect(screen.getAllByRole("row")[1].textContent).toContain("Review alpha");
  await user.type(screen.getByRole("searchbox"), "Review");
  await waitFor(() => expect(screen.queryByRole("link", { name: "v1" })).toBeNull());
  await screen.findByRole("link", { name: "Review alpha" });
  const noise = screen.getByRole("checkbox", { name: "Hide background and single-turn runs" });
  expect((noise as HTMLInputElement).checked).toBe(true);
  await user.click(noise);
  expect(api.mock.calls.map(([url]) => url)).toContain("/api/runs?period=all&hide_noise=false&q=Review");
});

test("R-001/R-002/R-006: respects workflow scope, avoids numeric version collisions, handles zero & mixed verdicts and group labels", async () => {
  const runs = [
    { ...baseRun, id: 1, run_ids: [1], flow: "kandev-mvp", version: "v1", label: "v1" },
    { ...baseRun, id: 2, run_ids: [2], flow: "kandev-mvp", version: "v2", label: "v2" },
    { ...baseRun, id: 3, run_ids: [3], flow: "experiments", version: "v1", label: "exp-a" },
    { ...baseRun, id: 4, run_ids: [4], flow: "experiments", version: "v1", label: "exp-b" },
    { ...baseRun, id: 5, run_ids: [5], flow: "experiments", version: "v2", label: "exp-c" },
    { ...baseRun, id: 6, run_ids: [6], flow: "solo", version: "v1", label: "only-one" },
    { ...baseRun, id: 7, run_ids: [7], flow: "numeric", version: "8", label: "num-a" },
    { ...baseRun, id: 8, run_ids: [8], flow: "numeric", version: "stable", label: "num-b" },
  ];

  const makeCmp = (overrides: Partial<Comparison>): Comparison => ({
    flow: "kandev-mvp",
    mode: "single",
    a_ref: "v1",
    b_ref: "v1",
    a_run_ids: [1],
    b_run_ids: [1],
    a: {
      total_tokens: 1000,
      cost_usd: 0.003,
      cache_hit_percent: 50,
      cache_busts_count: 0,
      turns: 2,
      cached_tokens: 500,
      uncached_tokens: 400,
      cache_write_tokens: 0,
      output_tokens: 100,
      re_reads: 0,
    },
    b: {
      total_tokens: 1000,
      cost_usd: 0.003,
      cache_hit_percent: 50,
      cache_busts_count: 0,
      turns: 2,
      cached_tokens: 500,
      uncached_tokens: 400,
      cache_write_tokens: 0,
      output_tokens: 100,
      re_reads: 0,
    },
    delta: {
      total_tokens: 0,
      cost_usd: 0,
      cache_hit_percent: 0,
      cache_busts_count: 0,
      turns: 0,
      cached_tokens: 0,
      uncached_tokens: 0,
      cache_write_tokens: 0,
      output_tokens: 0,
      re_reads: 0,
    },
    stages: {
      plan: {
        a: { total_tokens: 1000 },
        b: { total_tokens: 1000 },
        delta: { total_tokens: 0 },
      },
    },
    flamegraphs: { a: baseRun.flamegraph, b: baseRun.flamegraph },
    top_drivers: [],
    ...overrides,
  });

  const mixedCmp = makeCmp({
    flow: "numeric",
    a_ref: "7",
    b_ref: "8",
    a_run_ids: [7],
    b_run_ids: [8],
    b: {
      total_tokens: 500,
      cost_usd: 0.0195,
      cache_hit_percent: 50,
      cache_busts_count: 0,
      turns: 2,
      cached_tokens: 250,
      uncached_tokens: 200,
      cache_write_tokens: 0,
      output_tokens: 50,
      re_reads: 0,
    },
    delta: {
      total_tokens: -500,
      cost_usd: 0.0165,
      cache_hit_percent: 0,
      cache_busts_count: 0,
      turns: 0,
      cached_tokens: -250,
      uncached_tokens: -200,
      cache_write_tokens: 0,
      output_tokens: -50,
      re_reads: 0,
    },
  });

  const expGroupCmp = makeCmp({
    flow: "experiments",
    mode: "group",
    a_ref: "v1",
    b_ref: "v2",
    a_run_ids: [3, 4],
    b_run_ids: [5],
  });

  const expSingleRunsCmp = makeCmp({
    flow: "experiments",
    mode: "single",
    a_ref: "3",
    b_ref: "4",
    a_run_ids: [3],
    b_run_ids: [4],
  });

  window.location.hash = "#compare";
  const api = mockApi({
    "/api/runs": runs,
    "/api/compare?a=v1&b=v2&flow=kandev-mvp": makeCmp({ a_ref: "v1", b_ref: "v2" }),
    "/api/compare?a=v1&b=v1&flow=kandev-mvp": makeCmp({ a_ref: "v1", b_ref: "v1" }),
    "/api/compare?a=v1&b=v2&flow=experiments": expGroupCmp,
    "/api/compare?a=3&b=4&flow=experiments": expSingleRunsCmp,
    "/api/compare?a=7&b=8&flow=numeric": mixedCmp,
  });

  const user = userEvent.setup();
  render(<App />);

  // R-002: zero delta (v1 -> v1) is neutral, NOT improvement
  await screen.findByLabelText("Baseline");
  await user.selectOptions(screen.getByLabelText("Candidate"), "v1");
  const neutralBanner = await screen.findByText(/No net change between/);
  expect(neutralBanner.closest("[data-verdict]")?.getAttribute("data-verdict")).toBe("neutral");

  // R-001: solo workflow with 1 run shows scoped notice and never fetches another workflow
  const callsBeforeSolo = api.mock.calls.length;
  await user.selectOptions(screen.getByLabelText("Workflow"), "solo");
  expect(await screen.findByText(/Workflow "solo" has fewer than 2 runs/)).toBeTruthy();
  expect(api.mock.calls.length).toBe(callsBeforeSolo);

  // R-001 + R-006: experiments workflow exposes both versions (with group sum labels) AND individual runs
  await user.selectOptions(screen.getByLabelText("Workflow"), "experiments");
  expect((await screen.findAllByText(/sum across 2 runs/)).length).toBeGreaterThanOrEqual(2);
  expect(screen.getByText(/independent of the Median\/p90 toggle/)).toBeTruthy();
  await user.selectOptions(screen.getByLabelText("Baseline"), "3");
  await user.selectOptions(screen.getByLabelText("Candidate"), "4");
  expect(await screen.findByText(/No net change between/)).toBeTruthy();
  expect(api.mock.calls.map(([u]) => u)).toContain("/api/compare?a=3&b=4&flow=experiments");

  // R-001 + R-002: numeric workflow avoids colliding version "8" and renders mixed verdict accurately in EN + RU
  await user.selectOptions(screen.getByLabelText("Workflow"), "numeric");
  const mixedEn = await screen.findByText(/Mixed result for/);
  expect(mixedEn.closest("[data-verdict]")?.getAttribute("data-verdict")).toBe("mixed");
  expect(mixedEn.textContent).toContain("tokens decreased");
  expect(mixedEn.textContent).toContain("cost increased");
  expect(api.mock.calls.map(([u]) => u)).toContain("/api/compare?a=7&b=8&flow=numeric");

  await user.click(screen.getByRole("button", { name: "Switch language" }));
  const mixedRu = await screen.findByText(/Смешанный результат для/);
  expect(mixedRu.textContent).toContain("токены снизились");
  expect(mixedRu.textContent).toContain("стоимость выросла");
  expect(mixedRu.textContent).not.toContain("экономит");
});

test("opens Findings and Icicle, scopes shortcuts, and keeps the skip link on Compare", async () => {
  const run: RunDetail = {
    ...baseRun,
    findings: { ...baseRun.findings, schema_tax: [{
      session_id: 2, input_percent: 44.7059, unused_tools: [], saved_tokens: 0,
      saved_cost_usd: 0, stage: "plan", stages: ["plan"], turns: 4,
      preview: '{"name":"read_file"}', category: "tool_schema",
    }] },
  };
  const first = makeTurn({ id: 16, session_id: 4, turn_index: 1 });
  const other = { ...run, id: 2, run_ids: [2], version: "v2", label: "v2" };
  window.location.hash = "#runs/1";
  mockApi({
    "/api/runs": [listed(run), listed(other)],
    "/api/runs/1/trace": traceOf(run, [first]),
    "/api/turns/16/detail?previews=false": { overview: makeDiff(first), blocks: [], cache_diff: {} },
    "/api/compare?a=v1&b=v2&flow=kandev-mvp": {
      flow: "kandev-mvp", mode: "single", a_ref: "v1", b_ref: "v2",
      a_run_ids: [1], b_run_ids: [2], a: baseMetrics, b: baseMetrics, delta: { total_tokens: 0 },
      stages: {}, flamegraphs: { a: baseRun.flamegraph, b: baseRun.flamegraph }, top_drivers: [],
    },
  });
  const user = userEvent.setup();
  render(<App />);
  await user.click(await screen.findByRole("button", { name: "Open full trace" }));
  const waterfall = await screen.findByRole("region", { name: "Trace Waterfall" });
  waterfall.focus();
  await user.keyboard("w");
  expect(waterfall.querySelector('[data-trace-entry="turn:16"]')).toBeNull();
  await user.keyboard("e");
  expect(waterfall.querySelector('[data-trace-entry="turn:16"]')).toBeTruthy();
  const query = screen.getByRole("searchbox");
  await user.type(query, "w");
  expect((query as HTMLInputElement).value).toBe("w");

  await user.click(screen.getByRole("button", { name: "Findings" }));
  expect(await screen.findByText("Tool schemas consume 44.7% of input")).toBeTruthy();
  expect(screen.queryByText(/0 unused tool/)).toBeNull();
  expect(screen.queryByText(/Estimated savings: 0/)).toBeNull();
  await user.click(screen.getByRole("button", { name: "Flamegraph (Icicle)" }));
  expect(document.querySelector(".icicle-level-3")).toBeTruthy();

  await user.click(screen.getByRole("link", { name: "Compare" }));
  await screen.findByLabelText("Workflow");
  await user.click(screen.getByText("Skip to main content"));
  expect(window.location.hash).toBe("#compare");
  expect(document.activeElement?.id).toBe("main-content");
  expect(screen.getByLabelText("Workflow")).toBeTruthy();
});
