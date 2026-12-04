import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";
import { App } from "./App";
import type { Comparison, Metrics, RunDetail, TimelineTurn, TurnCacheDiff } from "./api";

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
  const request = vi.fn(async (path: string) => {
    if (!(path in routes)) {
      return Response.json({ detail: `Missing test route: ${path}` }, { status: 404 });
    }
    return Response.json(routes[path]);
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
  mockApi({ "/api/runs": [] });
  render(<App />);
  expect(
    (await screen.findByRole("heading", { name: "No runs yet" })).textContent,
  ).toBe("No runs yet");
  for (const command of ["demo", "import", "proxy"]) {
    expect(screen.getByText(`burndiff ${command}`).tagName).toBe("CODE");
  }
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

test("renders 4-segment bar with cache_write_tokens summing to 14,160 and distinguishes null vs $0.00", async () => {
  const zeroCostTurn = makeTurn({
    id: 1,
    run_turn_number: 1,
    turn_index: 0,
    input_tokens: 14000,
    cached_read_tokens: 0,
    cache_write_tokens: 8000,
    uncached_tokens: 6000,
    output_tokens: 160,
    cost_usd: 0.0,
  });
  const unknownCostTurn = makeTurn({
    id: 2,
    run_turn_number: 2,
    turn_index: 1,
    model: "synthetic-unknown",
    input_tokens: 1000,
    cached_read_tokens: 500,
    cache_write_tokens: 0,
    uncached_tokens: 500,
    output_tokens: 100,
    cost_usd: null,
  });

  const runWithNull: RunDetail = {
    ...baseRun,
    metrics: { ...baseMetrics, cost_usd: null, cache_busts_count: 0 },
    waste_summary: { tokens: 11000, cost_usd: null },
    budget_breakdown: { ...baseRun.budget_breakdown, bust_budget_cost_usd: null },
    culprits: [{ ...baseRun.culprits[0], quadratic_cost_usd: null }],
    findings: {
      ...baseRun.findings,
      tool_output_explosion: [
        { ...baseRun.findings.tool_output_explosion[0], saved_cost_usd: null },
      ],
    },
  };

  mockApi({
    "/api/runs": [runWithNull],
    "/api/runs/1": runWithNull,
    "/api/runs/1/timeline": { run_id: 1, turns: [zeroCostTurn, unknownCostTurn] },
    "/api/turns/1/cache-diff": makeDiff(zeroCostTurn),
    "/api/turns/2/cache-diff": makeDiff(unknownCostTurn),
  });

  const user = userEvent.setup();
  render(<App />);

  const svg = await screen.findByRole("region", {
    name: "Run timeline in tokens by turn",
  });
  expect(document.body.textContent).not.toContain("$NaN");

  const bar1 = svg.querySelector('[data-turn-id="1"]') as HTMLElement;
  expect(bar1).toBeTruthy();
  expect(bar1.getAttribute("data-total-tokens")).toBe("14160");
  const segCacheWrite = bar1.querySelector('[data-segment="cache_write"]');
  const segUncached = bar1.querySelector('[data-segment="uncached"]');
  const segOutput = bar1.querySelector('[data-segment="output"]');
  expect(segCacheWrite?.getAttribute("data-tokens")).toBe("8000");
  expect(segUncached?.getAttribute("data-tokens")).toBe("6000");
  expect(segOutput?.getAttribute("data-tokens")).toBe("160");

  // Click turn 1 (known $0.00 cost)
  await user.click(bar1);
  const drawer1 = await screen.findByRole("dialog");
  expect(within(drawer1).getByText("14,160 tok")).toBeTruthy();
  expect(within(drawer1).getByText("$0.00")).toBeTruthy();
  expect(within(drawer1).getByText("First turn of session")).toBeTruthy();

  // Close with Escape
  await user.keyboard("{Escape}");
  expect(screen.queryByRole("dialog")).toBeNull();

  // Click turn 2 (unknown null cost -> "—", never "$0.00")
  const bar2 = svg.querySelector('[data-turn-id="2"]') as HTMLElement;
  await user.click(bar2);
  const drawer2 = await screen.findByRole("dialog");
  expect(within(drawer2).getByText("Cost").nextElementSibling?.textContent).toBe("—");
  expect(within(drawer2).getByText("No cache bust recorded")).toBeTruthy();
});

test("opens Drawer by global turn.id for all 4 cache statuses and overlapping turn_index across sessions", async () => {
  // Two sessions in stage "review" both have turn_index === 1, with distinct global turn.id (12 vs 16)!
  const turnFirst = makeTurn({
    id: 11,
    session_id: 3,
    turn_index: 0,
    run_turn_number: 1,
    stage: "review",
    model: "gemini-2.5-flash",
    cached_read_tokens: 8000,
    cache_write_tokens: 0,
    uncached_tokens: 6000,
    output_tokens: 160,
    cost_usd: 0.00244,
    cache_bust_confirmed: 0,
    cache_bust_reason: null,
  });
  const turnConfirmed = makeTurn({
    id: 12,
    session_id: 3,
    turn_index: 1,
    run_turn_number: 2,
    stage: "review",
    model: "gemini-2.5-flash",
    cached_read_tokens: 0,
    cache_write_tokens: 0,
    uncached_tokens: 14000,
    output_tokens: 160,
    cost_usd: 0.0046,
    cache_bust_confirmed: 1,
    cache_bust_reason: "cached_content_changed",
    cache_bust_wasted_tokens: 8000,
    cache_bust_cost_usd: 0.00216,
  });
  const turnNormal = makeTurn({
    id: 13,
    session_id: 3,
    turn_index: 2,
    run_turn_number: 3,
    stage: "review",
    model: "gemini-2.5-flash",
    cached_read_tokens: 8000,
    cache_write_tokens: 0,
    uncached_tokens: 6000,
    output_tokens: 160,
    cost_usd: 0.00244,
    cache_bust_confirmed: 0,
    cache_bust_reason: null,
  });
  const turnDrift = makeTurn({
    id: 16,
    session_id: 4,
    turn_index: 1,
    run_turn_number: 4,
    stage: "review",
    model: "claude-sonnet-4",
    input_tokens: 300,
    cached_read_tokens: 0,
    cache_write_tokens: 0,
    uncached_tokens: 300,
    output_tokens: 30,
    cost_usd: 0.00135,
    cache_bust_confirmed: 0,
    cache_bust_reason: "prefix_drift_unconfirmed",
    cache_bust_wasted_tokens: null,
    cache_bust_cost_usd: null,
  });

  const api = mockApi({
    "/api/runs": [baseRun],
    "/api/runs/1": baseRun,
    "/api/runs/1/timeline": {
      run_id: 1,
      turns: [turnFirst, turnConfirmed, turnNormal, turnDrift],
    },
    "/api/turns/11/cache-diff": makeDiff(turnFirst),
    "/api/turns/12/cache-diff": makeDiff(turnConfirmed, {
      cache_bust_jsonpath: "$.cachedContent",
      cache_bust_diff: "--- previous\n+++ current\n-cachedContents/demo-a\n+cachedContents/demo-b\n",
    }),
    "/api/turns/13/cache-diff": makeDiff(turnNormal),
    "/api/turns/16/cache-diff": makeDiff(turnDrift, {
      cache_bust_jsonpath: "$.system[0]",
      cache_bust_diff: "--- previous\n+++ current\n-Check the example.\n+Check the revised example.\n",
    }),
  });

  const user = userEvent.setup();
  render(<App />);

  const svg = await screen.findByRole("region", {
    name: "Run timeline in tokens by turn",
  });

  // Only turn 12 (confirmed=1) gets a red bust dot, NEVER turn 16 (prefix_drift_unconfirmed)
  const bustDots = svg.querySelectorAll(".bust-marker");
  expect(bustDots).toHaveLength(1);
  expect(bustDots[0].getAttribute("data-bust-turn-id")).toBe("12");

  // 1. Click turn 12 (session 3, turn_index 1 -> confirmed bust)
  await user.click(svg.querySelector('[data-turn-id="12"]') as HTMLElement);
  const d12 = await screen.findByRole("dialog");
  expect(d12.getAttribute("data-turn-id")).toBe("12");
  expect(await within(d12).findByText("$.cachedContent")).toBeTruthy();
  expect(within(d12).getByText(/Cache bust confirmed/)).toBeTruthy();
  expect(within(d12).getByText(/8,000/)).toBeTruthy();
  expect(within(d12).getByText(/demo-b/)).toBeTruthy();

  // 2. Close and click turn 16 (session 4, SAME turn_index 1 -> prefix_drift_unconfirmed)
  await user.keyboard("{Escape}");
  await user.click(svg.querySelector('[data-turn-id="16"]') as HTMLElement);
  const d16 = await screen.findByRole("dialog");
  expect(d16.getAttribute("data-turn-id")).toBe("16");
  expect(await within(d16).findByText("$.system[0]")).toBeTruthy();
  expect(
    within(d16).getByText(/Prefix drift unconfirmed — insufficient cache baseline/),
  ).toBeTruthy();
  expect(within(d16).getByText(/Check the revised example/)).toBeTruthy();
  expect(within(d16).queryByText(/Cache bust confirmed/)).toBeNull();

  // 3. Click turn 13 (normal non-first turn -> "No cache bust recorded" in EN and "Слёт кэша не зафиксирован" in RU)
  await user.keyboard("{Escape}");
  await user.click(svg.querySelector('[data-turn-id="13"]') as HTMLElement);
  const d13 = await screen.findByRole("dialog");
  expect(within(d13).getByText("No cache bust recorded")).toBeTruthy();

  await user.keyboard("{Escape}");
  await user.click(screen.getByRole("button", { name: "Switch language" }));
  await user.click(svg.querySelector('[data-turn-id="13"]') as HTMLElement);
  const d13Ru = await screen.findByRole("dialog");
  expect(within(d13Ru).getByText("Слёт кэша не зафиксирован")).toBeTruthy();

  // Verify both overlapping turns hit their distinct global /api/turns/{id}/cache-diff endpoints
  const urls = api.mock.calls.map(([url]) => url);
  expect(urls).toContain("/api/turns/12/cache-diff");
  expect(urls).toContain("/api/turns/16/cache-diff");
  expect(urls).toContain("/api/turns/13/cache-diff");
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

test("filters Profiler by stage, switches to 2-level Flamegraph, and renders single-stage default run", async () => {
  const defaultRun: RunDetail = {
    ...baseRun,
    id: 9,
    run_ids: [9],
    label: "import.jsonl",
    version: null,
    flow: null,
    source: "antigravity",
    metrics: { ...baseMetrics, turns: 1, cache_busts_count: 0 },
    stages: {
      default: { ...baseMetrics, turns: 1, cache_busts_count: 0 },
    },
    flamegraph: {
      name: "import.jsonl",
      quadratic_tokens: 500,
      quadratic_cost_usd: 0.002,
      direct_tokens: 500,
      cost_known: true,
      children: {
        default: {
          name: "default",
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
      tool_output_explosion: [],
      file_reread: [],
      thrashing_loop: [],
      schema_tax: [],
    },
    culprits: [
      {
        stage: "default",
        category: "system",
        name: "system",
        direct_tokens: 300,
        turns_alive: 1,
        quadratic_tokens: 300,
        quadratic_cost_usd: 0.0012,
        run_percent: 60,
        tags: [],
      },
    ],
    waste_summary: { tokens: 0, cost_usd: 0.0 },
  };
  const turn = makeTurn({ id: 90, stage: "default", turn_index: 0, run_turn_number: 1 });

  mockApi({
    "/api/runs": [defaultRun],
    "/api/runs/9": defaultRun,
    "/api/runs/9/timeline": { run_id: 9, turns: [turn] },
  });

  const user = userEvent.setup();
  render(<App />);

  // Clean run has green TL;DR banner and 1 stage ("Default")
  const tldr = await screen.findByText(/No waste findings or confirmed cache busts/);
  expect(tldr.closest(".tldr")?.classList.contains("good")).toBe(true);
  expect(screen.getByText("1 stage")).toBeTruthy();

  // Switch to 2-level Flamegraph and verify System prompt is split out from Messages
  await user.click(screen.getByRole("button", { name: "Flamegraph" }));
  expect(screen.getByRole("button", { name: /Default · 100%/ })).toBeTruthy();
  expect(screen.getByText(/System prompt · 60%/)).toBeTruthy();
  expect(screen.getByText(/Messages · 40%/)).toBeTruthy();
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

test("R-003/R-004/R-007/R-008: Drawer traps Tab with inert shell, skip-link keeps #compare, empty unused_tools schema_tax and StagePipeline scale", async () => {
  const schemaRun: RunDetail = {
    ...baseRun,
    stages: {
      plan: { ...baseMetrics, cost_usd: 0.3024, total_tokens: 85000, turns: 6 },
      dev: { ...baseMetrics, cost_usd: 0.1512, total_tokens: 42000, turns: 4 },
    },
    findings: {
      tool_output_explosion: [],
      file_reread: [],
      thrashing_loop: [],
      schema_tax: [
        {
          session_id: 2,
          input_percent: 44.7059,
          unused_tools: [],
          saved_tokens: 0,
          saved_cost_usd: 0,
          stage: "plan",
          stages: ["plan"],
          turns: 4,
          preview: '{"name":"read_file"}',
          category: "tool_schema",
        },
      ],
    },
  };
  const run2 = { ...schemaRun, id: 2, run_ids: [2], version: "v2", label: "v2" };
  const turn = makeTurn({ id: 16, session_id: 4, turn_index: 1, run_turn_number: 1 });

  mockApi({
    "/api/runs": [schemaRun, run2],
    "/api/runs/1": schemaRun,
    "/api/runs/1/timeline": { run_id: 1, turns: [turn] },
    "/api/turns/16/cache-diff": makeDiff(turn),
    "/api/compare?a=v1&b=v2&flow=kandev-mvp": {
      flow: "kandev-mvp",
      mode: "single",
      a_ref: "v1",
      b_ref: "v2",
      a_run_ids: [1],
      b_run_ids: [2],
      a: baseMetrics,
      b: baseMetrics,
      delta: { ...baseMetrics, total_tokens: 0, cost_usd: 0, cache_hit_percent: 0, cache_busts_count: 0, turns: 0 },
      stages: { plan: { a: baseMetrics, b: baseMetrics, delta: { ...baseMetrics, total_tokens: 0 } } },
      flamegraphs: { a: baseRun.flamegraph, b: baseRun.flamegraph },
      top_drivers: [],
    },
  });

  const user = userEvent.setup();
  render(<App />);

  // R-007: schema_tax with empty unused_tools must NOT say "0 unused tool schemas"
  expect(await screen.findByText("Tool schemas consume 44.7% of input")).toBeTruthy();
  expect(screen.queryByText(/0 unused tool/)).toBeNull();
  expect(screen.queryByText(/If fixed → saves 0/)).toBeNull();

  // R-008: Stage Pipeline scales relative to max stage cost ($0.3024 -> 100%, $0.1512 -> 50%)
  const planBtn = screen.getByRole("button", { name: /^Plan / });
  const devBtn = screen.getByRole("button", { name: /^Dev / });
  expect((planBtn.querySelector(".bar-fill") as HTMLElement).style.width).toBe("100%");
  expect((devBtn.querySelector(".bar-fill") as HTMLElement).style.width).toBe("50%");

  // R-003: Drawer sets inert on #app-shell and traps Tab & Shift+Tab inside dialog
  const bar = document.querySelector('[data-turn-id="16"]') as HTMLElement;
  await user.click(bar);
  const dialog = await screen.findByRole("dialog");
  const closeBtn = within(dialog).getByRole("button", { name: "Close turn details" });
  const shell = document.getElementById("app-shell") as HTMLElement & { inert: boolean };
  expect(shell.inert).toBe(true);
  expect(document.activeElement).toBe(closeBtn);

  await user.tab();
  expect(dialog.contains(document.activeElement)).toBe(true);
  await user.tab({ shift: true });
  expect(dialog.contains(document.activeElement)).toBe(true);

  await user.keyboard("{Escape}");
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(shell.inert).toBe(false);

  // R-004: Skip-link on #compare keeps #compare active and focuses #main-content
  await user.click(screen.getByRole("button", { name: "Compare" }));
  await screen.findByLabelText("Workflow");
  expect(window.location.hash).toBe("#compare");
  await user.click(screen.getByText("Skip to main content"));
  expect(window.location.hash).toBe("#compare");
  expect(document.activeElement?.id).toBe("main-content");
  expect(screen.getByLabelText("Workflow")).toBeTruthy();
});
