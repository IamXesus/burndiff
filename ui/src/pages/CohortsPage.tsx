import { useState } from "react";
import { type Cohort, type Cohorts, useResource } from "../api";
import { ReadError } from "../components/ReadError";
import { Snapshot } from "../components/Snapshot";
import { fmtInt, fmtSignedUsd, fmtUsd } from "../format";
import { DASHBOARD, type Lang } from "../i18n";

const sides = ["a", "b"] as const;
const filters = ["source", "model", "project", "config"] as const;

export function CohortsPage({ lang }: { lang: Lang }) {
  const ru = lang === "ru";
  const text = DASHBOARD[lang];
  const labels = { source: text.source, model: text.model, project: ru ? "Проект" : "Project", config: ru ? "Конфигурация" : "Configuration" };
  const [draft, setDraft] = useState(new URLSearchParams());
  const [query, setQuery] = useState("");
  const result = useResource<Cohorts>(`/api/cohorts${query ? `?${query}` : ""}`);
  const data = result.status === "ready" ? result.data : null;
  const changed = query !== draft.toString();
  function control(name: string) {
    return { name, value: draft.get(name) ?? "", onChange(event: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) {
      const next = new URLSearchParams(draft);
      if (event.target.value) next.set(name, event.target.value);
      else next.delete(name);
      setDraft(next);
    } };
  }
  return <section className="cohorts">
    <p>{ru ? "Выберите ходы для каждой группы. Даты включают весь день по UTC. Без фильтров учитываются все прогоны, включая фоновые."
      : "Select turns for each group. Dates include the full UTC day. Without filters, all runs count, including background runs."}</p>
    <form aria-label={text.cohorts} onSubmit={event => { event.preventDefault(); setQuery(draft.toString()); }}>
      <div className="cohort-pair">{sides.map(side => {
        const selected = data?.configs[draft.get(`${side}_config`) ?? ""];
        return <fieldset className="panel" key={side}>
          <legend>{ru ? "Выборка" : "Cohort"} {side.toUpperCase()}</legend>
          <div className="cohort-fields">
            <label>{ru ? "С" : "From"}<input type="date" {...control(`${side}_from`)} max={draft.get(`${side}_to`) || undefined} /></label>
            <label>{ru ? "По" : "Through"}<input type="date" {...control(`${side}_to`)} min={draft.get(`${side}_from`) || undefined} /></label>
            {filters.map(key => {
              const field = control(`${side}_${key}`);
              const options = data?.facets[key] ?? [];
              return <label key={key}>{labels[key]}<select {...field}>
                <option value="">{text.all}</option>
                {field.value && !options.includes(field.value) && <option>{field.value}</option>}
                {options.map(value => {
                  return <option key={value} value={value}>{key === "config" ? value.slice(0, 10)
                    : key === "project" ? value.slice(0, 13) : value}</option>;
                })}
              </select></label>;
            })}
          </div>
          {selected && <Snapshot facts={selected} lang={lang} configOnly />}
        </fieldset>;
      })}</div>
      {data?.limited && <p>{ru ? "Списки ограничены 100 самыми частыми значениями. Итоги включают все совпадения."
        : "Lists show the 100 most common values. Totals include all matches."}</p>}
      <div className="cohort-actions">
        <button type="submit" disabled={!changed}>{ru ? "Сравнить выборки" : "Compare cohorts"}</button>
        <button type="button" onClick={() => { setDraft(new URLSearchParams()); setQuery(""); }}>{ru ? "Сбросить" : "Reset"}</button>
      </div>
    </form>
    {result.status === "error" && <ReadError area={text.cohorts} error={result} lang={lang} />}
    {result.status === "loading" && <p role="status">{text.loading}</p>}
    {data && !changed && <Results data={data} lang={lang} />}
  </section>;
}

