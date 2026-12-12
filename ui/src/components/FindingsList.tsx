import type { Findings } from "../api";
import { categoryColor, fmtInt, fmtPct, fmtTok, fmtUsd } from "../format";
import { COPY, type Lang, observationLabel, ruPlural, stageLabel } from "../i18n";

interface Props {
  findings: Findings;
  activeStage: string;
  lang: Lang;
}

interface FindingCardItem {
  key: string;
  typeLabel: string;
  stage: string;
  stages: string[];
  dotColor: string;
  title: string;
  detail: string;
  savedTokens: number;
  savedCostUsd: number | null;
}

export function FindingsList({ findings, activeStage, lang }: Props) {
  const t = COPY[lang];
  const cards: FindingCardItem[] = [];

  for (const [idx, item] of findings.tool_output_explosion.entries()) {
    const turns = item.turns ?? 1;
    const direct = item.direct_tokens ?? item.quadratic_tokens;
    const cat = item.category ?? "tool_result";
    cards.push({
      key: `exp:${item.stage}:${item.location}:${idx}`,
      typeLabel: item.large_direct == null ? t.findingTypeExplosion : [item.large_direct && observationLabel("large_direct", lang),
        item.high_share && observationLabel("high_share", lang)].filter(Boolean).join(" · "),
      stage: item.stage,
      stages: [item.stage],
      dotColor: categoryColor(cat),
      title: item.location,
      detail:
        lang === "ru"
          ? `Токенов в блоке: ${fmtInt(direct, lang)}. За ${turns} ходов: ${fmtInt(item.quadratic_tokens, lang)}${item.session_percent != null ? ` (${fmtPct(item.session_percent)} сессии)` : ""}.`
          : `Block: ${fmtInt(direct, lang)} tokens. Across ${turns} turns: ${fmtInt(item.quadratic_tokens, lang)}${item.session_percent != null ? ` (${fmtPct(item.session_percent)} of session)` : ""}.`,
      savedTokens: item.saved_tokens,
      savedCostUsd: item.saved_cost_usd,
    });
  }

  for (const [idx, item] of findings.file_reread.entries()) {
    const reasons = Object.entries(item.reasons ?? {}).map(([reason, count]) => `${observationLabel(reason, lang)}: ${count}`);
    cards.push({
      key: `reread:${item.target_path}:${idx}`,
      typeLabel: t.findingTypeReread,
      stage: item.stage,
      stages: item.stages.length > 0 ? item.stages : [item.stage],
      dotColor: categoryColor("file_read"),
      title:
        lang === "ru"
          ? `${item.target_path} прочитан ${item.count}×`
          : `${item.target_path} read ${item.count}×`,
      detail: reasons.join(" · ") || observationLabel("same_path", lang),
      savedTokens: item.saved_tokens,
      savedCostUsd: item.saved_cost_usd,
    });
  }

  for (const [idx, item] of findings.thrashing_loop.entries()) {
    const streak = item.streak_length ?? item.count;
    cards.push({
      key: `loop:${item.tool_name}:${idx}`,
      typeLabel: observationLabel(item.repeated_args ? "duplicate_args" : "consecutive_errors", lang),
      stage: item.stage,
      stages: item.stages.length > 0 ? item.stages : [item.stage],
      dotColor: categoryColor("tool_result"),
      title:
        lang === "ru"
          ? `${item.tool_name} вызван ${streak} ${ruPlural(streak, "раз", "раза", "раз")} подряд`
          : `${item.tool_name} called ${streak}× consecutively`,
      detail:
        lang === "ru"
          ? item.repeated_args
            ? `Дублей аргументов: ${item.duplicate_count ?? "—"}. Совпадение аргументов не означает сбой.`
            : `Серия повторяющихся ошибочных вызовов одного инструмента.`
          : item.repeated_args
            ? `Duplicate arguments: ${item.duplicate_count ?? "—"}. Matching arguments do not imply failure.`
            : `Consecutive failing calls to the same tool.`,
      savedTokens: item.saved_tokens,
      savedCostUsd: item.saved_cost_usd,
    });
  }

  for (const [idx, item] of findings.schema_tax.entries()) {
    const hasUnused = item.unused_tools.length > 0;
    cards.push({
      key: `schema:${item.session_id}:${idx}`,
      typeLabel: t.findingTypeSchema,
      stage: item.stage,
      stages: item.stages.length > 0 ? item.stages : [item.stage],
      dotColor: categoryColor("tool_schema"),
      title: hasUnused
        ? lang === "ru"
          ? `${item.unused_tools.length} ${ruPlural(item.unused_tools.length, "неиспользуемая схема", "неиспользуемые схемы", "неиспользуемых схем")} тулов (${fmtPct(item.input_percent)} входа)`
          : `${item.unused_tools.length} unused tool ${item.unused_tools.length === 1 ? "schema" : "schemas"} (${fmtPct(item.input_percent)} of input)`
        : lang === "ru"
          ? `Схемы тулов занимают ${fmtPct(item.input_percent)} входа`
          : `Tool schemas consume ${fmtPct(item.input_percent)} of input`,
      detail: hasUnused
        ? lang === "ru"
          ? `Схемы инструментов (${item.unused_tools.join(", ")}) пересылались в сессии #${item.session_id}, но ни разу не вызывались.`
          : `Unused tool definitions (${item.unused_tools.join(", ")}) were sent in session #${item.session_id} without ever being called.`
        : lang === "ru"
          ? `Все подключённые инструменты вызывались в сессии #${item.session_id}, но определения их схем суммарно занимают ${fmtPct(item.input_percent)} входных токенов.`
          : `All attached tools were invoked in session #${item.session_id}, but their schema definitions account for ${fmtPct(item.input_percent)} of input tokens.`,
      savedTokens: item.saved_tokens,
      savedCostUsd: item.saved_cost_usd,
    });
  }

  const visible =
    activeStage === "all"
      ? cards
      : cards.filter(
          (card) => card.stage === activeStage || card.stages.includes(activeStage),
        );

  if (visible.length === 0) {
    return (
      <p className="muted-note">
        {activeStage === "all" ? t.noFindingsRun : t.noFindingsStage}
      </p>
    );
  }

  return (
    <div className="findings-grid">
      {visible.map((card) => (
        <article className="finding-card" key={card.key}>
          <div className="finding-head">
            <span
              className="finding-dot"
              style={{ background: card.dotColor }}
              aria-hidden="true"
            />
            <span className="finding-type">{card.typeLabel}</span>
            <span className="badge">{stageLabel(card.stage, lang)}</span>
          </div>
          <div className="finding-title">{card.title}</div>
          <div className="finding-detail">{card.detail}</div>
          {card.savedTokens > 0 ? (
            <div className="finding-save tabular">
              {t.findingSavePrefix} {fmtTok(card.savedTokens)} {t.tokUnit} ·{" "}
              {fmtUsd(card.savedCostUsd)}
            </div>
          ) : null}
        </article>
      ))}
    </div>
  );
}
