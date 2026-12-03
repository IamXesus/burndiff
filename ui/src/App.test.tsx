import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";
import { App } from "./App";
import { type Metrics, type RunDetail, type Turn } from "./api";

const usage: Metrics = {
  total_tokens: 3000, input_tokens: 2800, cached_tokens: 0, uncached_tokens: 2800,
  cache_write_tokens: 0, output_tokens: 200, cost_usd: 0.02, cache_hit_percent: 0,
  quadratic_tool_tokens: 0, quadratic_tool_waste_tokens: 0, turns: 2, re_reads: 0,
  cache_busts_count: 0,
};

const node = { quadratic_tokens: 300, quadratic_cost_usd: 0.002, direct_tokens: 200 };
const run: RunDetail = {
  id: 1, run_ids: [1], label: "v1", version: "v1", source: "demo", flow: "example",
  metrics: usage, stages: { plan: usage }, sessions: [{ id: 5, is_sidechain: false, stages: ["plan"] }],
  flamegraph: { ...node, name: "v1", children: { plan: { ...node, name: "plan", children: {} } } },
  findings: { tool_output_explosion: [], file_reread: [], schema_tax: [], thrashing_loop: [] },
};

function mockApi(routes: Record<string, unknown>) {
  const request = vi.fn(async (path: string) => {
    if (!(path in routes)) return Response.json({ detail: "Missing test route" }, { status: 404 });
    return Response.json(routes[path]);
  });
  vi.stubGlobal("fetch", request);
  return request;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  window.location.hash = "";
});

test("shows local capture instructions for an empty database", async () => {
  mockApi({ "/api/runs": [] });
  render(<App />);
  expect((await screen.findByRole("heading", { name: "No runs yet" })).textContent).toBe("No runs yet");
  for (const command of ["demo", "import", "proxy"]) {
    expect(screen.getByText(`burndiff ${command}`).tagName).toBe("CODE");
  }
});

test.each([0, 1] as const)("shows exactly the confirmed cache busts (%i)", async (confirmed) => {
  const short = { stage: "plan", input_tokens: 300, cached_read_tokens: 0, cache_bust_confirmed: 0 as const };
  const turns: Turn[] = [
    { ...short, id: 1, turn_index: 0, cache_bust_reason: null },
    { ...short, id: 2, turn_index: 1, cache_bust_reason: "prefix_drift_unconfirmed" },
    {
      ...short, id: 3, turn_index: 2, input_tokens: 14000,
      cache_bust_confirmed: confirmed, cache_bust_reason: confirmed ? "system_changed" : null,
    },
  ];
  const stats = { ...usage, cache_busts_count: confirmed };
  const api = mockApi({
    "/api/runs": [run],
    "/api/runs/1": { ...run, metrics: stats, stages: { plan: stats } },
    "/api/sessions/5/timeline": { turns },
    "/api/turns/3/cache-diff": {
      cache_bust_reason: "system_changed", cache_bust_jsonpath: "$.system[0]",
      cache_bust_diff: "--- previous\n+++ current\n-old\n+new\n",
      cache_bust_wasted_tokens: 1600, cache_bust_cost_usd: 0.006,
    },
  });
  const user = userEvent.setup();
  render(<App />);
  const chart = await screen.findByRole("region", { name: "Context growth timeline in input tokens" });
  expect(screen.getByText("Cache busts", { selector: "dt" }).nextElementSibling?.textContent)
    .toBe(String(confirmed));
  const markers = within(chart).queryAllByRole("button", { name: /Inspect cache bust/ });
  expect(markers).toHaveLength(confirmed);
  if (!confirmed) {
    expect(api.mock.calls.map(([url]) => url)).not.toContain("/api/turns/3/cache-diff");
    return;
  }
  expect(markers[0].getAttribute("aria-label")).toBe("Inspect cache bust · Call 3");
  // jsdom models the element but does not implement the browser's modal API.
  const prototype = HTMLDialogElement.prototype;
  const showModal = Object.getOwnPropertyDescriptor(prototype, "showModal");
  Object.defineProperty(prototype, "showModal", {
    configurable: true,
    value(this: HTMLDialogElement) { this.setAttribute("open", ""); },
  });
  try {
    await user.click(markers[0]);
  } finally {
    if (showModal) Object.defineProperty(prototype, "showModal", showModal);
    else Reflect.deleteProperty(prototype, "showModal");
  }
  const dialog = screen.getByRole("dialog", { name: "Cache bust · Call 3" });
  expect((await within(dialog).findByText("$.system[0]")).tagName).toBe("CODE");
  expect(within(dialog).getByLabelText("Unified diff with five lines of context").textContent)
    .toContain("-old\n+new");
  expect(within(dialog).getByText("1,600").tagName).toBe("DD");
  expect(within(dialog).getByText("$0.006").tagName).toBe("DD");
});

test("compares v1 and v2 with two flamegraphs and absolute and relative stage deltas", async () => {
  const version2 = { ...run, id: 2, run_ids: [2], label: "v2", version: "v2" };
  const comparison = {
    a: usage, b: { ...usage, total_tokens: 1500 }, delta: { ...usage, total_tokens: -1500 },
  };
  window.location.hash = "#compare";
  mockApi({
    "/api/runs": [run, version2],
    "/api/compare?a=v1&b=v2&flow=example": {
      mode: "single", a_run_ids: [1], b_run_ids: [2],
      flamegraphs: { a: run.flamegraph, b: { ...run.flamegraph, name: "v2" } },
      stages: { plan: comparison }, ...comparison,
    },
  });
  render(<App />);
  expect((await screen.findByRole("heading", { name: "Baseline · v1" })).textContent).toBe("Baseline · v1");
  expect(screen.getByRole("heading", { name: "Candidate · v2" }).textContent).toBe("Candidate · v2");
  expect(screen.getAllByRole("button", { name: /Zoom into Plan/ })).toHaveLength(2);
  const rows = screen.getAllByRole("rowheader", { name: "Total tokens" });
  expect(rows).toHaveLength(2);
  const stageRow = within(rows[1].parentElement!);
  expect(stageRow.getAllByRole("cell").map((cell) => cell.textContent))
    .toEqual(["3,000", "1,500", "-1,500", "-50%"]);
});
