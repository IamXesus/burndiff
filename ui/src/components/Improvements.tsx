import { useState } from "react";
import { filterQuery, type Filters, type Overview, type Problem, type ProblemGroup, useResource } from "../api";
import { fmtInt } from "../format";
import { bustReasonLabel, formatRunsCount, type Lang, safeStorageGet } from "../i18n";
import { ReadError } from "./ReadError";
import "./improvements.css";

type Signal = Pick<Problem, "kind" | "tool" | "code" | "reason">;
function signal({ kind, tool, code, reason }: Signal) {
  return { kind, tool, code, reason };
}

function advice(item: Signal, lang: Lang) {
  const ru = lang === "ru";
  const { kind, code, reason, tool } = item;
  if (kind === "estimate") return ru ? ["Контекст растёт из-за повторной передачи данных",
    "Проверьте, нужны ли агенту длинные ответы инструментов на следующих ходах. Это оценка, а не доказанная потеря.",
    "Сначала найди нужные строки. Покажи совпадения с небольшим контекстом, а полный вывод запрашивай только для проверки гипотезы. Не обрезай сообщения об ошибках."] :
    ["Earlier content keeps consuming context", "Check whether later turns need long tool results. This is an estimate, not proven waste.",
      "Find relevant lines first. Request nearby context and expand only to verify a hypothesis. Preserve error messages."];
  if (kind === "cache") return [
    (ru ? "Меньше данных берётся из кэша" : "Cache reuse dropped") + (reason ? ` · ${bustReasonLabel(reason, lang)}` : ""),
    ru ? "Сравните начало двух соседних запросов. Изменения инструкций и списка инструментов могут мешать повторному использованию кэша." : "Compare consecutive request prefixes. Changes to instructions or tools can prevent reuse.",
    reason === "ttl_expired" ? (ru ? "Сравните интервалы между вызовами и срок жизни кэша. Не добавляйте пустые вызовы для его продления." : "Check time between calls against cache lifetime. Avoid keep-alive calls.") :
      (ru ? "В шаблоне запроса оставьте постоянные инструкции и порядок инструментов в начале, а данные конкретной задачи перенесите в конец." : "Keep instructions and tool order stable at the start of the template. Put task-specific data last.")];
  if (kind === "provider") return [`${ru ? "Не удалось получить ответ модели" : "Model request failed"} · HTTP ${code}`,
    ru ? "Ответ не получен. Код HTTP не раскрывает точную причину." : "The request failed. The HTTP status alone does not establish why.",
    code === 429 ? (ru ? "Снизьте число параллельных вызовов. Учитывайте Retry-After перед повтором." : "Reduce concurrency and respect Retry-After.") :
      code && code >= 500 ? (ru ? "Проверьте доступность сервиса. Ограничьте число повторов и увеличивайте интервал между ними." : "Check service availability. Bound retries and back off.") :
        (ru ? "Проверьте доступ к модели и формат запроса. Не повторяйте неизменённый запрос до исправления." : "Check model access and request shape before retrying unchanged input.")];
  const title = kind === "command" ? (ru ? "Команда завершилась с ошибкой" : "Command failed") : (ru ? "Инструмент сообщил об ошибке" : "Tool reported an error");
  return [[title, tool, code != null && `${ru ? "код" : "exit"} ${code}`].filter(Boolean).join(" · "),
    ru ? "Проверьте результат вызова. Ошибка отдельного шага не означает, что вся задача провалилась." : "Inspect the result. A failed operation does not imply a failed task.",
    code === 127 ? (ru ? "Перед запуском проверь наличие команды и PATH в рабочем окружении. Если команды нет, укажи недостающую зависимость." : "Check the executable and PATH first. Report missing dependencies.") :
      (ru ? "После ошибки проверь рабочий каталог, входные данные и сообщение инструмента. Не повторяй тот же вызов без изменения условий." : "After an error, check the working directory, inputs and tool message. Do not retry unchanged conditions.")];
}

