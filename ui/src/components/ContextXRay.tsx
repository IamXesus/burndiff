import { useRef, useState, type KeyboardEvent } from "react";
import { type ContextBlock, type TraceNode, type TurnContext, useResource } from "../api";
import { fmtInt } from "../format";
import { bustReasonLabel, DASHBOARD, type Lang } from "../i18n";
import { ReadError } from "./ReadError";

type Props = { runId: number; turnId: number; lang: Lang; replay?: () => void };

export function ReplayContext(props: Props) {
  const [open, setOpen] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  return <div className="replay-context" onKeyDown={event => {
    if (open && event.key === "Escape") {
      event.stopPropagation();
      setOpen(false);
      trigger.current?.focus();
    }
  }}>
    <button className="quiet-button" type="button" aria-expanded={open} ref={trigger} onClick={() => setOpen(!open)}>
      {open ? "−" : "+"} {DASHBOARD[props.lang].xray}
    </button>
    {open && <ContextRead {...props} replay={() => { setOpen(false); props.replay?.(); }} />}
  </div>;
}

export function ContextXRay({ runId, all, selected, lang, select, replay }: Omit<Props, "turnId"> & {
  all: TraceNode[]; selected: TraceNode | null; select: (id: string) => void;
}) {
  const t = DASHBOARD[lang];
  const turns = all.filter(item => item.type === "turn");
  const turn = turns.find(item => item.turn_id === selected?.turn_id) ?? turns[0];
  if (turn?.turn_id == null) return <p className="empty-note">{t.noPayload}</p>;
  return <div className="xray">
    <label>{t.turn} <select value={turn.id} onChange={event => select(event.target.value)}>
      {turns.map(item => <option key={item.id} value={item.id}>{t.session} {item.session_id} · {t.turn} {item.label}{item.is_compaction ? ` · ${t.compaction}` : ""}</option>)}
    </select></label>
    <ContextRead key={turn.id} runId={runId} turnId={turn.turn_id} lang={lang} replay={replay} />
  </div>;
}

export function ContextRead(props: Props) {
  const result = useResource<TurnContext>(`/api/runs/${props.runId}/context?turn_id=${props.turnId}`);
  const t = DASHBOARD[props.lang];
  if (result.status === "loading") return <p role="status">{t.loading}</p>;
  if (result.status === "error") return <ReadError error={result} area={t.xray} lang={props.lang} />;
  return <Composition {...props} data={result.data} />;
}

function closeDetail(event: KeyboardEvent) {
  if (event.key !== "Escape") return;
  const detail = (event.target as HTMLElement).closest("details[open]");
  if (detail instanceof HTMLDetailsElement) {
    event.stopPropagation();
    detail.open = false;
    detail.querySelector("summary")?.focus();
  }
}

