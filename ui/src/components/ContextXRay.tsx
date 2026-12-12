import type { TraceNode } from "../api";
import { fmtInt } from "../format";
import { DASHBOARD, type Lang } from "../i18n";

type Category = NonNullable<TraceNode["category"]>;

export function ContextXRay({ all, selected, lang, select, jump }: {
  all: TraceNode[]; selected: TraceNode | null; lang: Lang;
  select: (id: string) => void; jump: (id: string) => void;
}) {
  const t = DASHBOARD[lang];
  const ru = lang === "ru";
  const labels: Record<Category, string> = {
    instructions: ru ? "Инструкции" : "Instructions", skills: ru ? "Навыки" : "Skills",
    messages: ru ? "Сообщения" : "Messages", results: t.tool_result,
    tool_call: t.tool_call, tool_schema: t.tool_schema, thinking: t.thinking, image: t.image,
    other: ru ? "Прочее" : "Other",
  };
  const turns = all.filter(item => item.type === "turn");
  const turn = turns.find(item => item.turn_id === selected?.turn_id) ?? turns[0];
  if (!turn || turn.turn_index == null || turn.session_id == null) return <p className="empty-note">{t.noPayload}</p>;
  const index = turn.turn_index;
  const session = turns.filter(item => item.session_id === turn.session_id);
  const boundaries = session.filter(item => item.is_compaction).sort((left, right) => left.turn_index! - right.turn_index!);
  const start = boundaries.filter(item => item.turn_index! <= index).at(-1)?.turn_index ?? 0;
  const groups = new Map<Category, { tokens: number; entries: { op: TraceNode; first: number }[] }>();
  let observed = 0;
  for (const origin of session) {
    const first = origin.turn_index!;
    if (first < start || first > index) continue;
    for (const op of origin.children) {
      if (!op.category || op.last_seen_turn == null || op.last_seen_turn < index) continue;
      const group = groups.get(op.category) ?? { tokens: 0, entries: [] };
      group.entries.push({ op, first });
      group.tokens += op.direct_tokens ?? 0;
      observed += op.direct_tokens ?? 0;
      groups.set(op.category, group);
    }
  }
  const input = turn.input_tokens;
  const next = boundaries.find(item => item.turn_index! > index)?.turn_index;
  return <section className="xray">
    <label>{t.turn} <select value={turn.id} onChange={event => select(event.target.value)}>
      {turns.map(item => <option key={item.id} value={item.id}>{t.session} {item.session_id} · {t.turn} {item.label}{item.is_compaction ? ` · ${t.compaction}` : ""}</option>)}
    </select></label>
    <p>{ru ? "Оценка по записанным блокам. Повторное использование не означает потери." : "Estimated from recorded blocks. Reuse does not imply waste."}</p>
    <dl className="trace-values">
      <div><dt>{t.input}</dt><dd>{fmtInt(input, lang)}</dd></div>
      <div><dt>{ru ? "Реконструировано" : "Reconstructed"}</dt><dd>≈{fmtInt(observed, lang)}</dd></div>
      <div><dt>{ru ? "Не атрибутировано" : "Unattributed"}</dt><dd>{input == null || observed > input ? t.noRecorded : fmtInt(input - observed, lang)}</dd></div>
    </dl>
    {input != null && observed > input && <p>{ru ? "Оценка выше входа. Точное покрытие неизвестно." : "Estimate exceeds input. Exact coverage is unknown."}</p>}
    <p>{t.compaction}: {boundaries.length ? boundaries.map(item => <button className="quiet-button" type="button" key={item.id}
      onClick={() => select(item.id)}>{t.turn} {item.label}</button>) : (ru ? "нет отметок" : "none recorded")}</p>
    <h2>{ru ? "Вклад по категориям · токены" : "Contribution by category · tokens"}</h2>
    {!groups.size && <p>{t.noPayload}</p>}
    {[...groups].sort((left, right) => right[1].tokens - left[1].tokens).map(([category, group]) => (
      <details key={category} className={category === "instructions" || category === "skills" ? "attributed" : ""}>
        <summary>{labels[category]} · {fmtInt(group.tokens, lang)}</summary>
        {group.entries.map(({ op, first }) => <button type="button" className="quiet-button" key={op.id} onClick={() => jump(op.id)}>
          {t.turn} {first + 1}–{Math.min(op.last_seen_turn! + 1, next ?? Infinity)} · {fmtInt(op.direct_tokens, lang)} {t.tokens} → {t.waterfall}
        </button>)}
      </details>
    ))}
  </section>;
}
