import { useState } from "react";
import { type EvidencePage, type RunSummary, useResource } from "../api";
import { ContextRead } from "../components/ContextXRay";
import { ReadError } from "../components/ReadError";
import { sessionLabel } from "../format";
import { DASHBOARD, type Lang } from "../i18n";

type Selection = { id: number; target?: string; offset: number };

export function ContextPage({ runs, initial, lang }: { runs: RunSummary[]; initial?: Selection; lang: Lang }) {
  const t = DASHBOARD[lang];
  const ru = lang === "ru";
  const [selection, select] = useState<Selection | undefined>(() =>
    initial && runs.some(run => run.run_ids.includes(initial.id)) ? initial : undefined);
  const run = runs.find(item => selection && item.run_ids.includes(selection.id)) ?? runs.find(item => item.turns > 0);
  const offset = Math.floor((selection?.offset ?? 0) / 30) * 30;
  const query = selection?.target ? `target=turn:${selection.target.split(":")[1]}` : `offset=${offset}`;
  const evidence = useResource<EvidencePage>(run ? `/api/runs/${run.id}/evidence?${query}` : null);
  const page = evidence.status === "ready" ? evidence.data : null;
  const [turnId, setTurnId] = useState("");
  const turn = page?.turns.find(item => item.id === (turnId || page.target)) ?? page?.turns[0];
  function change(id: number, offset = 0) {
    setTurnId("");
    select({ id, offset });
  }
  return <div className="screen context-page">
    <header className="screen-heading"><h1>{t.contextView}</h1>
      <p>{ru ? "Состав запроса и изменения с прошлого хода. Здесь доступны все прогоны без фильтров обзора."
        : "Inspect a request and changes since the previous turn. All runs are available, regardless of Overview filters."}</p>
    </header>
    {!run ? <p className="panel empty-note">{t.emptyTrace} <a href="#overview">{t.overview}</a></p> : <section className="panel xray">
      <div className="context-pickers">
        <label>{t.run}<select title={sessionLabel(run, lang)} value={run.id} onChange={event => change(Number(event.target.value))}>
          {runs.map(item => <option key={item.id} value={item.id}>#{item.id} · {sessionLabel(item, lang)}</option>)}
        </select></label>
        {page && page.total > page.limit && <label>{ru ? "Диапазон" : "Range"}
          <select value={page.offset} onChange={event => change(run.id, Number(event.target.value))}>
            {Array.from({ length: Math.ceil(page.total / page.limit) }, (_, index) => index * page.limit).map(start =>
              <option key={start} value={start}>{start + 1}–{Math.min(start + page.limit, page.total)}</option>)}
          </select></label>}
        {turn && <label>{t.turn}<select value={turn.id} onChange={event => setTurnId(event.target.value)}>
          {page?.turns.map(item => <option key={item.id} value={item.id}>{t.session} {item.session_id} · {t.turn} {item.label}</option>)}
        </select></label>}
        {turn && <a href={`#runs/${run.id}/${turn.id}`}>{t.replay} →</a>}
      </div>
      {evidence.status === "loading" && <p role="status">{t.loading}</p>}
      {evidence.status === "error" && <ReadError error={evidence} lang={lang} area={t.turn} />}
      {page && !turn && <p role="status">{t.emptyTrace}</p>}
      {turn?.turn_id != null && <ContextRead key={turn.id} runId={run.id} turnId={turn.turn_id} lang={lang} />}
    </section>}
  </div>;
}
