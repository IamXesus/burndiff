import type { TraceNode } from "./api";

export function simulate(all: TraceNode[], cap: number | null, dedupe: boolean) {
  const turns = all.filter(node => node.type === "turn").sort((left, right) =>
    (left.session_id ?? 0) - (right.session_id ?? 0) || (left.turn_index ?? 0) - (right.turn_index ?? 0));
  const baseline = { regular: 0, cached: 0, total: 0, cost: 0 };
  const forecast = { ...baseline };
  const changes: { op: TraceNode; turn: TraceNode; removed: number; repeat: boolean }[] = [];
  const ends = new Map<number, { observed: number; removed: number }>();
  let session: number | undefined;
  let observed = 0, removed = 0, omitted = 0, unknown = 0, unpricedForecast = 0;
  for (const turn of turns) {
    const index = turn.turn_index;
    if (session !== turn.session_id || turn.is_compaction) {
      session = turn.session_id;
      observed = removed = 0;
      ends.clear();
    }
    if (session != null && index != null) {
      for (const op of turn.children) {
        const size = op.direct_tokens;
        if (!op.category || op.last_seen_turn == null || op.last_seen_turn < index || !size || size < 0) continue;
        const output = op.category !== "tool_call" && (op.kind === "tool_result" || op.kind === "file_read");
        const repeat = dedupe && op.kind === "file_read" && !!op.repeat_of;
        const reduction = !output || op.is_error ? 0 : repeat ? size : Math.max(0, size - (cap ?? size));
        if (reduction) changes.push({ op, turn, removed: reduction, repeat });
        observed += size;
        removed += reduction;
        const end = ends.get(op.last_seen_turn) ?? { observed: 0, removed: 0 };
        end.observed += size;
        end.removed += reduction;
        ends.set(op.last_seen_turn, end);
      }
    }
    const { input_tokens: input, cached_read_tokens: cached, cache_write_tokens: writes } = turn;
    const expired = index == null ? undefined : ends.get(index);
    const reduction = removed;
    const total = observed;
    if (expired && index != null) {
      observed -= expired.observed;
      removed -= expired.removed;
      ends.delete(index);
    }
    if (input == null || cached == null || writes == null || cached < 0 || writes < 0 ||
        turn.total_tokens == null || turn.total_tokens < input ||
        cached + writes > input || turn.usage_source === "truncated" || index == null || session == null) {
      omitted++;
      continue;
    }
    const regular = input - cached - writes;
    const fraction = reduction / Math.max(input, total, 1);
    const savedRegular = Math.round(regular * fraction);
    const savedCached = Math.round((regular + cached) * fraction) - savedRegular;
    baseline.regular += regular;
    baseline.cached += cached;
    baseline.total += turn.total_tokens;
    forecast.total += turn.total_tokens - savedRegular - savedCached;
    forecast.regular += regular - savedRegular;
    forecast.cached += cached - savedCached;
    if (turn.cost_usd == null) unknown++;
    else {
      baseline.cost += turn.cost_usd;
      if (!turn.input_rates && (savedRegular || savedCached)) unpricedForecast++;
      else {
        const [regularRate, cachedRate] = turn.input_rates ?? [0, 0];
        forecast.cost += Math.max(0, turn.cost_usd - (savedRegular * regularRate + savedCached * cachedRate) / 1e6);
      }
    }
  }
  return {
    baseline: { ...baseline, cost: omitted || unknown ? null : baseline.cost },
    forecast: { ...forecast, cost: omitted || unknown || unpricedForecast ? null : forecast.cost },
    omitted, unknown, unpricedForecast, changes, included: turns.length - omitted,
  };
}
