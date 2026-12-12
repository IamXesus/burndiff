import { ReadError } from "../components/ReadError";
import { useEffect, useMemo, useState } from "react";
import { type Filters, type RunSummary, filterQuery, useResource } from "../api";
import { fmtDate, fmtInt, fmtPct, fmtTok, fmtUsd, sessionLabel } from "../format";
import { DASHBOARD, type Lang, formatRunsCount, stageLabel } from "../i18n";

type SortKey = "label" | "turns" | "total_tokens" | "cache_hit_percent" | "cache_busts_count" | "cost_usd" | "last_turn_at";

export function RunsPage({ filters, lang, onClear }: { filters: Filters; lang: Lang; onClear: () => void }) {
  const t = DASHBOARD[lang];
  const [search, setSearch] = useState("");
  const [query, setQuery] = useState("");
  const [sort, setSort] = useState<{ key: SortKey; descending: boolean }>({ key: "last_turn_at", descending: true });
  useEffect(() => {
    const timer = window.setTimeout(() => setQuery(search), 160);
    return () => window.clearTimeout(timer);
  }, [search]);
  const result = useResource<RunSummary[]>(`/api/runs?${filterQuery(filters, query)}`);
  const data = result.status === "ready" ? result.data : null;
  const rows = useMemo(() => (data ? [...data] : []).sort((a, b) => {
    const left = sort.key === "label" ? sessionLabel(a, lang) : a[sort.key];
    const right = sort.key === "label" ? sessionLabel(b, lang) : b[sort.key];
    if (left == null) return right == null ? a.id - b.id : 1;
    if (right == null) return -1;
    const value = typeof left === "number" && typeof right === "number"
      ? left - right : String(left).localeCompare(String(right), lang);
    return value * (sort.descending ? -1 : 1);
  }), [data, sort, lang]);

  const heading = (key: SortKey, label: string) => (
    <th scope="col" aria-sort={sort.key === key ? (sort.descending ? "descending" : "ascending") : undefined}>
      <button type="button" onClick={() => setSort({ key, descending: sort.key === key ? !sort.descending : key !== "label" })}>
        {label} <span aria-hidden="true">{sort.key === key ? (sort.descending ? "↓" : "↑") : "↕"}</span>
      </button>
    </th>
  );
  return (
    <div className="screen">
      <header className="screen-heading"><h1>{t.runs}</h1><p>{t.runsIntro}</p></header>
      <section className="panel runs-panel" aria-label={t.runs}>
        <div className="runs-toolbar">
          <input type="search" aria-label={t.searchRuns} placeholder={t.searchRuns}
            value={search} onChange={(e) => setSearch(e.target.value)} />
          {data && <span role="status">{formatRunsCount(rows.length, lang)}</span>}
        </div>
        {result.status === "loading" && <p className="empty-note" role="status">{t.loading}</p>}
        {result.status === "error" && <ReadError error={result} lang={lang} area={t.runs} />}
        {data && (rows.length === 0 ? <p className="empty-note">
          {t.empty} <button type="button" onClick={() => { setSearch(""); setQuery(""); onClear(); }}>{t.clear}</button>
        </p> : (
          <div className="table-scroll" tabIndex={0} role="region" aria-label={t.runs}>
            <table className="data-table runs-table">
              <thead><tr>
                {heading("label", t.run)}<th scope="col">{t.source}</th><th scope="col">{t.stages}</th>
                {heading("turns", t.turns)}{heading("total_tokens", t.tokens)}
                {heading("cache_hit_percent", t.cacheHit)}{heading("cache_busts_count", t.busts)}
                {heading("cost_usd", t.spend)}{heading("last_turn_at", t.lastActivity)}
              </tr></thead>
              <tbody>{rows.map((run) => (
                <tr key={run.id}>
                  <th scope="row"><a className="run-link" href={`#runs/${run.id}`}>{sessionLabel(run, lang)}</a>
                    {run.models.length > 0 && <div className="badge-group model-badges">
                      {run.models.map((model) => <span className="badge" key={model}>{model}</span>)}
                    </div>}
                  </th>
                  <td><div className="badge-group">{run.sources.map((source) => <span className="badge blue" key={source}>{source}</span>)}</div></td>
                  <td><div className="badge-group">{run.stages.map((stage) => <span className="badge" key={stage}>{stageLabel(stage, lang)}</span>)}</div></td>
                  <td><span className="badge">{fmtInt(run.turns, lang)}</span></td>
                  <td>{fmtTok(run.total_tokens)}</td>
                  <td className="text-green">{fmtPct(run.cache_hit_percent)}</td>
                  <td>{run.cache_busts_count ? <span className="badge amber" title={`${fmtInt(run.cache_bust_wasted_tokens, lang)} ${t.tokens}`}>{fmtInt(run.cache_busts_count, lang)} · {fmtTok(run.cache_bust_wasted_tokens)}</span> : "—"}</td>
                  <td>{fmtUsd(run.cost_usd)} {run.cost_partial && <span className="badge amber">{t.partial}</span>}</td>
                  <td><time dateTime={run.last_turn_at ?? undefined}>{fmtDate(run.last_turn_at ?? run.started_at, lang)}</time></td>
                </tr>
              ))}</tbody>
            </table>
          </div>
        ))}
      </section>
    </div>
  );
}
