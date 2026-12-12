import type { Overview, Problem, ProblemGroup } from "../api";
import { fmtInt, fmtTok, fmtUsd } from "../format";
import { bustReasonLabel, DASHBOARD, formatRunsCount, type Lang, observationLabel } from "../i18n";
import { EvidenceFacts } from "./Problems";
import "./improvements.css";

function title({ kind, code, reason, tool }: Problem, lang: Lang) {
  const ru = lang === "ru";
  if (kind === "estimate") return ru ? "Старая оценка без указания причины" : "Earlier estimate without a recorded cause";
  if (kind === "cache") return reason ? bustReasonLabel(reason, lang) : (ru ? "Падение кэша" : "Cache drop");
  if (kind === "provider") return `${ru ? "Ошибка запроса к модели" : "Model request failed"} · HTTP ${code}`;
  if (kind !== "command" && kind !== "tool") return observationLabel(reason, lang);
  const label = kind === "command" ? (ru ? "Сбой команды" : "Command failed") : (ru ? "Сбой инструмента" : "Tool failed");
  return [label, tool, code != null && `${ru ? "код" : "exit"} ${code}`].filter(Boolean).join(" · ");
}

export function Improvements({ data, lang }: { data: Overview; lang: Lang }) {
  const ru = lang === "ru";
  const t = DASHBOARD[lang];
  const groups = data.problem_groups ?? [];
  const totals = data.totals;
  if (!totals.runs) return null;
  function example(item: Problem) {
    return <div key={item.run_id}>
      <a href={`#runs/${item.run_id}/${item.target}`}>
        {t.run} #{item.run_id} · {t.session} {item.session_id} · {t.turn} {item.number} →</a>
      {item.direct_tokens != null && <p><EvidenceFacts item={item} lang={lang} /></p>}
    </div>;
  }
  function row(group: ProblemGroup) {
    const [first, ...others] = group.examples;
    return <article key={JSON.stringify([first.kind, first.tool, first.code, first.reason])}>
      <div className="reach"><strong>{fmtInt(group.runs, lang)} {ru ? "из" : "of"} {fmtInt(totals.runs, lang)}</strong> {ru ? "прогонов" : "runs"}</div>
      <div>
        <small>{first.kind === "estimate" ? (ru ? "Гипотеза" : "Hypothesis") : (ru ? "Наблюдение" : "Observed")} · {ru ? "событий" : "events"}: {fmtInt(group.events, lang)}</small>
        <h2>{title(first, lang)}</h2>
        <div className="actions">
          {example(first)}
          {!!others.length && <details><summary>{ru ? "Другие примеры" : "More examples"} · {others.length}</summary>
            {others.map(example)}
          </details>}
        </div>
      </div>
    </article>;
  }
  return <div className="improvements">
    <p>{formatRunsCount(totals.runs, lang)} · {t.turns}: {fmtInt(totals.turns, lang)} · {t.tokens}: {fmtTok(totals.total_tokens)} · {t.spend}: {fmtUsd(totals.cost_usd)}
      {!!totals.unpriced_turns && ` (${t.unpriced}: ${fmtInt(totals.unpriced_turns, lang)})`}</p>
    {data.legacy_estimates && <p>{ru ? "Часть оценок рассчитана по старым правилам. Для обновления выполните burndiff materialize." : "Some estimates use earlier rules. Run burndiff materialize to update them."}</p>}
    {groups.length ? <section className="panel signals">{groups.slice(0, 3).map(row)}
      {groups.length > 3 && <details><summary>{ru ? "Другие наблюдения" : "More observations"} · {groups.length - 3}</summary>{groups.slice(3).map(row)}</details>}
    </section> : <p>{ru ? "В выбранных данных не нашли известных признаков проблем. Это не проверка качества работы." : "No known signals found. This is not a quality check."}</p>}
  </div>;
}
