import type { Findings } from "../api";
import { categoryColor, fmtInt, fmtPct, fmtTok, fmtUsd } from "../format";
import { COPY, type Lang, ruPlural, stageLabel } from "../i18n";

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
  preview: string;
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
      typeLabel: t.findingTypeExplosion,
      stage: item.stage,
      stages: [item.stage],
      dotColor: categoryColor(cat),
      title:
        lang === "ru"
          ? `${item.location} раздул «${stageLabel(item.stage, lang)}» (${turns}×)`
          : `${item.location} inflated ${stageLabel(item.stage, lang)} (${turns}×)`,
      detail:
        lang === "ru"
          ? `Блок размером ${fmtInt(direct, lang)} ток повторялся на ${turns} ходах (${fmtInt(item.quadratic_tokens, lang)} квадр. ток${item.run_percent ? `, ${fmtPct(item.run_percent)} прогона` : ""}).`
          : `A ${fmtInt(direct, lang)}-token block persisted across ${turns} turns (${fmtInt(item.quadratic_tokens, lang)} quadratic tok${item.run_percent ? `, ${fmtPct(item.run_percent)} of run` : ""}).`,
      preview: item.preview,
      savedTokens: item.saved_tokens,
      savedCostUsd: item.saved_cost_usd,
    });
  }

  for (const [idx, item] of findings.file_reread.entries()) {
    const reasonParts: string[] = [];
    if (item.post_compaction) {
      reasonParts.push(lang === "ru" ? "после сжатия контекста" : "after context compaction");
    }
    if (item.cross_subagent) {
      reasonParts.push(lang === "ru" ? "между сессиями/субагентами" : "across sessions/subagents");
    }
    const reasonText = reasonParts.length > 0 ? ` (${reasonParts.join(", ")})` : "";
    const stagesText = item.stages.map((s) => stageLabel(s, lang)).join(", ");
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
      detail:
        lang === "ru"
          ? `Файл повторно читался на этапах: ${stagesText}${reasonText}. Повторные чтения удерживают дубликаты в контексте на ${item.turns} ходах.`
          : `File re-read in ${stagesText}${reasonText}, keeping duplicate contents alive across ${item.turns} turns.`,
      preview: item.preview || item.target_path,
      savedTokens: item.saved_tokens,
      savedCostUsd: item.saved_cost_usd,
    });
  }

  for (const [idx, item] of findings.thrashing_loop.entries()) {
    cards.push({
      key: `loop:${item.tool_name}:${idx}`,
      typeLabel: t.findingTypeThrashing,
      stage: item.stage,
      stages: item.stages.length > 0 ? item.stages : [item.stage],
      dotColor: categoryColor("tool_result"),
      title:
        lang === "ru"
          ? `${item.tool_name} вызван ${item.count} ${ruPlural(item.count, "раз", "раза", "раз")} подряд`
          : `${item.tool_name} called ${item.count}× consecutively`,
      detail:
        lang === "ru"
          ? item.repeated_args
            ? `Повторяющиеся ошибочные вызовы с одинаковыми аргументами без промежуточных изменений.`
            : `Серия повторяющихся ошибочных вызовов одного инструмента.`
          : item.repeated_args
            ? `Repeated failing tool calls with identical arguments.`
            : `Consecutive failing calls to the same tool.`,
      preview: item.preview || item.tool_name,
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
      preview: item.preview || item.unused_tools.join(", "),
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
          {card.preview ? (
            <div className="finding-preview mono">{card.preview}</div>
          ) : null}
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
