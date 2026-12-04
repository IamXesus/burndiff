import { useState } from "react";
import { type TraceNode, type TurnDetail, useResource } from "../api";
import { fmtDate, fmtDuration, fmtInt, fmtUsd } from "../format";
import { DASHBOARD, type Lang, bustReasonLabel, operationLabel } from "../i18n";
import { TraceMarkers, traceLabel } from "./TraceWaterfall";

type View = "overview" | "payload" | "diff";

export function NodeInspector({ node, lang, onClose }: { node: TraceNode | null; lang: Lang; onClose: () => void }) {
  const t = DASHBOARD[lang];
  const [view, setView] = useState<View>("overview");
  const [attempt, retry] = useState(0);
  const tab = node?.turn_id == null ? "overview" : view;
  const detail = useResource<TurnDetail>(node?.turn_id == null ? null : `/api/turns/${node.turn_id}/detail`, attempt);
  const data = detail.status === "ready" ? detail.data : null;
  const usage = data?.overview;
  if (!node) return <aside className="inspector inspector-empty" aria-label={t.inspector}><p>{t.chooseTurn}</p></aside>;

  const values = [
    [t.kind, operationLabel(node.kind ?? node.type, lang)],
    [t.source, node.source ?? usage?.source],
    [t.model, node.model ?? usage?.model],
    [t.context, node.context_id ?? usage?.context_id],
    [t.started, node.timestamp || usage?.timestamp ? fmtDate(node.timestamp ?? usage?.timestamp, lang) : null],
    [t.duration, node.duration_ms != null ? fmtDuration(node.duration_ms, lang) : null],
    [t.totalTokens, node.total_tokens != null ? fmtInt(node.total_tokens, lang) : null],
    [t.tokens, node.direct_tokens != null ? fmtInt(node.direct_tokens, lang) : null],
    [t.spend, node.cost_usd !== undefined ? fmtUsd(node.cost_usd) : null],
    [t.turns, node.turns != null ? fmtInt(node.turns, lang) : null],
    [t.input, usage ? fmtInt(usage.input_tokens, lang) : null],
    [t.cached, usage ? fmtInt(usage.cached_read_tokens, lang) : null],
    [t.output, usage ? fmtInt(usage.output_tokens, lang) : null],
  ];
  return (
    <aside className="inspector" aria-label={t.inspector}>
      <div className="inspector-head"><h2>{t.inspector}</h2>
        <button type="button" className="quiet-button" aria-label={t.close} onClick={onClose}>×</button></div>
      <div className="segmented inspector-tabs" role="group" aria-label={t.inspector}>
        {(["overview", "payload", "diff"] as const).map((id) => (
          <button type="button" key={id} aria-pressed={tab === id}
            disabled={node.turn_id == null && id !== "overview"} onClick={() => setView(id)}>{t[id]}</button>
        ))}
      </div>
      <div className="inspector-body" role="group" aria-label={t[tab]} tabIndex={0}>
        <h3>{traceLabel(node, lang)}</h3>
        <TraceMarkers node={node} lang={lang} />
        {tab === "overview" && <>
          <dl className="trace-values">{values.filter(([, value]) => value != null).map(([label, value]) => (
            <div key={label}><dt>{label}</dt><dd>{value}</dd></div>
          ))}</dl>
          {node.preview && <pre className="payload-preview">{node.preview}</pre>}
        </>}
        {node.turn_id != null && detail.status === "loading" && <p role="status">{t.loading}</p>}
        {node.turn_id != null && detail.status === "error" && (
          <p role="alert">{t.failed} <button type="button" onClick={() => retry(attempt + 1)}>{t.retry}</button></p>
        )}
        {tab === "payload" && data && (data.blocks.length === 0 ? <p>{t.noPayload}</p> : (
          <div className="payload-list">
            {data.blocks.map((block, index) => (
              <details key={block.id} open={index === 0 || undefined}>
                <summary>{operationLabel(block.kind ?? "op", lang)} <span>{block.label !== block.kind ? block.label : ""}</span></summary>
                {block.truncated && <p>{t.truncated}</p>}
                <pre className="payload-preview">{block.preview || t.noRecorded}</pre>
              </details>
            ))}
          </div>
        ))}
        {tab === "diff" && data && <>
          {usage?.cache_bust_reason && <p>{bustReasonLabel(usage.cache_bust_reason, lang)}</p>}
          {data.cache_diff.json_path && <code className="diff-path">{data.cache_diff.json_path}</code>}
          {data.cache_diff.unified_diff ? <pre className="payload-preview diff-lines">
            {data.cache_diff.unified_diff.split("\n").map((line, index) => (
              <span className={line.startsWith("+") ? "text-green" : line.startsWith("-") ? "text-red" : ""}
                key={index}>{line}{"\n"}</span>
            ))}
          </pre> : <p>{t.noDiff}</p>}
        </>}
      </div>
    </aside>
  );
}
