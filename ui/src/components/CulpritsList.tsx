import { useState } from "react";
import type { Culprit } from "../api";
import { categoryColor, fmtTok, fmtUsd } from "../format";
import {
  COPY,
  type Lang,
  detectorTagLabel,
  formatTurnsWord,
  stageLabel,
} from "../i18n";

interface Props {
  culprits: Culprit[];
  activeStage: string;
  lang: Lang;
}

const DEFAULT_LIMIT = 8;

export function CulpritsList({ culprits, activeStage, lang }: Props) {
  const t = COPY[lang];
  const [expanded, setExpanded] = useState(false);

  const filtered =
    activeStage === "all"
      ? culprits
      : culprits.filter((item) => item.stage === activeStage);

  const visible = expanded ? filtered : filtered.slice(0, DEFAULT_LIMIT);
  if (visible.length === 0) {
    return <p className="muted-note">{t.noDataStage}</p>;
  }

  const maxQuad = Math.max(1, ...visible.map((item) => item.quadratic_tokens));

  return (
    <div>
      {visible.map((item, idx) => {
        const color = categoryColor(item.category);
        const widthPct = Math.min(100, (item.quadratic_tokens / maxQuad) * 100);
        const turnsWord = formatTurnsWord(item.turns_alive, lang);
        const shareStr =
          item.run_percent >= 1
            ? `${item.run_percent.toFixed(0)}%`
            : `${item.run_percent.toFixed(1)}%`;

        return (
          <div
            className="culprit-row"
            key={`${item.stage}:${item.category}:${item.name}:${idx}`}
          >
            <div className="culprit-top">
              <div className="culprit-name">
                <span
                  className="culprit-icon"
                  style={{ background: color }}
                  aria-hidden="true"
                />
                <span>{item.name}</span>
              </div>
              <span className="badge">{stageLabel(item.stage, lang)}</span>
            </div>

            <div className="bar-track" aria-hidden="true">
              <div
                className="bar-fill"
                style={{ width: `${widthPct}%`, background: color }}
              />
            </div>

            <div className="culprit-formula tabular">
              <b>
                {fmtTok(item.direct_tokens)} × {item.turns_alive} {turnsWord} ={" "}
                {fmtTok(item.quadratic_tokens)} ({shareStr}) ·{" "}
                {fmtUsd(item.quadratic_cost_usd)}
              </b>
            </div>

            {item.tags.length > 0 ? (
              <div className="culprit-tags">
                {Array.from(new Set(item.tags)).map((tag) => (
                  <span className="badge tag-warn" key={tag}>
                    {detectorTagLabel(tag, lang)}
                  </span>
                ))}
              </div>
            ) : null}
          </div>
        );
      })}

      {filtered.length > DEFAULT_LIMIT ? (
        <button
          type="button"
          className="ghost-btn"
          onClick={() => setExpanded((prev) => !prev)}
        >
          {expanded ? t.showLessCulprits : t.showMoreCulprits(filtered.length)}
        </button>
      ) : null}
    </div>
  );
}
