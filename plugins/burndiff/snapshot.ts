import type { PluginBrowserBbSdk } from "@get-bb/plugin-sdk/app";

type Events = PluginBrowserBbSdk["threads"]["events"];

export async function snapshot(events: Events, threadId: string) {
  const [tokens, context] = await Promise.all(
    (["thread/tokenUsage/updated", "thread/contextWindowUsage/updated"] as const).map(async type => {
      const [row] = await events.list({ threadId, types: [type], order: "desc", limit: 1, signal: AbortSignal.timeout(10000) });
      return row?.threadId === threadId && row.type === type ? row : undefined;
    }),
  );
  const differentSessions = tokens?.type === "thread/tokenUsage/updated" &&
    context?.type === "thread/contextWindowUsage/updated" && tokens.data.providerThreadId !== context.data.providerThreadId;
  const total = tokens?.type === "thread/tokenUsage/updated" && !(differentSessions && context.seq >= tokens.seq)
    ? tokens.data.tokenUsage.total.totalTokens : null;
  const usage = context?.type === "thread/contextWindowUsage/updated" && !(differentSessions && tokens.seq >= context.seq)
    ? context.data.contextWindowUsage : null;
  const { cost, usedTokens, modelContextWindow } = usage ?? {};
  const lines = [cost && Number.isFinite(cost.amount) ? `Reported cost: ${cost.amount} ${cost.currency}` : "Cost unavailable"];
  lines.push(total == null ? "Token total unavailable" : `${total} cumulative tokens`);
  if (usedTokens != null) {
    lines.push(`${usage?.estimated ? "Estimated context" : "Context"}: ${usedTokens} / ${modelContextWindow ?? "?"}`);
    if (modelContextWindow && usedTokens >= modelContextWindow * 0.9) {
      lines.push("Context nearly full. Summarize before adding large tool results.");
    }
  } else lines.push("Context unavailable");
  return lines.join(" · ");
}

export function profiler(run: string, compare: boolean) {
  if (run && !/^[1-9]\d*$/.test(run)) throw new Error("Invalid run ID");
  return `http://127.0.0.1:8788/#${compare ? "compare" : run ? `runs/${run}` : "runs"}`;
}
