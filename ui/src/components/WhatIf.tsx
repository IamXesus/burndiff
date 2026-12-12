import { useMemo, useState } from "react";
import type { TraceNode } from "../api";
import { fmtInt, fmtUsd } from "../format";
import { DASHBOARD, type Lang } from "../i18n";
import { simulate } from "../whatIf";
import { Verification } from "./Verification";

export function WhatIf({ runIds, all, lang, jump }: { runIds: number[]; all: TraceNode[]; lang: Lang; jump: (id: string) => void }) {
  const [cap, setCap] = useState("");
  const [dedupe, setDedupe] = useState(false);
  const ru = lang === "ru";
  const t = DASHBOARD[lang];
  const limit = cap ? Number(cap) : null;
  const invalid = limit != null && (!Number.isSafeInteger(limit) || limit < 0);
  const result = useMemo(() => simulate(all, invalid ? null : limit, dedupe), [all, invalid, limit, dedupe]);
  const { baseline, forecast, omitted, unknown, unpricedForecast, changes, included } = result;
  const saved = baseline.total - forecast.total;
  const missing = ru ? "Неизвестно" : "Unknown";
  return <section className="xray what-if">
    <div className="scenario-controls">
      <label>{ru ? "Лимит токенов на результат" : "Token cap per result"}
        <input type="number" min="0" step="1" placeholder={ru ? "Без лимита" : "No cap"} value={cap}
          aria-invalid={invalid} onChange={event => setCap(event.target.value)} /></label>
      <label><input type="checkbox" checked={dedupe} onChange={event => setDedupe(event.target.checked)} />
        {ru ? "Убрать повторы чтений" : "Remove duplicate reads"}</label>
      <button className="quiet-button" type="button" onClick={() => { setCap(""); setDedupe(false); }}>
        {ru ? "Сбросить" : "Reset"}</button>
    </div>
    {invalid ? <p role="alert">{ru ? "Введите целое число от нуля." : "Enter a nonnegative integer."}</p> : !included ?
      <p role="status">{ru ? "Недостаточно данных о расходе." : "Not enough usage data."}</p> : <>
      <h2 role="status">{saved ? (ru ? `На ≈${fmtInt(saved, lang)} токенов входа меньше` : `≈${fmtInt(saved, lang)} fewer input tokens`)
        : ru ? "Расход не меняется" : "No change in usage"}</h2>
      <table><thead><tr><th>{ru ? "Расход" : "Usage"}</th><th>{ru ? "База" : "Baseline"}</th><th>{ru ? "Прогноз" : "Forecast"}</th></tr></thead>
        <tbody>
          <tr><th scope="row">{ru ? "Всего токенов" : "Total tokens"}</th><td>{fmtInt(baseline.total, lang)}</td><td>{fmtInt(forecast.total, lang)}</td></tr>
          <tr><th scope="row">{ru ? "Обычный вход" : "Regular input"}</th><td>{fmtInt(baseline.regular, lang)}</td><td>{fmtInt(forecast.regular, lang)}</td></tr>
          <tr><th scope="row">{ru ? "Из кэша" : "Cached input"}</th><td>{fmtInt(baseline.cached, lang)}</td><td>{fmtInt(forecast.cached, lang)}</td></tr>
          <tr><th scope="row">{ru ? "Стоимость прогона" : "Run cost"}</th>
            <td>{baseline.cost == null ? missing : fmtUsd(baseline.cost)}</td>
            <td>{forecast.cost == null ? missing : fmtUsd(forecast.cost)}</td></tr>
        </tbody>
      </table>
      {(unknown > 0 || unpricedForecast > 0) && <p>{ru ? "Ходов без цены (база / прогноз)" : "Unpriced turns (baseline / forecast)"}: {unknown} / {unknown + unpricedForecast}</p>}
    </>}
    {omitted > 0 && <p>{ru ? "Ходы с неполной статистикой исключены" : "Turns excluded for incomplete usage"}: {omitted}</p>}
    <p>{ru ? "Оценка без запуска модели. Качество ответа может измениться." : "Estimate only. No model is called. Answer quality may change."}</p>
    <details><summary>{ru ? "Допущения и исключения" : "Assumptions and exclusions"}</summary>
      <p>{ru ? "Лимит действует на успешные результаты с известным размером и сроком жизни. Повтор удаляется вместо ограничения, если совпадают путь, инструмент, аргументы и записанное содержимое, а первое чтение остаётся в контексте. Скрытые данные и фрагменты пакетных вызовов не доказывают совпадение."
        : "Only successful results with known size and lifetime are capped. A repeat is removed instead of capped if the path, tool, arguments and recorded content match and the original stays in context. Redacted data and batch fragments are not proof."}</p>
      <p>{ru ? "Каждый ход учитывает активные блоки до сжатия в своей сессии. Долю сокращения считаем от большей из двух величин: записанного входа и суммы блоков. Обычный и кэшированный вход сокращаем пропорционально. Запись в кэш, ответ модели и тариф хода не меняем."
        : "Each turn counts live blocks within its session until compaction. Reductions use the larger of recorded input and reconstructed blocks. Regular and cached input shrink proportionally. Cache writes, model output and the original price tier stay fixed."}</p>
    </details>
    {!invalid && changes.length > 0 && <><Verification runIds={runIds} result={result} cap={limit} dedupe={dedupe} lang={lang} />
      <h2>{ru ? "Изменённые результаты · прямые токены" : "Affected results · direct tokens"}</h2>
      {changes.map(({ op, turn, removed, repeat }) => <div key={op.id} className="scenario-source">
        <button type="button" className="quiet-button" onClick={() => jump(op.id)}>
          {t.session} {turn.session_id} · {t.turn} {turn.label} · {op.label} · −{fmtInt(removed, lang)} → {t.waterfall}</button>
        {repeat && <button type="button" className="quiet-button" onClick={() => jump(op.repeat_of!)}>{ru ? "Первое чтение" : "Original read"}</button>}
      </div>)}
    </>}
  </section>;
}
