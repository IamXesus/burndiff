import { type KeyboardEvent, useMemo, useRef, useState } from "react";
import { type Trace, type TraceNode, useResource } from "../api";
import { FindingsList } from "../components/FindingsList";
import { Flamegraph, Icicle } from "../components/Flamegraph";
import { HotkeysBar } from "../components/HotkeysBar";
import { NodeInspector } from "../components/NodeInspector";
import { TraceWaterfall, type TraceRow, traceLabel } from "../components/TraceWaterfall";
import { VizTooltip, useTooltip } from "../components/Tooltip";
import { extractFlameStages, fmtInt, fmtTok, fmtUsd } from "../format";
import { COPY, DASHBOARD, type Lang, formatTurnsWord, operationLabel } from "../i18n";

type View = "waterfall" | "flamegraph" | "findings";
type Mark = "cache_bust" | "waste" | "is_error" | "is_compaction";

function flatten(node: TraceNode): TraceNode[] {
  return [node, ...node.children.flatMap(flatten)];
}

export function RunDetailPage({ runId, lang }: { runId: number; lang: Lang }) {
  const t = DASHBOARD[lang];
  const [attempt, retry] = useState(0);
  const response = useResource<Trace>(`/api/runs/${runId}/trace`, attempt);
  if (response.status !== "ready") return (
    <div className="screen">
      <a href="#runs">‹ {t.runs}</a>
      {response.status === "loading" ? <p role="status">{t.loading}</p> :
        <p role="alert">{t.failed} <button type="button" onClick={() => retry(attempt + 1)}>{t.retry}</button></p>}
    </div>
  );
  return <RunTrace trace={response.data} lang={lang} />;
}

