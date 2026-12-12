import { useState } from "react";
import { useResource } from "../api";
import { fmtUsd } from "../format";
import type { Lang } from "../i18n";
import type { Tree } from "../pages/OutcomesPage";
import { revisions, verify, type Scenario } from "../verification";
import { ReadError } from "./ReadError";

export function Verification({ lang, ...scenario }: Scenario & { lang: Lang }) {
  const [open, setOpen] = useState(false);
  const [key, setKey] = useState("");
  const response = useResource<{ trees: Tree[] }>(open ? "/api/outcomes" : null);
  const ru = lang === "ru";
  const title = ru ? "Проверить результат по поставкам" : "Verify against deliveries";
  const groups = response.status === "ready" ? revisions(response.data.trees, scenario) : undefined;
  const after = groups?.groups.get(key);
  const report = groups && after && verify(groups.baseline, after, scenario);
  const text: Record<string, string> = ru ? {
    insufficient: "Недостаточно данных", regression: "Ухудшение", met: "Критерии выполнены", unchanged: "Экономии нет",
    small: "Менее 10 завершённых деревьев в группе", incomplete: "Неполные данные о расходах или результатах",
    profile: "Сборка, модель или усилие различаются либо неизвестны", order: "Порядок ревизий не подтверждён",
    acceptance: "Доля релизов снизилась", returns: "Доля возвратов выросла", cost: "Цена релиза выросла",
    instructions: "Инструкции", skills: "Навыки", tools: "Инструменты", delegation: "Делегирование",
    unknown: "нет данных", mixed: "разные значения", same: "без изменений", changed: "изменено",
  } : {
    insufficient: "Insufficient evidence", regression: "Regression", met: "Criteria met", unchanged: "No savings",
    small: "Fewer than 10 closed trees in a cohort", incomplete: "Incomplete cost or outcome data",
    profile: "Build, model or effort differs or is unknown", order: "Revision order not verified",
    acceptance: "Release rate fell", returns: "Return rate rose", cost: "Cost per release rose",
  };
  return <details className="verification" onToggle={event => setOpen(event.currentTarget.open)} onKeyDown={event => {
    if (event.key !== "Escape") return;
    event.stopPropagation();
    event.currentTarget.open = false;
    event.currentTarget.querySelector("summary")?.focus();
  }}>
    <summary>{title}</summary>
    {open && (response.status === "error" ? <ReadError area={title} error={response} lang={lang} /> :
      response.status !== "ready" ? <p role="status">{ru ? "Загрузка…" : "Loading…"}</p> :
      !groups?.groups.size ? <p role="status">{text.insufficient}. {ru ? "Нужна однозначная связь с базовой ревизией и другая ревизия того же процесса." : "Link this run to one baseline revision and import another revision of the same workflow."} <a href="#outcomes">{ru ? "Поставки" : "Deliveries"}</a></p> : <>
        <p>{ru ? "База" : "Baseline"}: {groups.baseline[0].workflow} / {groups.baseline[0].revision}</p>
        <label>{ru ? "Ревизия после изменения" : "Follow-up revision"} <select value={after ? key : ""} onChange={event => setKey(event.target.value)}>
          <option value="">{ru ? "Выберите ревизию" : "Select revision"}</option>
          {[...groups.groups].map(([id, items]) => <option key={id} value={id}>{items[0].revision}</option>)}
        </select></label>
        <p>{ru ? "От 10 завершённых деревьев в каждой группе при одинаковых условиях. Цена релиза должна снизиться, доля релизов — не снизиться, доля возвратов — не вырасти." : "At least 10 closed trees per cohort under matching conditions. Cost per release must fall, release rate must not fall and return rate must not rise."}</p>
        {report && <>
          <h2 role="status">{text[report.verdict]}</h2>
          {[...report.regressions, ...report.gaps].map(reason => <div key={reason} className="lab-warning">{text[reason]}</div>)}
          <p>{report.configuration.map(({ field, status }) => `${text[field] ?? field}: ${text[status] ?? status}`).join(" · ")}</p>
          <table><caption>{ru ? "Наблюдения по группам, не прогноз" : "Observed cohorts, not the forecast"}</caption>
            <thead><tr><th>{ru ? "Ревизия" : "Revision"}</th><th>{ru ? "Релизы" : "Releases"}</th><th>{ru ? "Возвраты" : "Returns"}</th><th>{ru ? "Оценка за релиз" : "Est. per release"}</th></tr></thead>
            <tbody>{[report.observed.baseline, report.observed.followUp].map((item, index) => <tr key={index}>
              <th scope="row">{index ? after?.[0].revision : groups.baseline[0].revision}</th>
              <td>{item.releases}/{item.closed}</td><td>{item.returned}/{item.classified}</td><td>{fmtUsd(item.usdPerRelease)}</td>
            </tr>)}</tbody>
          </table>
          <p>{ru ? "Разница за релиз (база минус новая группа)" : "Per-release difference (baseline minus follow-up)"}: {fmtUsd(report.observed.savedEstimatedUsdPerRelease)}</p>
          <p>{ru ? "Сравнение не доказывает применение сценария или причинную связь. В JSON нет названий, текстов и отпечатков. Ссылки локальные." : "Comparison does not prove adoption or causation. JSON excludes names, content and fingerprints. Links are local."}</p>
          <a download="verification.json" href={`data:application/json;charset=utf-8,${encodeURIComponent(JSON.stringify(report, null, 2))}`}>{ru ? "Скачать отчёт JSON" : "Download JSON report"}</a>
          {[report.observed.baseline, report.observed.followUp].map((item, index) => <p key={index}>{index ? after?.[0].revision : groups.baseline[0].revision}: {item.links.map(link => <a key={link} href={link}>#{link.slice(6)} </a>)}</p>)}
        </>}
      </>)}
  </details>;
}
