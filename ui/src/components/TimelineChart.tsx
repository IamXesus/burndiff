import type { KeyboardEvent } from "react";
import type { TimelineTurn } from "../api";
import { fmtInt, fmtTok, fmtUsd } from "../format";
import { COPY, type Lang, bustReasonLabel, stageLabel } from "../i18n";
import type { TooltipHandlers } from "./Tooltip";

interface Props {
  turns: TimelineTurn[];
  activeStage: string;
  selectedTurnId: number | null;
  onSelectTurn: (turn: TimelineTurn, triggerEl: HTMLElement | null) => void;
  lang: Lang;
  tooltip: TooltipHandlers;
}

export function TimelineChart({
  turns,
  activeStage,
  selectedTurnId,
  onSelectTurn,
  lang,
  tooltip,
}: Props) {
  const t = COPY[lang];
  const visible =
    activeStage === "all" ? turns : turns.filter((item) => item.stage === activeStage);

  if (visible.length === 0) {
    return <p className="muted-note">{t.noDataStage}</p>;
  }

  const width = Math.max(640, visible.length * 56);
  const height = 228;
  const padL = 36;
  const padR = 12;
  const padT = 18;
  const padB = 26;
  const plotW = width - padL - padR;
  const plotH = height - padT - padB;

  const totals = visible.map(
    (item) =>
      item.cached_read_tokens +
      item.cache_write_tokens +
      item.uncached_tokens +
      item.output_tokens,
  );
  const maxTotal = Math.max(1, ...totals);
  const gap = plotW / visible.length;
  const barWidth = Math.max(10, Math.min(34, gap - 10));

  const formatTurnStatus = (item: TimelineTurn): string => {
    if (item.cache_bust_confirmed === 1) {
      return bustReasonLabel(item.cache_bust_reason, lang);
    }
    if (item.cache_bust_reason === "prefix_drift_unconfirmed") {
      return t.drawerDriftTitle;
    }
    return t.noneText;
  };

  const handleKeyDown = (
    event: KeyboardEvent<SVGGElement>,
    item: TimelineTurn,
  ) => {
    if (event.key === "Enter") {
      event.preventDefault();
      onSelectTurn(item, event.currentTarget as unknown as HTMLElement);
    } else if (event.key === " ") {
      event.preventDefault();
    }
  };

  const handleKeyUp = (
    event: KeyboardEvent<SVGGElement>,
    item: TimelineTurn,
  ) => {
    if (event.key === " ") {
      event.preventDefault();
      onSelectTurn(item, event.currentTarget as unknown as HTMLElement);
    }
  };

  return (
    <div>
      <div className="timeline-wrap">
        <svg
          className="timeline-svg"
          width={width}
          height={height}
          viewBox={`0 0 ${width} ${height}`}
          role="region"
          aria-label={t.timelineAria}
        >
          <line
            x1={padL}
            y1={padT + plotH}
            x2={padL + plotW}
            y2={padT + plotH}
            stroke="var(--baseline)"
            strokeWidth={1}
          />
          <text
            x={padL - 6}
            y={padT + 8}
            textAnchor="end"
            fontSize={10}
            fill="var(--text-muted)"
          >
            {fmtTok(maxTotal)}
          </text>
          <text
            x={padL - 6}
            y={padT + plotH}
            textAnchor="end"
            fontSize={10}
            fill="var(--text-muted)"
          >
            0
          </text>

          {visible.map((item, index) => {
            const x = padL + index * gap + (gap - barWidth) / 2;
            const total = totals[index];
            const segs = [
              {
                key: "cached",
                tokens: item.cached_read_tokens,
                color: "var(--good)",
              },
              {
                key: "cache_write",
                tokens: item.cache_write_tokens,
                color: "var(--cat-4)",
              },
              {
                key: "uncached",
                tokens: item.uncached_tokens,
                color: "var(--cat-1)",
              },
              {
                key: "output",
                tokens: item.output_tokens,
                color: "var(--text-muted)",
              },
            ];

            let y = padT + plotH;
            const rects: {
              key: string;
              tokens: number;
              color: string;
              y: number;
              h: number;
            }[] = [];

            for (const seg of segs) {
              if (seg.tokens <= 0) continue;
              const rawH = (seg.tokens / maxTotal) * plotH;
              const h = Math.max(2, rawH);
              y -= h;
              rects.push({
                key: seg.key,
                tokens: seg.tokens,
                color: seg.color,
                y,
                h: Math.max(1, h - 0.8),
              });
            }

            const turnTitle = `${t.drawerTurnTitle(item.run_turn_number)} · ${stageLabel(item.stage, lang)}`;
            const bustSuffix =
              item.cache_bust_confirmed === 1
                ? ` · ${t.drawerBustTitle}: ${bustReasonLabel(item.cache_bust_reason, lang)}`
                : "";
            const ariaLabel = `${turnTitle} · ${fmtInt(total, lang)} ${t.tokUnit}${bustSuffix}`;
            const isSelected = selectedTurnId === item.id;

            return (
              <g
                key={item.id}
                className={`turn-bar${isSelected ? " selected" : ""}`}
                data-turn-id={item.id}
                data-turn-index={item.turn_index}
                data-session-id={item.session_id}
                data-total-tokens={total}
                role="button"
                tabIndex={0}
                aria-label={ariaLabel}
                onClick={(e) =>
                  onSelectTurn(item, e.currentTarget as unknown as HTMLElement)
                }
                onKeyDown={(e) => handleKeyDown(e, item)}
                onKeyUp={(e) => handleKeyUp(e, item)}
                onPointerMove={(e) => {
                  const rows: [string, string][] = [
                    [t.segCacheRead, `${fmtInt(item.cached_read_tokens, lang)} ${t.tokUnit}`],
                    [t.segCacheWrite, `${fmtInt(item.cache_write_tokens, lang)} ${t.tokUnit}`],
                    [t.segUncached, `${fmtInt(item.uncached_tokens, lang)} ${t.tokUnit}`],
                    [t.segOutput, `${fmtInt(item.output_tokens, lang)} ${t.tokUnit}`],
                    [t.colTotal, `${fmtInt(total, lang)} ${t.tokUnit}`],
                    [t.costLabel, fmtUsd(item.cost_usd)],
                    [t.colCacheStatus, formatTurnStatus(item)],
                  ];
                  tooltip.show(e.clientX, e.clientY, turnTitle, rows);
                }}
                onPointerLeave={tooltip.hide}
              >
                <rect
                  className="turn-hit"
                  x={x - 3}
                  y={padT}
                  width={barWidth + 6}
                  height={plotH}
                  fill="transparent"
                />
                {rects.map((rect) => (
                  <rect
                    key={rect.key}
                    data-segment={rect.key}
                    data-tokens={rect.tokens}
                    x={x}
                    y={rect.y}
                    width={barWidth}
                    height={rect.h}
                    fill={rect.color}
                    rx={2}
                  />
                ))}
                <text
                  x={x + barWidth / 2}
                  y={padT + plotH + 16}
                  textAnchor="middle"
                  fontSize={11}
                  fill="var(--text-muted)"
                >
                  {item.run_turn_number}
                </text>
                {item.cache_bust_confirmed === 1 ? (
                  <circle
                    className="bust-marker"
                    data-bust-turn-id={item.id}
                    cx={x + barWidth / 2}
                    cy={padT - 8}
                    r={5}
                    fill="var(--critical)"
                  />
                ) : null}
              </g>
            );
          })}
        </svg>
      </div>

      <div className="legend-row">
        <div className="legend-item">
          <span className="legend-swatch" style={{ background: "var(--good)" }} aria-hidden="true" />
          <span>{t.segCacheRead}</span>
        </div>
        <div className="legend-item">
          <span className="legend-swatch" style={{ background: "var(--cat-4)" }} aria-hidden="true" />
          <span>{t.segCacheWrite}</span>
        </div>
        <div className="legend-item">
          <span className="legend-swatch" style={{ background: "var(--cat-1)" }} aria-hidden="true" />
          <span>{t.segUncached}</span>
        </div>
        <div className="legend-item">
          <span
            className="legend-swatch"
            style={{ background: "var(--text-muted)" }}
            aria-hidden="true"
          />
          <span>{t.segOutput}</span>
        </div>
        <div className="legend-item">
          <span
            className="legend-swatch dot"
            style={{ background: "var(--critical)" }}
            aria-hidden="true"
          />
          <span>{t.segBustDot}</span>
        </div>
      </div>

      <details className="table-toggle">
        <summary>{t.showAsTable}</summary>
        <div className="table-scroll">
          <table className="data-table">
            <thead>
              <tr>
                <th scope="col">{t.colTurn}</th>
                <th scope="col">{t.colStage}</th>
                <th scope="col" className="num">
                  {t.segCacheRead}
                </th>
                <th scope="col" className="num">
                  {t.segCacheWrite}
                </th>
                <th scope="col" className="num">
                  {t.segUncached}
                </th>
                <th scope="col" className="num">
                  {t.segOutput}
                </th>
                <th scope="col" className="num">
                  {t.colTotal}
                </th>
                <th scope="col" className="num">
                  {t.costLabel}
                </th>
                <th scope="col">{t.colCacheStatus}</th>
              </tr>
            </thead>
            <tbody>
              {visible.map((item, index) => (
                <tr key={item.id}>
                  <td>
                    <button
                      type="button"
                      className="table-turn-btn tabular"
                      onClick={(e) => onSelectTurn(item, e.currentTarget)}
                    >
                      #{item.run_turn_number}
                    </button>
                  </td>
                  <td>{stageLabel(item.stage, lang)}</td>
                  <td className="num tabular">{fmtInt(item.cached_read_tokens, lang)}</td>
                  <td className="num tabular">{fmtInt(item.cache_write_tokens, lang)}</td>
                  <td className="num tabular">{fmtInt(item.uncached_tokens, lang)}</td>
                  <td className="num tabular">{fmtInt(item.output_tokens, lang)}</td>
                  <td className="num tabular">{fmtInt(totals[index], lang)}</td>
                  <td className="num tabular">{fmtUsd(item.cost_usd)}</td>
                  <td>
                    {item.cache_bust_confirmed === 1
                      ? bustReasonLabel(item.cache_bust_reason, lang)
                      : item.cache_bust_reason === "prefix_drift_unconfirmed"
                        ? t.drawerDriftTitle
                        : "—"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </div>
  );
}