function Results({ data, lang }: { data: Cohorts; lang: Lang }) {
  const ru = lang === "ru";
  const number = new Intl.NumberFormat(lang, { maximumFractionDigits: 2 });
  const notes: Record<string, string> = {
    overlap: ru ? `Общих сессий: ${data.overlap}.` : `Shared sessions: ${data.overlap}.`,
    small: ru ? "В одной из групп меньше пяти сессий." : "At least one group has fewer than five sessions.",
    models: ru ? "Модели различаются или неизвестны." : "Models differ or are unknown.",
    sources: ru ? "В выборках разные источники." : "The comparison mixes sources.",
    estimated: ru ? "Часть токенов оценена." : "Some token counts are estimates.",
    pricing: ru ? "Стоимость на сессию доступна только при полном покрытии ценами." : "Cost per session requires full price coverage.",
    metadata: ru ? "Не у всех ходов известны проект и конфигурация." : "Some turns lack project or configuration data.",
  };
  function row(label: string, value: (sample: Cohort) => number | null, kind: "average" | "usd" | "total" | "known" = "total") {
    const left = value(data.a), right = value(data.b);
    const delta = left === null || right === null ? null : right - left;
    return <tr key={label}>
      <th scope="row">{label}</th>
      {[left, right].map((item, index) => <td key={index}>{kind === "usd" || kind === "known" ? fmtUsd(item) : item === null ? "—" : number.format(item)}</td>)}
      <td>{kind === "usd" ? fmtSignedUsd(delta) : kind === "average" && delta !== null ? `${delta > 0 ? "+" : ""}${number.format(delta)}` : ""}</td>
    </tr>;
  }
  return <section className="cohort-results panel">
    {(!data.a.sessions || !data.b.sessions) && <p role="status">{ru ? "В одной из выборок нет ходов. Расширьте период или снимите фильтры." : "A cohort has no matching turns. Widen the date range or clear filters."}</p>}
    <table>
      <caption>{ru ? "Сравнение на сессию" : "Per-session comparison"}</caption>
      <thead><tr><th scope="col">{ru ? "Показатель" : "Metric"}</th><th scope="col">A</th><th scope="col">B</th><th scope="col">B − A</th></tr></thead>
      <tbody>
        {row(ru ? "Сессии" : "Sessions", sample => sample.sessions)}
        {row(DASHBOARD[lang].turns, sample => sample.turns)}
        {row(ru ? "Токены / сессия" : "Tokens / session", sample => sample.tokens_per_session, "average")}
        {row(ru ? "Ходы / сессия" : "Turns / session", sample => sample.turns_per_session, "average")}
        {row(ru ? "Стоимость / сессия" : "Cost / session", sample => sample.usd_per_session, "usd")}
        <tr><th scope="row">{ru ? "Ходы с ценой" : "Priced turns"}</th>{sides.map(side => <td key={side}>{fmtInt(data[side].priced, lang)} / {fmtInt(data[side].turns, lang)}</td>)}<td /></tr>
        {row(ru ? "Известная стоимость" : "Known cost", sample => sample.known_usd, "known")}
        {row(ru ? "Без проекта" : "Missing project", sample => sample.missing_project)}
        {row(ru ? "Без конфигурации" : "Missing configuration", sample => sample.missing_config)}
        {row(ru ? "Исключено фильтрами" : "Filtered out", sample => sample.excluded.filtered)}
        {row(ru ? "Исключено: нет данных для фильтра" : "Excluded: missing filter data", sample => sample.excluded.missing)}
        {row(ru ? "Исключено: неполный учёт" : "Excluded: truncated usage", sample => sample.excluded.truncated)}
      </tbody>
    </table>
    <p role="status">{data.warnings.map(code => notes[code]).join(" ")}</p>
    <p>{ru ? `До фильтрации исключено копий Codex: ${data.copies}. Средние учитывают только выбранные ходы. Разница не доказывает влияние конфигурации.`
      : `Codex copies excluded before filtering: ${data.copies}. Averages cover selected turns only. Differences do not establish causation.`}</p>
  </section>;
}
