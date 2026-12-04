import type { UsageSummary } from "../api";
import { fmtInt, fmtPct, fmtTok } from "../format";
import { DASHBOARD, type Lang } from "../i18n";

export function TokenDonut({ totals, lang }: { totals: UsageSummary; lang: Lang }) {
  const t = DASHBOARD[lang];
  const parts = [
    [t.cached, totals.cached_tokens, "cached"],
    [t.uncached, totals.uncached_non_bust_tokens, "uncached"],
    [t.cacheBust, totals.bust_budget_tokens, "bust"],
    [t.output, totals.output_tokens, "output"],
  ] as const;
  const total = totals.total_tokens;
  let start = 0;
  const stops = parts.map(([, value, color]) => {
    const end = start + (total ? 100 * value / total : 0);
    const stop = `var(--chart-${color}) ${start}% ${end}%`;
    start = end;
    return stop;
  });
  return (
    <section className="panel donut-panel">
      <h2>{t.mix}</h2>
      <div className="donut-content">
        <div className="donut" style={{ background: total ? `conic-gradient(${stops.join(", ")})` : "var(--grid)" }}>
          <div className="donut-center">
            <strong title={fmtInt(total, lang)}>{fmtTok(total)}</strong><span>{t.tokens}</span>
          </div>
        </div>
        <dl className="chart-legend">
          {parts.map(([label, amount, color]) => (
            <div key={color}>
              <dt><i style={{ background: `var(--chart-${color})` }} />{label}</dt>
              <dd title={fmtInt(amount, lang)}>{fmtTok(amount)} <span>{fmtPct(total ? amount / total * 100 : 0, 0)}</span></dd>
            </div>
          ))}
        </dl>
      </div>
    </section>
  );
}