function Composition({ data, lang, runId, replay }: Props & { data: TurnContext }) {
  const t = DASHBOARD[lang];
  const ru = lang === "ru";
  const { previous, input_tokens: input, cache, blocks } = data;
  const labels = {
    instructions: ru ? "Инструкции" : "Instructions", skills: ru ? "Навыки" : "Skills",
    messages: ru ? "Сообщения" : "Messages", results: ru ? "Результаты инструментов" : "Tool results",
    tool_call: t.tool_call, tool_schema: t.tool_schema, thinking: t.thinking, image: t.image,
    other: ru ? "Прочее" : "Other",
  };
  const change = ru ? { added: "Добавлен", retained: "Остался", removed: "Убран" }
    : { added: "Added", retained: "Retained", removed: "Removed" };
  const number = (value: number | null) => fmtInt(value, lang);
  const delta = input != null && previous?.input_tokens != null ? input - previous.input_tokens : null;
  const compare = previous && previous.source !== "unavailable" && data.source !== "unavailable";
  const active = blocks.filter(block => block.change !== "removed");
  const measured = active.filter(block => block.direct_tokens != null);
  const known = measured.reduce((total, block) => total + block.direct_tokens!, 0);
  const groups = new Map<ContextBlock["category"], ContextBlock[]>();
  for (const block of compare ? blocks : active) {
    const entries = groups.get(block.category) ?? [];
    entries.push(block);
    groups.set(block.category, entries);
  }
  return <section className="context-view" aria-label={t.xray} onKeyDown={closeDetail}>
    <p><strong>{data.source === "archive" ? (ru ? "Архив запроса" : "Archived request")
      : data.source === "reconstruction" ? (ru ? "Реконструкция по импорту" : "Reconstructed from import")
      : (ru ? "Состав запроса недоступен" : "Request composition unavailable")}</strong> · {ru
      ? "Размеры блоков оценочные. Повторная передача не означает потери."
      : "Block sizes are estimates. Reuse does not imply waste."}</p>
    <dl className="context-stats">
      <div><dt>{t.input}{data.usage_source === "estimated" && (ru ? " (оценка)" : " (estimate)")}</dt><dd>{number(input)}</dd></div>
      <div><dt>{ru ? "Изменение входа" : "Input change"}</dt><dd>{delta != null && delta > 0 && "+"}{number(delta)}</dd></div>
      <div><dt>{ru ? "По блокам" : "Sized blocks"}</dt><dd>{measured.length ? `≈${number(known)}` : "—"}</dd></div>
      <div><dt>{ru ? "Не учтено" : "Unattributed"}</dt><dd>{input == null || known > input ? "—" : number(input - known)}</dd></div>
    </dl>
    {previous ? <p>{ru ? "Предыдущий ход сессии" : "Previous turn in session"}: {" "}
      <a href={`#runs/${runId}/turn:${previous.id}`} onClick={replay}>{t.turn} {previous.number}</a> ({previous.usage_source === "estimated" && "≈"}{number(previous.input_tokens)})
      {" → "}{t.turn} {data.number} ({number(input)})</p> : <p>{ru ? "Первый записанный ход сессии." : "First recorded turn in this session."}</p>}
    {data.compactions.length > 0 && <p>{t.compaction}: {data.compactions.map(turn => turn.id === data.id
      ? <strong key={turn.id}>{t.turn} {turn.number} · {ru ? "начало нового интервала" : "new interval"} </strong>
      : <a key={turn.id} href={`#runs/${runId}/turn:${turn.id}`} onClick={replay}>{t.turn} {turn.number}</a>)}</p>}
    {input != null && known > input && <p>{ru ? "Оценка выше входа. Остаток неизвестен." : "Estimate exceeds input. Remainder unknown."}</p>}
    {active.length !== measured.length && <p>{ru ? "Блоки без размера не входят в сумму" : "Unsized blocks excluded"}: {active.length - measured.length}</p>}
    <h3>{ru ? "Кэш · токены" : "Cache · tokens"}</h3>
    <p>{ru ? "Чтение" : "Read"}: {previous && `${number(cache.previous_read)} → `}{number(cache.read)} · {ru ? "Запись" : "Write"}: {previous && `${number(cache.previous_write)} → `}{number(cache.write)}</p>
    <p>{cache.confirmed ? <strong>{ru ? "Подтверждённая потеря" : "Confirmed loss"}: {number(cache.lost)}</strong>
      : cache.read == null ? (ru ? "Нет измерений кэша" : "Cache not measured") : (ru ? "Потеря не подтверждена" : "No confirmed loss")}
      {cache.reason ? ` · ${bustReasonLabel(cache.reason, lang)}` : cache.confirmed && (ru ? " · Причина неизвестна" : " · Cause unknown")}
      {cache.section && <> · {ru ? "Изменён раздел" : "Changed section"}: <code>{cache.section}</code></>}</p>
    {cache.confirmed && cache.previous_read != null && cache.previous_write != null && <p>{ru ? "Чтение и запись на прошлом ходе → чтение сейчас" : "Previous read + write → current read"}: {number(cache.previous_read + cache.previous_write)} → {number(cache.read)}</p>}
    <h3>{ru ? "Состав · токены" : "Composition · tokens"}</h3>
    {!active.length && <p>{ru ? "Блоки входа не найдены." : "No input blocks recorded."}</p>}
    {!active.some(block => block.category === "tool_schema") && <p>{ru ? "Схемы не записаны. Это не значит, что инструменты не использовались."
      : "No schemas recorded. This does not mean tools were unused."}</p>}
    {groups.size > 0 && <p>{ru ? "Указаны первый и последний ход блока. Без ID совпадения оценочные. Повторы — токены повторных передач за этот интервал, а не новые вызовы."
      : "Ranges show first and last turns. Matches without IDs are estimates. Repeats are tokens sent again in that interval, not new calls."}</p>}
    {[...groups].map(([category, entries]) => {
      const live = entries.filter(block => block.change !== "removed");
      const total = live.some(block => block.direct_tokens == null) ? null : live.reduce((sum, block) => sum + block.direct_tokens!, 0);
      const added = live.filter(block => block.change === "added").length;
      const changed = entries.filter(block => block.change !== "retained");
      const difference = changed.some(block => block.direct_tokens == null) ? null : changed.reduce((sum, block) =>
        sum + (block.change === "added" ? 1 : -1) * block.direct_tokens!, 0);
      return <details key={category}>
        <summary><strong>{labels[category]} · {number(total)}</strong>{compare && <span>Δ {difference != null && difference > 0 && "+"}{number(difference)} · {ru ? "Блоки" : "Blocks"}: +{added} / −{entries.length - live.length}</span>}</summary>
        {entries.map(block => <div key={block.target} className="context-block">
          <a href={`#runs/${runId}/${block.target}`} onClick={replay}>{t.turn} {block.first}–{block.last} · {block.tool && `${block.tool} · `}{t.replay} #{Number(block.target.split(":")[2]) + 1}</a>
          {compare && <span>{change[block.change]}</span>}
          <span>{ru ? "Размер" : "Direct"}: {number(block.direct_tokens)}</span>
          <span>{ru ? "Повторы" : "Repeats"}: {number(block.repeat_tokens)}</span>
        </div>)}
      </details>;
    })}
    <CapSimulation blocks={active} lang={lang} />
  </section>;
}