function RunTrace({ trace, lang }: { trace: Trace; lang: Lang }) {
  const t = DASHBOARD[lang];
  const [view, setView] = useState<View>("waterfall");
  const [query, setQuery] = useState("");
  const [marker, setMarker] = useState<Mark | "">("");
  const all = useMemo(() => flatten(trace.root), [trace.root]);
  const firstTurn = all.find((node) => node.type === "turn");
  const [selected, setSelected] = useState<string | null>(firstTurn?.id ?? trace.root.id);
  const [open, setOpen] = useState(() => new Set(all.filter((node) =>
    node.type === "task" || node.type === "stage" || node.type === "session" || node === firstTurn,
  ).map((node) => node.id)));
  const explorer = useRef<HTMLDivElement>(null);
  const tooltip = useTooltip();
  const search = query.trim().toLocaleLowerCase(lang);
  const forcedOpen = !!(search || marker);
  const rows = useMemo(() => {
    function visit(node: TraceNode, depth: number, offset = 0, inherited = false): TraceRow[] {
      const currentOffset = node.offset_ms ?? offset;
      const expanded = forcedOpen || open.has(node.id);
      const searchable = [traceLabel(node, lang), operationLabel(node.kind ?? node.type, lang),
        node.preview, node.model, node.source, node.context_id].filter(Boolean).join(" ").toLocaleLowerCase(lang);
      const matches = (!search || searchable.includes(search)) &&
        (!marker || ((node.type === "turn" || node.type === "op") && node[marker]));
      const descendants = expanded ? node.children.flatMap((child) =>
        visit(child, depth + 1, currentOffset, inherited || !!(search && matches && !marker))) : [];
      if (forcedOpen && !matches && !inherited && !descendants.length) return [];
      return [{ node, depth, expanded, canExpand: node.children.length > 0, offset: currentOffset }, ...descendants];
    }
    return visit(trace.root, 0);
  }, [trace.root, forcedOpen, open, search, marker, lang]);
  const node = all.find((candidate) => candidate.id === selected) ?? null;
  const maximum = Math.max(1, (trace.root.offset_ms ?? 0) + (trace.root.duration_ms ?? 0));
  const viewNames = ["waterfall", "flamegraph", "findings"] as const;
  const expand = () => setOpen(new Set(all.filter((item) => item.children.length).map((item) => item.id)));
  const collapse = () => setOpen(new Set());
  function close() {
    setSelected(null);
    const previous = selected && [...(explorer.current?.querySelectorAll<HTMLButtonElement>("[data-trace-entry]") ?? [])]
      .find((button) => button.dataset.traceEntry === selected);
    if (previous) previous.focus();
    else explorer.current?.focus();
  }
  function keyboard(event: KeyboardEvent) {
    if (event.key === "Escape" && node) {
      event.preventDefault();
      close();
      return;
    }
    if (view !== "waterfall" || event.altKey || event.metaKey || event.ctrlKey ||
      (event.target instanceof HTMLElement && event.target.closest("input, select, textarea"))) return;
    if (event.key.toLowerCase() === "e") expand();
    else if (event.key.toLowerCase() === "w") collapse();
    else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      const from = rows.findIndex((row) => row.node.id === selected);
      const index = Math.min(rows.length - 1, Math.max(0, from + (event.key === "ArrowDown" ? 1 : -1)));
      const next = rows[index]?.node;
      if (next) {
        setSelected(next.id);
        [...(explorer.current?.querySelectorAll<HTMLButtonElement>("[data-trace-entry]") ?? [])]
          .find((button) => button.dataset.traceEntry === next.id)?.focus();
      }
    } else return;
    event.preventDefault();
  }
  return (
    <div className="trace-layout">
      <header className="trace-heading">
        <a href="#runs">‹ {t.runs}</a>
        <h1>{trace.label}</h1>
        <div className="trace-summary">
          <span>{fmtInt(trace.root.turns, lang)} {formatTurnsWord(trace.root.turns ?? 0, lang)}</span>
          <span>{fmtTok(trace.root.total_tokens)} {COPY[lang].tokUnit}</span>
          <span>{fmtUsd(trace.root.cost_usd)} {trace.root.cost_partial && <span className="badge amber">{t.partial}</span>}</span>
          {trace.sources?.map((source) => <span className="badge blue" key={source}>{source}</span>)}
        </div>
      </header>
      <div className="trace-body">
        <section className="trace-explorer" ref={explorer} tabIndex={0} aria-label={t.waterfall} onKeyDown={keyboard}>
          <div className="trace-toolbar">
            <div className="segmented" role="group" aria-label={t.run}>
              {viewNames.map((id) => <button key={id} type="button" aria-pressed={view === id}
                onClick={() => setView(id)}>{t[id]}</button>)}
            </div>
            {view === "waterfall" && <div className="trace-filters">
              <input type="search" aria-label={t.searchTrace} placeholder={t.searchTrace} value={query} onChange={(e) => setQuery(e.target.value)} />
              <select aria-label={t.status} value={marker} onChange={(e) => setMarker(e.target.value as Mark | "")}>
                <option value="">{t.all}</option><option value="cache_bust">{t.cacheBust}</option>
                <option value="waste">{t.waste}</option><option value="is_error">{t.error}</option>
                <option value="is_compaction">{t.compaction}</option>
              </select>
            </div>}
          </div>
          <div className="trace-scroll" role="group" aria-label={t[view]} tabIndex={0}>
            {view === "waterfall" && <TraceWaterfall rows={rows} selected={selected} maximum={maximum} forcedOpen={forcedOpen}
              lang={lang} onSelect={(item) => setSelected(item.id)}
              onToggle={(id) => setOpen((current) => { const next = new Set(current); if (!next.delete(id)) next.add(id); return next; })} />}
            {view === "flamegraph" && <div className="trace-analysis">
              <Icicle root={trace.flamegraph} lang={lang} />
              <Flamegraph stages={extractFlameStages(trace.flamegraph)} scaleTotal={trace.flamegraph.quadratic_tokens}
                runTotal={trace.flamegraph.quadratic_tokens} lang={lang} tooltip={tooltip.handlers} showNote={false} />
              <VizTooltip data={tooltip.tooltip} />
            </div>}
            {view === "findings" && <div className="trace-analysis">
              <div className="trace-waste"><strong>{t.wasteTitle}</strong> {fmtTok(trace.waste_summary.tokens)} · {fmtUsd(trace.waste_summary.cost_usd)}
                {trace.waste_summary.cost_partial && <span className="badge amber">{t.partial}</span>}</div>
              <FindingsList findings={trace.findings} activeStage="all" lang={lang} />
            </div>}
          </div>
        </section>
        <div className="inspector-slot" onKeyDown={(event) => {
          if (event.key === "Escape" && node) { event.preventDefault(); close(); }
        }}>
          <NodeInspector node={node} lang={lang} onClose={close} />
        </div>
      </div>
      <HotkeysBar lang={lang} onExpand={expand} onCollapse={collapse} onClose={close} />
    </div>
  );
}
