import type { FlameNode, MetricValue, Run, Statistic } from "./api";
import type { Lang } from "./i18n";

export const CATEGORY_COLORS: Record<string, string> = {
  file_read: "var(--cat-1)",
  tool_result: "var(--cat-2)",
  tool_call: "var(--cat-2)",
  tool_schema: "var(--cat-3)",
  system: "var(--cat-4)",
  msg: "var(--cat-5)",
};

export const LEGEND_CATEGORIES = [
  "file_read",
  "tool_result",
  "tool_schema",
  "system",
  "msg",
] as const;

export function categoryColor(cat: string): string {
  return CATEGORY_COLORS[cat] ?? "var(--cat-5)";
}

export function fmtTok(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  const sign = value < 0 ? "−" : "";
  const abs = Math.abs(value);
  if (abs >= 1_000_000) {
    return `${sign}${(abs / 1_000_000).toFixed(abs >= 10_000_000 ? 1 : 2)}M`;
  }
  if (abs >= 1000) {
    return `${sign}${(abs / 1000).toFixed(abs >= 10_000 ? 0 : 1)}k`;
  }
  return `${sign}${Math.round(abs)}`;
}

export function fmtInt(value: number | null | undefined, lang: Lang): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  const formatter = new Intl.NumberFormat(lang === "ru" ? "ru-RU" : "en-US", {
    maximumFractionDigits: 0,
  });
  return formatter.format(Math.round(value));
}

export function fmtUsd(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  if (value === 0) return "$0.00";
  const sign = value < 0 ? "−" : "";
  const abs = Math.abs(value);
  if (abs < 0.0001) return `${sign}<$0.0001`;
  return `${sign}$${abs.toFixed(abs < 0.01 ? 4 : 2)}`;
}

export function fmtSignedUsd(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  if (value === 0) return "$0.00";
  const sign = value > 0 ? "+" : "−";
  const abs = Math.abs(value);
  if (abs < 0.0001) return `${sign}<$0.0001`;
  return `${sign}$${abs.toFixed(abs < 0.01 ? 4 : 2)}`;
}

export function fmtSignedTok(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  if (value === 0) return "0";
  const sign = value > 0 ? "+" : "−";
  return `${sign}${fmtTok(Math.abs(value))}`;
}

export function fmtPct(value: number | null | undefined, digits = 1): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  return `${value.toFixed(digits)}%`;
}

export function statNumber(value: MetricValue | undefined, stat: Statistic): number | null {
  if (value === null || value === undefined) return null;
  if (typeof value === "number") return Number.isFinite(value) ? value : null;
  const v = value[stat];
  return v !== null && v !== undefined && Number.isFinite(v) ? v : null;
}

const STAGE_ORDER = ["plan", "dev", "review"];

export function orderedStages(stages: string[]): string[] {
  return [...stages].sort((a, b) => {
    const rank = (s: string) => {
      const idx = STAGE_ORDER.indexOf(s);
      return idx === -1 ? STAGE_ORDER.length : idx;
    };
    return rank(a) - rank(b) || a.localeCompare(b);
  });
}

export function runOptionLabel(run: Run): string {
  const parts = [`#${run.id}`];
  if (run.flow) parts.push(run.flow);
  if (run.version) {
    parts.push(run.version);
  } else if (run.label) {
    parts.push(run.label);
  }
  return parts.join(" · ");
}

export function sessionLabel(run: Pick<Run, "id" | "label"> & { sources: string[] }, lang: Lang): string {
  const label = run.label.trim();
  if (label && !/^(?:thread:|bg:|kandev:|watch:|rollout-|default$|unknown$|[a-f\d-]{32,}$)|\.jsonl$/i.test(label)) return label;
  const source = run.sources.join(" + ");
  return `${source ? `${source} · ` : ""}${lang === "ru" ? "Прогон" : "Run"} #${run.id}`;
}

export interface FlameStageItem {
  key: string;
  tokens: number;
  costUsd: number | null;
  categories: { key: string; tokens: number; costUsd: number | null }[];
}

export function extractFlameStages(root: FlameNode | undefined): FlameStageItem[] {
  if (!root || !root.children) return [];
  const stageKeys = orderedStages(Object.keys(root.children));
  const result: FlameStageItem[] = [];

  for (const stageKey of stageKeys) {
    const stageNode = root.children[stageKey];
    if (!stageNode || stageNode.quadratic_tokens <= 0) continue;

    const buckets = new Map<string, { tokens: number; cost: number | null }>();
    const addBucket = (key: string, tokens: number, cost: number | null) => {
      if (tokens <= 0) return;
      const prev = buckets.get(key);
      if (!prev) {
        buckets.set(key, { tokens, cost });
      } else {
        buckets.set(key, {
          tokens: prev.tokens + tokens,
          cost: prev.cost !== null && cost !== null ? prev.cost + cost : null,
        });
      }
    };

    for (const [catKey, catNode] of Object.entries(stageNode.children ?? {})) {
      if (!catNode || catNode.quadratic_tokens <= 0) continue;
      if (catKey === "msg" && catNode.children?.system) {
        const sysNode = catNode.children.system;
        const sysTokens = sysNode.quadratic_tokens;
        const sysCost = sysNode.cost_known === false ? null : sysNode.quadratic_cost_usd;
        addBucket("system", sysTokens, sysCost);

        let restTokens = 0;
        let restCost: number | null = 0;
        for (const [childKey, childNode] of Object.entries(catNode.children)) {
          if (childKey === "system") continue;
          restTokens += childNode.quadratic_tokens;
          if (childNode.cost_known === false || restCost === null) {
            restCost = null;
          } else {
            restCost += childNode.quadratic_cost_usd;
          }
        }
        if (restTokens > 0) {
          addBucket("msg", restTokens, restCost);
        }
      } else {
        const cost = catNode.cost_known === false ? null : catNode.quadratic_cost_usd;
        addBucket(catKey, catNode.quadratic_tokens, cost);
      }
    }

    const categories = Array.from(buckets.entries())
      .map(([key, val]) => ({ key, tokens: val.tokens, costUsd: val.cost }))
      .sort((a, b) => b.tokens - a.tokens);

    result.push({
      key: stageKey,
      tokens: stageNode.quadratic_tokens,
      costUsd: stageNode.cost_known === false ? null : stageNode.quadratic_cost_usd,
      categories,
    });
  }
  return result;
}

export function fmtDate(value: string | null | undefined, lang: Lang, withTime = true): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.valueOf())) return "—";
  return new Intl.DateTimeFormat(lang, {
    month: "short", day: "numeric", ...(withTime ? { hour: "2-digit", minute: "2-digit" } : {}),
  }).format(date);
}

export function fmtDuration(ms: number | null | undefined, lang: Lang): string {
  if (ms == null) return "—";
  return ms < 1000
    ? `${fmtInt(ms, lang)} ${lang === "ru" ? "мс" : "ms"}`
    : `${new Intl.NumberFormat(lang, { maximumFractionDigits: 2 }).format(ms / 1000)} ${lang === "ru" ? "с" : "s"}`;
}
