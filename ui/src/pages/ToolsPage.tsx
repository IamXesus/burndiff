import { useEffect, useRef, useState } from "react";
import { type Filters, type ToolProfile, type ToolStats, filterQuery, useResource } from "../api";
import { ReadError } from "../components/ReadError";
import { fmtInt } from "../format";
import { DASHBOARD, type Lang } from "../i18n";

const labels = {
  en: {
    intro: "Select a tool to open examples in Session Replay. Sizes are in tokens.",
    tool: "Tool", calls: "Calls", results: "Matched results", errors: "Errors / known outcomes",
    mean: "Mean output", direct: "Direct", context: "In context", examples: "Examples",
    other: "Other tools", unknown: "Unknown tool", incomplete: "Turns with incomplete data",
    empty: "No tool events recorded for these filters.", matched: "Result", missing: "No result", unmatched: "No call",
    measured: "Measured outputs", reconstructed: "Reconstructed outputs", orphan: "Results without a call",
    note: "Direct counts each measured output once. In context estimates its contribution across selected turns, including repeats. Errors count failed calls once; calls without a known outcome are excluded from the denominator.",
  },
  ru: {
    intro: "Выберите инструмент, чтобы открыть примеры в хронологии сессии. Размеры указаны в токенах.",
    tool: "Инструмент", calls: "Вызовы", results: "С результатом", errors: "Ошибки / известные исходы",
    mean: "Средний вывод", direct: "Напрямую", context: "В контексте", examples: "Примеры",
    other: "Прочие инструменты", unknown: "Неизвестный инструмент", incomplete: "Ходы с неполными данными",
    empty: "По этим фильтрам нет записанных событий инструментов.", matched: "Результат", missing: "Нет результата", unmatched: "Нет вызова",
    measured: "Измерено результатов", reconstructed: "Восстановлено в контексте", orphan: "Результаты без вызова",
    note: "Прямой вклад учитывает каждый измеренный результат один раз. Вклад в контекст — оценка по выбранным ходам с учётом повторов. Ошибка вызова считается один раз. В знаменателе только вызовы с известным исходом.",
  },
};

function ToolRow({ item, lang, headings }: { item: ToolStats; lang: Lang; headings: string[] }) {
  const t = DASHBOARD[lang];
  const text = labels[lang];
  const [open, setOpen] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const first = useRef<HTMLAnchorElement>(null);
  useEffect(() => { if (open) first.current?.focus(); }, [open]);
  const name = item.tool === "other" || item.tool === "unknown" ? text[item.tool] : item.tool;
  const outputs = item.matched_results + item.unmatched_results;
  const partial = item.known_outcomes !== item.calls || item.matched_results !== item.calls ||
    item.unmatched_results > 0 || item.sized_results !== outputs || item.context_results !== outputs;
  const count = (value: number | null) => fmtInt(value, lang);
  const metrics = [count(item.calls), count(item.matched_results),
    item.known_outcomes ? `${count(item.errors)} / ${count(item.known_outcomes)}` : "—",
    item.mean_tokens?.toLocaleString(lang, { maximumFractionDigits: 1 }) ?? "—", count(item.p95_tokens),
    count(item.direct_tokens), count(item.context_tokens)];
  return <tbody onKeyDown={event => {
    if (open && event.key === "Escape") {
      setOpen(false);
      trigger.current?.focus();
    }
  }}>
    <tr>
      <th scope="row">
        <button ref={trigger} type="button" aria-expanded={open} onClick={() => setOpen(!open)}>
          <span aria-hidden="true">{open ? "▾" : "▸"}</span> {name}
        </button>
        {partial && <span className="badge amber">{t.partial}</span>}
      </th>
      {metrics.map((value, index) => <td key={headings[index]} data-label={headings[index]} className="num">{value}</td>)}
    </tr>
    {open && <tr><td className="tool-examples" colSpan={8}>
      <p>{text.orphan}: {count(item.unmatched_results)} · {text.measured}: {count(item.sized_results)} / {count(outputs)} · {text.reconstructed}: {count(item.context_results)} / {count(outputs)}</p>
      <ul aria-label={`${text.examples}: ${name}`}>
        {item.examples.map((example, index) => <li key={`${example.run_id}:${example.target}`}>
          <a ref={index === 0 ? first : undefined} href={`#runs/${example.run_id}/${example.target}`}>
            {t.run} #{example.run_id} · {t.turn} {example.number} · {t.op} {Number(example.target.split(":")[2]) + 1} ↗
          </a>
          <span>{text[example.status]}{example.tokens !== null && ` · ${t.tokens}: ${count(example.tokens)}`}</span>
          {example.is_error && <span className="badge amber">{t.error}</span>}
        </li>)}
      </ul>
    </td></tr>}
  </tbody>;
}

export function ToolsPage({ filters, lang, onClear }: { filters: Filters; lang: Lang; onClear: () => void }) {
  const t = DASHBOARD[lang];
  const text = labels[lang];
  const result = useResource<ToolProfile>(`/api/tools?${filterQuery(filters)}`);
  const data = result.status === "ready" ? result.data : null;
  const headings = [text.calls, text.results, text.errors, text.mean, "p95", text.direct, text.context];
  return <div className="screen tools">
    <header className="screen-heading"><h1>{t.tools}</h1><p>{text.intro}</p></header>
    {result.status === "loading" && <p role="status">{t.loading}</p>}
    {result.status === "error" && <ReadError error={result} lang={lang} area={t.tools} />}
    {data && <>
      <section className="panel" aria-label={t.tools}>
        <div className="tools-coverage" role="status">
          {t.turns}: {fmtInt(data.turns, lang)}
          {data.incomplete_turns > 0 && <span className="badge amber">{text.incomplete}: {fmtInt(data.incomplete_turns, lang)}</span>}
        </div>
        {data.items.length === 0 ? <p className="empty-note">{text.empty} <button type="button" onClick={onClear}>{t.clear}</button></p> :
          <table className="data-table" aria-label={t.tools}>
            <thead><tr><th scope="col">{text.tool}</th>
              {headings.map(heading =>
                <th scope="col" className="num" key={heading}>{heading}</th>)}
            </tr></thead>
            {data.items.map(item => <ToolRow item={item} lang={lang} headings={headings} key={item.tool} />)}
          </table>}
      </section>
      {data.items.length > 0 && <p className="tools-note">{text.note}</p>}
    </>}
  </div>;
}
