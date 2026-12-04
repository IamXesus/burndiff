import type { FlameNode } from "../api";
import {
  type FlameStageItem,
  LEGEND_CATEGORIES,
  categoryColor,
  fmtInt,
  fmtPct,
  fmtTok,
  fmtUsd,
} from "../format";
import { COPY, type Lang, categoryLabel, stageLabel } from "../i18n";
import type { TooltipHandlers } from "./Tooltip";

interface Props {
  stages: FlameStageItem[];
  scaleTotal: number;
  runTotal: number;
  outerPctOfContainer?: number;
  clickable?: boolean;
  activeStage?: string;
  onSelectStage?: (stage: string) => void;
  showLegend?: boolean;
  showTable?: boolean;
  showNote?: boolean;
  lang: Lang;
  tooltip: TooltipHandlers;
}

export function Flamegraph({
  stages,
  scaleTotal,
  runTotal,
  outerPctOfContainer = 100,
  clickable = false,
  activeStage = "all",
  onSelectStage,
  showLegend = true,
  showTable = true,
  showNote = true,
  lang,
  tooltip,
}: Props) {
  const t = COPY[lang];

  if (stages.length === 0 || scaleTotal <= 0) {
    return <p className="muted-note">{t.noFlameData}</p>;
  }

  const widthPct = Math.max(0, Math.min(100, outerPctOfContainer));
  const tableRows = stages.flatMap((stage) =>
    stage.categories.map((cat) => ({
      stageKey: stage.key,
      stageName: stageLabel(stage.key, lang),
      catKey: cat.key,
      catName: categoryLabel(cat.key, lang),
      tokens: cat.tokens,
      share: runTotal > 0 ? (cat.tokens / runTotal) * 100 : 0,
    })),
  );

  return (
    <div>
      <div
        className="flame-outer"
        style={{ width: `${widthPct}%` }}
        data-outer-pct={widthPct.toFixed(2)}
      >
        <div className="flame-row">
          {stages.map((stage) => {
            const stageShare = (stage.tokens / scaleTotal) * 100;
            const stageOuterShare = (stageShare * widthPct) / 100;
            const headLabel = `${stageLabel(stage.key, lang)} · ${stageShare.toFixed(0)}%`;
            const showHeadText = stageOuterShare >= 6;
            const isSelected = activeStage === stage.key;

            return (
              <div
                className="flame-stage"
                key={stage.key}
                style={{ flex: `${stage.tokens} 1 0` }}
              >
                {clickable && onSelectStage ? (
                  <button
                    type="button"
                    className="flame-stage-head"
                    aria-label={headLabel}
                    aria-pressed={isSelected}
                    title={headLabel}
                    onClick={() => onSelectStage(isSelected ? "all" : stage.key)}
                  >
                    {showHeadText ? headLabel : "\u00A0"}
                  </button>
                ) : (
                  <div className="flame-stage-head" title={headLabel}>
                    {showHeadText ? headLabel : "\u00A0"}
                  </div>
                )}

                <div className="flame-cats">
                  {stage.categories.map((cat) => {
                    const pctOfScale = (cat.tokens / scaleTotal) * 100;
                    const pctOfRun = runTotal > 0 ? (cat.tokens / runTotal) * 100 : 0;
                    const catName = categoryLabel(cat.key, lang);
                    const sName = stageLabel(stage.key, lang);
                    const color = categoryColor(cat.key);

                    return (
                      <div
                        key={cat.key}
                        className="flame-seg"
                        style={{ flex: `${cat.tokens} 1 0`, background: color }}
                        onPointerMove={(e) => {
                          const rows: [string, string][] = [
                            [t.colTokens, `${fmtTok(cat.tokens)} ${t.tokUnit}`],
                            [t.shareOfRun, fmtPct(pctOfRun)],
                          ];
                          if (cat.costUsd !== null) {
                            rows.push([t.costLabel, fmtUsd(cat.costUsd)]);
                          }
                          tooltip.show(e.clientX, e.clientY, `${catName} · ${sName}`, rows);
                        }}
                        onPointerLeave={tooltip.hide}
                      >
                        {pctOfScale > 7 && widthPct > 28 ? (
                          <span>
                            {catName} · {pctOfRun.toFixed(0)}%
                          </span>
                        ) : null}
                      </div>
                    );
                  })}
                </div>
              </div>
            );
          })}
        </div>
      </div>

      {showLegend ? (
        <div className="flame-legend">
          {LEGEND_CATEGORIES.map((catKey) => (
            <div className="legend-item" key={catKey}>
              <span
                className="legend-swatch"
                style={{ background: categoryColor(catKey) }}
                aria-hidden="true"
              />
              <span>{categoryLabel(catKey, lang)}</span>
            </div>
          ))}
        </div>
      ) : null}

      {showNote ? <div className="flame-scale-note">{t.flameScaleNote}</div> : null}

      {showTable ? (
        <details className="table-toggle">
          <summary>{t.showAsTable}</summary>
          <div className="table-scroll">
            <table className="data-table">
              <thead>
                <tr>
                  <th scope="col">{t.colStage}</th>
                  <th scope="col">{t.colCategory}</th>
                  <th scope="col" className="num">
                    {t.colTokens}
                  </th>
                  <th scope="col" className="num">
                    {t.colShare}
                  </th>
                </tr>
              </thead>
              <tbody>
                {tableRows.map((row) => (
                  <tr key={`${row.stageKey}:${row.catKey}`}>
                    <td>{row.stageName}</td>
                    <td>{row.catName}</td>
                    <td className="num tabular">{fmtInt(row.tokens, lang)}</td>
                    <td className="num tabular">{fmtPct(row.share)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </details>
      ) : null}
    </div>
  );
}

function IcicleBranch({ node, depth, lang }: { node: FlameNode; depth: number; lang: Lang }) {
  const children = Object.values(node.children).filter((child) => child.quadratic_tokens > 0);
  const label = depth === 1 ? stageLabel(node.name, lang) : depth === 2 ? categoryLabel(node.name, lang) : node.name;
  return (
    <div className={`icicle-branch icicle-level-${depth}`} style={{ flexGrow: node.quadratic_tokens || 1 }}>
      <div className="icicle-cell" title={`${label} · ${fmtTok(node.quadratic_tokens)}`}>{label}</div>
      {!!children.length && <div className="icicle-band">
        {children.map((child) => <IcicleBranch key={child.name} node={child} depth={depth + 1} lang={lang} />)}
      </div>}
    </div>
  );
}

export function Icicle({ root, lang }: { root: FlameNode; lang: Lang }) {
  if (!root.quadratic_tokens) return <p className="empty-note">{COPY[lang].noFlameData}</p>;
  return <div className="icicle"><IcicleBranch node={root} depth={0} lang={lang} /></div>;
}
