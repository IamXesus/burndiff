import type { BudgetBreakdown } from "../api";
import { fmtInt, fmtPct, fmtTok, fmtUsd } from "../format";
import { COPY, type Lang } from "../i18n";
import type { TooltipHandlers } from "./Tooltip";

interface Props {
  title: string;
  breakdown: BudgetBreakdown;
  totalTokens: number;
  lang: Lang;
  tooltip: TooltipHandlers;
}

export function HeroBudgetBar({ title, breakdown, totalTokens, lang, tooltip }: Props) {
  const t = COPY[lang];
  const uncachedPlusOutput = breakdown.uncached_non_bust_tokens + breakdown.output_tokens;
  const denom = totalTokens > 0 ? totalTokens : 1;

  const segments = [
    {
      key: "cached",
      label: t.segCached,
      color: "var(--good)",
      tokens: breakdown.cached_tokens,
    },
    {
      key: "uncached_output",
      label: t.segUncachedOutput,
      color: "var(--cat-1)",
      tokens: uncachedPlusOutput,
    },
    {
      key: "bust",
      label: t.segBustRecomputed,
      color: "var(--critical)",
      tokens: breakdown.bust_budget_tokens,
    },
  ];

  const tableRows = [
    {
      key: "cached",
      label: t.tblSegCached,
      tokens: breakdown.cached_tokens,
    },
    {
      key: "uncached_non_bust",
      label: t.tblSegUncachedNonBust,
      tokens: breakdown.uncached_non_bust_tokens,
    },
    {
      key: "output",
      label: t.tblSegOutput,
      tokens: breakdown.output_tokens,
    },
    {
      key: "bust",
      label: t.tblSegBust,
      tokens: breakdown.bust_budget_tokens,
    },
  ];

  return (
    <section className="card">
      <div className="card-head">
        <h2>{title}</h2>
      </div>
      <p className="card-sub">{t.heroSub}</p>

      <div className="stackbar" role="img" aria-label={title}>
        {segments
          .filter((seg) => seg.tokens > 0)
          .map((seg) => {
            const pct = (seg.tokens / denom) * 100;
            return (
              <div
                key={seg.key}
                className="seg"
                data-segment={seg.key}
                style={{ width: `${pct}%`, background: seg.color }}
                onPointerMove={(e) => {
                  const rows: [string, string][] = [
                    [t.colTokens, `${fmtInt(seg.tokens, lang)} ${t.tokUnit}`],
                    [t.colShare, fmtPct(pct)],
                  ];
                  if (seg.key === "bust") {
                    rows.push([t.costLabel, fmtUsd(breakdown.bust_budget_cost_usd)]);
                  }
                  tooltip.show(e.clientX, e.clientY, seg.label, rows);
                }}
                onPointerLeave={tooltip.hide}
              />
            );
          })}
      </div>

      <div className="legend-row">
        {segments.map((seg) => {
          const pct = totalTokens > 0 ? (seg.tokens / totalTokens) * 100 : 0;
          return (
            <div className="legend-item" key={seg.key}>
              <span
                className="legend-swatch"
                style={{ background: seg.color }}
                aria-hidden="true"
              />
              <span className="tabular">
                {seg.label} · {fmtTok(seg.tokens)} {t.tokUnit} · {fmtPct(pct)}
              </span>
            </div>
          );
        })}
      </div>

      <details className="table-toggle">
        <summary>{t.showAsTable}</summary>
        <div className="table-scroll">
          <table className="data-table">
            <thead>
              <tr>
                <th scope="col">{t.colSegment}</th>
                <th scope="col" className="num">
                  {t.colTokens}
                </th>
                <th scope="col" className="num">
                  {t.colShare}
                </th>
              </tr>
            </thead>
            <tbody>
              {tableRows.map((row) => {
                const pct = totalTokens > 0 ? (row.tokens / totalTokens) * 100 : 0;
                return (
                  <tr key={row.key}>
                    <th scope="row">{row.label}</th>
                    <td className="num tabular">{fmtInt(row.tokens, lang)}</td>
                    <td className="num tabular">{fmtPct(pct)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </details>
    </section>
  );
}