const storageKey = "burndiff-experiment-v1";
const day = 86400000;
type Experiment = { start: number; filters: Filters; signal: Signal; events: number; turns: number };

function loadExperiment(): Experiment | null {
  try {
    const saved = JSON.parse(safeStorageGet(storageKey) ?? "null");
    return saved && Number.isFinite(saved.start) && Number.isSafeInteger(saved.turns) && saved.turns > 0 &&
      Number.isSafeInteger(saved.events) && typeof saved.filters?.source === "string" && typeof saved.filters.model === "string" &&
      typeof saved.filters.hideNoise === "boolean" && ["all", "24h", "7d", "30d"].includes(saved.filters.period) &&
      ["command", "tool", "cache", "estimate", "provider"].includes(saved.signal?.kind) &&
      [saved.signal.tool, saved.signal.reason].every(value => value == null || typeof value === "string") &&
      (saved.signal.code == null || Number.isInteger(saved.signal.code)) ? saved : null;
  } catch { return null; }
}

function Tracking({ test, lang, stop }: { test: Experiment; lang: Lang; stop: () => void }) {
  const ru = lang === "ru";
  const [now, setNow] = useState(Date.now);
  const ready = now >= test.start + day;
  const next = useResource<Overview>(ready ? `/api/overview?${filterQuery({ ...test.filters, period: "24h" })}` : null);
  const [title, , change] = advice(test.signal, lang);
  const rate = (count: number, turns: number) => (100 * count / turns).toLocaleString(lang, { maximumFractionDigits: 2 });
  const scope = [test.filters.source, test.filters.model, test.filters.hideNoise ? (ru ? "без фоновых и одиночных" : "background and single turns hidden") : ""].filter(Boolean);
  const after = next.status === "ready" ? next.data : null;
  const count = after?.problem_groups?.find(group => JSON.stringify(signal(group.examples[0])) === JSON.stringify(test.signal))?.events ?? 0;
  return <section className="panel tracking" tabIndex={-1}>
    <h2>{ru ? "Эксперимент" : "Experiment"} · {title}</h2>
    <p>{change}</p>
    <p>{new Date(test.start).toLocaleString(lang)} · {scope.join(" · ") || (ru ? "Все прогоны" : "All runs")} · {ru ? "Только в этом браузере" : "This browser only"}</p>
    <strong>{ru ? "Событий на 100 ходов" : "Events per 100 turns"}: {rate(test.events, test.turns)} ({test.filters.period === "all" ? (ru ? "вся история" : "all time") : test.filters.period}, {fmtInt(test.turns, lang)} {ru ? "ходов" : "turns"})</strong>
    {!ready ? <p>{ru ? "Сравнение за последние сутки доступно с " : "Compare the latest 24 hours starting "}{new Date(test.start + day).toLocaleString(lang)}. <button className="quiet-button" onClick={() => setNow(Date.now())}>{ru ? "Проверить" : "Check"}</button></p>
      : next.status === "error" ? <ReadError area={title} error={next} lang={lang} /> : !after ? <p role="status">…</p>
      : !after.problem_groups || !after.totals.turns ? <p>{ru ? "За последние сутки недостаточно данных." : "Insufficient data for the latest 24 hours."}</p>
      : <p role="status">{ru ? "За последние сутки на 100 ходов" : "Latest 24 hours per 100 turns"}: <strong>{rate(count, after.totals.turns)}</strong> ({count} / {after.totals.turns}). {ru ? "Состав задач мог измениться. Сравнение не доказывает эффект правки." : "Task mix may differ. This does not prove causation."}</p>}
    <button className="quiet-button" onClick={stop}>{ru ? "Удалить эксперимент" : "Remove experiment"}</button>
  </section>;
}

