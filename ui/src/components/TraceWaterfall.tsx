import type { TraceNode } from "../api";
import { fmtDuration, fmtTok, fmtUsd } from "../format";
import { COPY, DASHBOARD, type Lang, operationLabel, stageLabel } from "../i18n";

export function traceLabel(node: TraceNode, lang: Lang): string {
  const t = DASHBOARD[lang];
  if (node.type === "stage") return stageLabel(node.label, lang);
  if (node.type === "session" || node.type === "turn") return `${t[node.type]} ${node.label}`;
  if (node.type === "op" && node.kind && (node.label === node.kind || node.label === "assistant")) {
    return operationLabel(node.kind, lang);
  }
  return node.label;
}

export function TraceMarkers({ node, lang }: { node: TraceNode; lang: Lang }) {
  const t = DASHBOARD[lang];
  return <span className="badge-group markers">
    {node.cache_bust && <span className="badge amber">{t.cacheBust}</span>}
    {node.waste && <span className="badge amber">{t.waste}</span>}
    {node.is_error && <span className="badge red">{t.error}</span>}
    {node.is_compaction && <span className="badge blue">{t.compaction}</span>}
  </span>;
}

export interface TraceRow {
  node: TraceNode;
  depth: number;
  expanded: boolean;
  canExpand: boolean;
  offset: number;
}

export function TraceWaterfall({ rows, selected, maximum, forcedOpen, lang, onSelect, onToggle }: {
  rows: TraceRow[]; selected: string | null; maximum: number; forcedOpen: boolean; lang: Lang;
  onSelect: (node: TraceNode) => void; onToggle: (id: string) => void;
}) {
  const t = DASHBOARD[lang];
  return (
    <div className="waterfall">
      <div className="waterfall-axis" aria-hidden="true">
        <span>{t.traceEntry}</span>
        <div><span>0</span><span>{fmtDuration(maximum / 2, lang)}</span><span>{fmtDuration(maximum, lang)}</span></div>
      </div>
      {rows.length === 0 && <p className="empty-note" role="status">{t.emptyTrace}</p>}
      <ol className="trace-rows">
        {rows.map(({ node, depth, expanded, canExpand, offset }) => {
          const label = traceLabel(node, lang);
          const isSelected = selected === node.id;
          const start = Math.min(99, (offset / maximum) * 100);
          const width = Math.min(100 - start, ((node.duration_ms ?? 0) / maximum) * 100);
          return (
            <li className={`trace-row ${node.type} ${isSelected ? "selected" : ""}`} key={node.id}>
              <div className="trace-row-title" style={{ paddingInlineStart: `${9 + depth * 13}px` }}>
                {canExpand && !forcedOpen ? (
                  <button type="button" className="trace-disclosure" aria-expanded={expanded}
                    aria-label={`${expanded ? t.collapse : t.expand} ${label}`} onClick={() => onToggle(node.id)}>
                    <span aria-hidden="true">{expanded ? "⌄" : "›"}</span>
                  </button>
                ) : <span className="trace-disclosure-spacer" aria-hidden="true">{node.type === "op" ? "·" : " "}</span>}
                <button type="button" className="trace-pick"
                  data-trace-entry={node.id} aria-pressed={isSelected} onClick={() => onSelect(node)}>
                  <span className="trace-name" title={label}>{label}</span>
                  <span className="trace-meta">
                    {node.model && <span className="badge blue">{node.model}</span>}
                    {node.kind && <span className="badge">{operationLabel(node.kind, lang)}{node.from_exec ? " · exec" : ""}</span>}
                    {node.total_tokens != null && <span>{fmtTok(node.total_tokens)} {COPY[lang].tokUnit}</span>}
                    {node.direct_tokens != null && <span>{fmtTok(node.direct_tokens)} {COPY[lang].tokUnit}</span>}
                    {node.cost_usd !== undefined && <span>{fmtUsd(node.cost_usd)}{node.cost_partial ? ` · ${t.partial}` : ""}</span>}
                  </span>
                  {(node.cache_bust || node.waste || node.is_error || node.is_compaction) && <TraceMarkers node={node} lang={lang} />}
                </button>
              </div>
              <div className="trace-track" aria-hidden="true">
                <i className={node.is_error ? "bar-error" : node.cache_bust || node.waste ? "bar-warn" : ""}
                  style={{ insetInlineStart: `${start}%`, width: `${width}%` }} />
                {node.duration_ms != null && <span>{fmtDuration(node.duration_ms, lang)}</span>}
              </div>
            </li>
          );
        })}
      </ol>
    </div>
  );
}
