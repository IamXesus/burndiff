import { ReadError } from "../components/ReadError";
import { Problems } from "../components/Problems";
import { Improvements } from "../components/Improvements";
import { useState } from "react";
import { type Filters, type Overview, filterQuery, useResource } from "../api";
import { TokenDonut } from "../components/TokenDonut";
import { TrendChart } from "../components/TrendChart";
import { fmtInt, fmtPct, fmtTok, fmtUsd, sessionLabel } from "../format";
import { COPY, DASHBOARD, type Lang, formatTurnsWord } from "../i18n";

export function OverviewPage({ filters, lang, emptyDatabase, onClear }: {
  filters: Filters; lang: Lang; emptyDatabase: boolean; onClear: () => void;
}) {
  const t = DASHBOARD[lang];
  const [sort, setSort] = useState<"cost" | "waste">("cost");
  const result = useResource<Overview>(`/api/overview?${filterQuery(filters)}`);
  if (emptyDatabase) {
    const copy = COPY[lang];
    return <div className="screen"><section className="panel empty-note">
      <h1>{copy.emptyTitle}</h1>
      <p>{copy.emptyBodyPrefix} <code>burndiff demo</code>{copy.emptyBodyMid1} <code>burndiff import</code>
        {copy.emptyBodyMid2} <code>burndiff proxy</code>.</p>
    </section></div>;
  }
  return (
    <div className="screen" onKeyDown={event => {
      if (event.key !== "Escape") return;
      const details = (event.target as HTMLElement).closest("details[open]");
      if (details instanceof HTMLDetailsElement) { details.open = false; details.querySelector("summary")?.focus(); }
    }}>
      <header className="screen-heading">
        <h1>{lang === "ru" ? "Что повторяется в прогонах?" : "What patterns stand out?"}</h1>
      </header>
      {result.status === "loading" && <p className="empty-note" role="status">{t.loading}</p>}
      {result.status === "error" && <ReadError error={result} lang={lang} area={t.overview} />}
      {result.status === "ready" && (() => {
        const { totals, top_runs, problem_runs, waste_summary, timeseries } = result.data;
        const top = sort === "cost" ? top_runs : problem_runs;
        return (
          <>
            {totals.runs === 0 && <div className="panel empty-note">
              {t.empty} <button type="button" onClick={onClear}>{t.clear}</button>
            </div>}
            {result.data.problem_groups ? <Improvements data={result.data} lang={lang} />
              : <Problems items={result.data.problems} lang={lang} />}
            <details className="advanced-report" open={!result.data.problem_groups}>
            <summary>{lang === "ru" ? "Расширенная аналитика · расход, кэш и стоимость" : "Advanced analytics · usage, cache and cost"}</summary>
            <section className="kpi-grid" aria-label={t.overview}>
              <article className="panel kpi"><span>{t.totalTokens}</span><strong>{fmtTok(totals.total_tokens)}</strong><small>{fmtInt(totals.turns, lang)} {formatTurnsWord(totals.turns, lang)}</small></article>
              <article className="panel kpi"><span>{t.cacheHit}</span><strong className="text-green">{fmtPct(totals.cache_hit_percent)}</strong><small>{fmtTok(totals.cached_tokens)} {t.cached.toLowerCase()}</small></article>
              <article className="panel kpi"><span>{t.spend}</span><strong>{fmtUsd(totals.cost_usd)}</strong><small>{totals.unpriced_turns ? `${t.unpriced} · ${fmtInt(totals.unpriced_turns, lang)}` : `${t.runs} · ${fmtInt(totals.runs, lang)}`}</small></article>
              <article className="panel kpi"><span>{t.busts}</span><strong className="text-amber">{fmtInt(totals.cache_busts_count, lang)}</strong><small>{fmtTok(totals.cache_bust_wasted_tokens)} {t.tokens.toLowerCase()}</small></article>
            </section>
            <div className="dashboard-charts">
              <TrendChart series={timeseries} hourly={filters.period === "24h"} lang={lang} />
              <TokenDonut totals={totals} lang={lang} />
            </div>
            <div className="dashboard-bottom">
              <section className="panel top-runs">
                <div className="panel-title"><h2>{t.topRuns}</h2>
                  <select aria-label={t.topRuns} value={sort} onChange={(e) => setSort(e.target.value as typeof sort)}>
                    <option value="cost">{t.highestCost}</option>
                    <option value="waste">{t.mostWaste}</option>
                  </select>
                </div>
                {top.length === 0 ? <p className="empty-note">{sort === "cost" ? t.empty : t.noRecorded}</p> : (
                  <div className="table-scroll">
                    <table className="data-table">
                      <thead><tr><th scope="col">{t.run}</th><th scope="col">{t.busts}</th>
                        <th scope="col">{t.waste}</th><th scope="col">{t.spend}</th></tr></thead>
                      <tbody>{top.map((run) => (
                        <tr key={run.id}><th scope="row"><a href={`#runs/${run.id}`}>{sessionLabel(run, lang)}</a></th>
                          <td>{fmtInt(run.cache_busts_count, lang)}</td><td>{fmtTok(run.waste_tokens)}</td>
                          <td>{fmtUsd(run.cost_usd)} {run.cost_partial && <span className="badge amber">{t.partial}</span>}</td></tr>
                      ))}</tbody>
                    </table>
                  </div>
                )}
              </section>
              <section className="panel waste-panel">
                <h2>{t.wasteTitle}</h2>
                <strong className="text-amber">{fmtTok(waste_summary.tokens)}</strong>
                <dl>
                  <div><dt>{t.savings}</dt><dd>{fmtUsd(waste_summary.cost_usd)} {waste_summary.cost_partial && <span className="badge amber">{t.partial}</span>}</dd></div>
                  <div><dt>{t.unpriced}</dt><dd>{fmtInt(waste_summary.unpriced_turns, lang)}</dd></div>
                </dl>
              </section>
            </div>
            </details>
          </>
        );
      })()}
    </div>
  );
}