export function Improvements({ data, filters, lang }: { data: Overview; filters: Filters; lang: Lang }) {
  const ru = lang === "ru";
  const [test, setTest] = useState(loadExperiment);
  const [failed, setFailed] = useState(false);
  const groups = data.problem_groups ?? [];
  function save(value: Experiment | null) {
    try {
      if (value) localStorage.setItem(storageKey, JSON.stringify(value));
      else localStorage.removeItem(storageKey);
      setTest(value);
      if (value) requestAnimationFrame(() => document.querySelector<HTMLElement>(".improvements .tracking")?.focus());
      setFailed(false);
    } catch { setFailed(true); }
  }
  function row(group: ProblemGroup) {
    const item = group.examples[0];
    const [title, explanation, change] = advice(item, lang);
    return <article key={JSON.stringify(signal(item))}>
      <div className="reach"><strong>{fmtInt(group.runs, lang)} {ru ? "из" : "of"} {fmtInt(data.totals.runs, lang)}</strong> {ru ? "прогонов" : "runs"}</div>
      <div>
        <small>{item.kind === "estimate" ? (ru ? "Гипотеза" : "Hypothesis") : (ru ? "Наблюдение" : "Observed")} · {ru ? "событий" : "events"}: {fmtInt(group.events, lang)}</small>
        <h2>{title}</h2><p>{explanation}</p>
        <div className="actions">
          <details><summary>{ru ? "Что изменить" : "Suggested change"}</summary>
            <p>{change}</p>
            {!test && data.totals.turns > 0 && <><p>{ru ? "Внесите изменение самостоятельно, затем сохраните текущую частоту для сравнения через сутки. Настройки агента не меняются." : "Apply the change yourself, then save the baseline for comparison in 24 hours. Agent settings are not changed."}</p>
              <button className="quiet-button" onClick={() => save({ start: Date.now(), signal: signal(item), events: group.events, turns: data.totals.turns, filters })}>{ru ? "Начать эксперимент" : "Start experiment"}</button></>}
          </details>
          <details><summary>{ru ? "Показать примеры" : "Show examples"}</summary>
            {group.examples.map(example => <a key={example.run_id} href={`#runs/${example.run_id}/${example.target}`}>
              {ru ? "Прогон" : "Run"} #{example.run_id} · {ru ? "ход" : "turn"} {example.number} →</a>)}
          </details>
        </div>
      </div>
    </article>;
  }
  return <div className="improvements" onKeyDown={event => {
    if (event.key !== "Escape") return;
    const details = (event.target as HTMLElement).closest("details[open]");
    if (details instanceof HTMLDetailsElement) { details.open = false; details.querySelector("summary")?.focus(); }
  }}>
    {failed && <p role="alert">{ru ? "Браузер не разрешил изменить локальные данные." : "Browser storage is not writable."}</p>}
    {test && <Tracking test={test} lang={lang} stop={() => save(null)} />}
    {data.totals.runs > 0 && <>
      <p>{formatRunsCount(data.totals.runs, lang)} · {ru ? "Сначала самые распространённые проблемы" : "Most widespread issues first"}</p>
      {groups.length ? <section className="panel signals">{groups.slice(0, 3).map(row)}
        {groups.length > 3 && <details><summary>{ru ? "Другие наблюдения" : "More observations"} · {groups.length - 3}</summary>{groups.slice(3).map(row)}</details>}
      </section> : <p>{ru ? "В выбранных данных не нашли известных признаков проблем. Это не проверка качества работы." : "No known signals found. This is not a quality check."}</p>}
    </>}
    <aside><a href="#outcomes">{ru ? "Сколько стоит выпущенная задача?" : "What does a shipped task cost?"}</a>
      <p>{ru ? "Сравните версии процесса с учётом ревью, доработок и QA. Нужны связанные задачи и подтверждения выпуска из Kandev. Фильтры обзора не применяются." : "Compare workflows including review, rework and QA. Requires linked Kandev tasks and verified releases. Overview filters do not apply."}</p></aside>
  </div>;
}
