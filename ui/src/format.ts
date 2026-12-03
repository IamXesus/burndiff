import type { Metric, Run } from "./api";

const numbers = new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 });
const dollars = new Intl.NumberFormat("en-US", {
  style: "currency",
  currency: "USD",
  minimumFractionDigits: 2,
  maximumFractionDigits: 6,
});

export function number(value: number | null) {
  return value === null ? "—" : numbers.format(value);
}

export function usd(value: number | null) {
  return value === null ? "—" : dollars.format(value);
}

export function metricValue(key: Metric, value: number | null, delta = false) {
  if (value === null) return "—";
  const sign = delta && value > 0 ? "+" : "";
  if (key === "cost_usd") return sign + usd(value);
  const unit = key === "cache_hit_percent" ? (delta ? " pp" : "%") : "";
  return sign + number(value) + unit;
}

export function orderedStages(stages: string[]) {
  const order = ["plan", "dev", "review"];
  return [...stages].sort((a, b) => {
    const rank = (stage: string) => order.includes(stage) ? order.indexOf(stage) : order.length;
    return rank(a) - rank(b) || a.localeCompare(b);
  });
}

export function stageLabel(stage: string) {
  return stage[0]?.toUpperCase() + stage.slice(1);
}

export function runLabel(run: Run) {
  return `#${run.id} · ${run.label}${run.flow ? ` · ${run.flow}` : ""}`;
}
