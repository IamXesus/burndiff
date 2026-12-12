import type { Problem } from "../api";
import { fmtInt, fmtPct } from "../format";
import { bustReasonLabel, DASHBOARD, type Lang, observationLabel } from "../i18n";

export function EvidenceFacts({ item, lang }: { item: Problem; lang: Lang }) {
  const ru = lang === "ru";
  if (item.direct_tokens == null) return null;
  return <>
    {item.kind === "loop" && (ru ? `Дублей аргументов: ${item.duplicate_count}. Вызовов подряд: ${item.streak_length}. `
      : `Duplicate arguments: ${item.duplicate_count}. Streak: ${item.streak_length} calls. `)}
    {ru ? `Токенов в блоке: ${fmtInt(item.direct_tokens, lang)}, накоплено: ${fmtInt(item.tokens, lang)}.`
      : `Block: ${fmtInt(item.direct_tokens, lang)} tokens, cumulative: ${fmtInt(item.tokens, lang)}.`}
    {item.session_percent != null && (ru ? ` Доля сессии: ${fmtPct(item.session_percent)}.` : ` Session share: ${fmtPct(item.session_percent)}.`)}
    {!!item.saved_tokens && (ru ? ` Оценка экономии: ${fmtInt(item.saved_tokens, lang)} токенов.` : ` Estimated savings: ${fmtInt(item.saved_tokens, lang)} tokens.`)}
  </>;
}

export function ProblemText({ item, lang }: { item: Problem; lang: Lang }) {
  const ru = lang === "ru";
  const unknown = ru ? "Причина неизвестна." : "Reason unknown.";
  const tokens = item.tokens == null ? null : fmtInt(item.tokens, lang);
  if (["read", "loop", "output", "schema"].includes(item.kind)) return <>
    <strong>{observationLabel(item.reason, lang)}</strong> · <EvidenceFacts item={item} lang={lang} /></>;
  if (item.kind === "cache") return <>
    <strong>{ru ? "Падение кэша" : "Cache drop"}</strong> · {item.reason ? bustReasonLabel(item.reason, lang) : unknown}{" "}
    {tokens && (ru ? `Оценка потерь: ${tokens} токенов. ` : `Estimated loss: ${tokens} tokens. `)}
    {ru ? "Сравните префиксы в разделе «Различия кэша»." : "Compare prefixes in Cache Diff."}</>;
  if (item.kind === "estimate") return <>
    <strong>{ru ? "Эвристика · нагрузка на контекст" : "Heuristic · context cost"}</strong>{" "}
    {ru ? `Вклад с повторами: ≈${tokens} токенов. Проверьте, нужен ли блок на следующих шагах.`
      : `Estimated contribution including reuse: ${tokens} tokens. Check whether later turns need this block.`}</>;
  if (item.kind === "provider") return <>
    <strong>{ru ? "Запрос к модели" : "Model request"} · HTTP {item.code}</strong> {unknown}{" "}
    {ru ? "Запрос завершился ошибкой. Проверьте статус сервиса и доступ." : "The request failed. Check service status and access."}</>;
  return <><strong>{item.kind === "command" ? (ru ? "Сбой команды" : "Command failed") : (ru ? "Сбой инструмента" : "Tool failed")}</strong>{" "}
    {item.tool && <code>{item.tool} · </code>}
    {item.code != null && (ru ? `Код выхода: ${item.code}. ` : `Exit code: ${item.code}. `)}{unknown}{" "}
    {ru ? "Результат не подтверждён. Проверьте входные данные и права доступа." : "Result unconfirmed. Check inputs and permissions."}</>;
}

export function Problems({ items, lang, jump }: { items?: Problem[]; lang: Lang; jump?: (id: string) => void }) {
  const t = DASHBOARD[lang];
  if (!items?.length) return null;
  function row(item: Problem) {
    const label = `${jump ? "" : `${t.run} #${item.run_id} · `}${t.session} ${item.session_id} · ${t.turn} ${item.number} → ${jump ? t.waterfall : t.replay}`;
    return <div className="problem" key={`${item.run_id}:${item.target}:${item.kind}`}>
      <div><ProblemText item={item} lang={lang} /></div>
      {jump ? <button type="button" className="quiet-button" onClick={() => jump(item.target)}>{label}</button>
        : <a href={`#runs/${item.run_id}/${item.target}`}>{label}</a>}
    </div>;
  }
  return <section className="problems panel">
    <h2>{lang === "ru" ? "Что проверить" : "What to check"}</h2>
    {row(items[0])}
    {items.length > 1 && <details><summary>{lang === "ru" ? "Ещё" : "More"} · {items.length - 1}</summary>{items.slice(1).map(row)}</details>}
  </section>;
}