function CapSimulation({ blocks, lang }: { blocks: ContextBlock[]; lang: Lang }) {
  const [cap, setCap] = useState("2000");
  const limit = Number(cap);
  const ru = lang === "ru";
  const eligible = blocks.filter(block => block.can_cap && block.direct_tokens != null);
  const reduction = eligible.reduce((sum, block) => sum + Math.max(0, block.direct_tokens! - limit), 0);
  return <details>
    <summary>{ru ? "Симуляция: ограничить результаты на этом ходе" : "Simulate a result cap for this turn"}</summary>
    <div className="scenario-controls"><label>{ru ? "Токенов на результат" : "Tokens per result"}
      <input type="number" min="0" step="1" value={cap} onChange={event => setCap(event.target.value)} /></label></div>
    <p role="status">{!cap || !Number.isSafeInteger(limit) || limit < 0 ? (ru ? "Введите целое число от нуля." : "Enter a nonnegative integer.")
      : !eligible.length ? (ru ? "Нет успешных результатов с известным размером для оценки." : "No successful results with a known size to simulate.")
      : !reduction ? (ru ? "Без изменений: все учтённые результаты укладываются в лимит." : "No change: all eligible results fit the cap.")
      : ru ? `Блоки на этом ходе стали бы короче примерно на ${fmtInt(reduction, lang)} токенов.` : `Blocks on this turn would shrink by about ${fmtInt(reduction, lang)} tokens.`}</p>
    <p>{ru ? "Локальная оценка, не экономия по счёту. Модель не запускается." : "Local estimate, not billed savings. No model is called."}</p>
  </details>;
}
