import { ReadError } from "../components/ReadError";
import { RunEvidence } from "./RunEvidence";
import { LiveDiagnostics } from "../components/LiveDiagnostics";
import { type KeyboardEvent, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Problems } from "../components/Problems";
import { ContextXRay } from "../components/ContextXRay";
import { OutputAdvice, WhatIf } from "../components/WhatIf";
import { type Trace, type TraceNode, useResource } from "../api";
import { FindingsList } from "../components/FindingsList";
import { Flamegraph, Icicle } from "../components/Flamegraph";
import { HotkeysBar } from "../components/HotkeysBar";
import { NodeInspector } from "../components/NodeInspector";
import { TraceWaterfall, type TraceRow, traceLabel } from "../components/TraceWaterfall";
import { VizTooltip, useTooltip } from "../components/Tooltip";
import { extractFlameStages, fmtInt, fmtTok, fmtUsd } from "../format";
import { COPY, DASHBOARD, type Lang, formatTurnsWord, operationLabel } from "../i18n";

type View = "waterfall" | "flamegraph" | "findings" | "xray" | "whatif";
type Mark = "cache_bust" | "waste" | "is_error" | "is_compaction";

function flatten(node: TraceNode): TraceNode[] {
  return [node, ...node.children.flatMap(flatten)];
}

export function RunDetailPage({ runId, lang, target, local, offset, hasOutcomes }: { runId: number; lang: Lang; target?: string; local?: boolean; offset: number; hasOutcomes: boolean }) {
  const t = DASHBOARD[lang];
  const [full, setFull] = useState<{ route?: string; selected?: string } | null>(null);
  const response = useResource<Trace>(full ? `/api/runs/${runId}/trace` : null);
  const back = <button type="button" className="quiet-button" onClick={() => setFull(null)}>
    {lang === "ru" ? "К хронологии" : "Back to Session Replay"}</button>;
  if (!full) return <RunEvidence runId={runId} target={target} offset={offset} lang={lang}
    openTrace={selected => setFull({ route: target, selected })} />;
  if (response.status !== "ready") return (
    <div className="screen">
      {back}
      {response.status === "loading" ? <p role="status">{t.loading}</p> :
        <ReadError error={response} lang={lang} area={t.waterfall} />}
    </div>
  );
  return <RunTrace key={target} trace={response.data} lang={lang} target={full.route === target ? full.selected : target} local={local} hasOutcomes={hasOutcomes} back={back} replay={() => setFull(null)} />;
}

function RunTrace({ trace, lang, target, local, hasOutcomes, back, replay }: { trace: Trace; lang: Lang; target?: string; local?: boolean; hasOutcomes: boolean; back: React.ReactNode; replay: () => void }) {
  const t = DASHBOARD[lang];
  const [view, setView] = useState<View>("waterfall");
  const [initialCap, setInitialCap] = useState("");
  const [query, setQuery] = useState("");
  const [marker, setMarker] = useState<Mark | "">("");
  const all = useMemo(() => flatten(trace.root), [trace.root]);
  const initial = target ? all.find(item => item.id === target) : undefined;
  const firstTurn = all.find((node) => node.type === "turn" && (!initial || node.turn_id === initial.turn_id));
  const [selected, setSelected] = useState<string | null>(target ? initial?.id ?? null : firstTurn?.id ?? trace.root.id);
  const [focus, setFocus] = useState(initial ? initial.id : null);
  const [open, setOpen] = useState(() => new Set(all.filter((node) =>
    node.type === "task" || node.type === "stage" || node.type === "session" || node === firstTurn,
  ).map((node) => node.id)));
  const explorer = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    if (!focus) return;
    const entry = Array.from(explorer.current?.querySelectorAll<HTMLButtonElement>("[data-trace-entry]") ?? [])
      .find(button => button.dataset.traceEntry === focus);
    entry?.focus();
    setFocus(null);
  }, [focus]);
  function jump(id: string) {
    const item = all.find(entry => entry.id === id);
    if (!item) return;
    setQuery("");
    setMarker("");
    setView("waterfall");
    setOpen(new Set(all.filter(entry => entry.type !== "op" &&
      (entry.type !== "turn" || entry.turn_id === item.turn_id)).map(entry => entry.id)));
    setSelected(id);
    setFocus(id);
  }
  const tooltip = useTooltip();
  const search = query.trim().toLocaleLowerCase(lang);
  const forcedOpen = !!(search || marker);
  const rows = useMemo(() => {
    function visit(node: TraceNode, depth: number, offset = 0, inherited = false): TraceRow[] {
      const currentOffset = node.offset_ms ?? offset;
      const expanded = forcedOpen || open.has(node.id);
      const searchable = [traceLabel(node, lang), operationLabel(node.kind ?? node.type, lang),
        node.model, node.source, node.context_id].filter(Boolean).join(" ").toLocaleLowerCase(lang);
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
  const viewNames = ["waterfall", "xray", "whatif", "flamegraph", "findings"] as const;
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
    if (view === "xray") return;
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
        {back}
        <h1>{trace.label}</h1>
        <div className="trace-summary">
          <span>{fmtInt(trace.root.turns, lang)} {formatTurnsWord(trace.root.turns ?? 0, lang)}</span>
          <span>{fmtTok(trace.root.total_tokens)} {COPY[lang].tokUnit}</span>
          <span>{fmtUsd(trace.root.cost_usd)} {trace.root.cost_partial && <span className="badge amber">{t.partial}</span>}</span>
          {trace.sources?.map((source) => <span className="badge blue" key={source}>{source}</span>)}
        </div>
        {local && <LiveDiagnostics runId={trace.id} lang={lang} />}
      </header>
      <div className={view === "xray" ? "trace-body trace-context" : "trace-body"}>
        <section className="trace-explorer" ref={explorer} tabIndex={0} aria-label={t.waterfall} onKeyDown={keyboard}>
          <div className="trace-toolbar">
            <div className="segmented" role="group" aria-label={t.run}>
              {viewNames.map((id) => <button key={id} type="button" aria-pressed={view === id}
                onClick={() => { setInitialCap(""); setView(id); }}>{t[id]}</button>)}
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
            {target && !initial && !selected && <p className="read-error" role="status">{lang === "ru"
              ? "Запись по ссылке не найдена. Выберите ход в трассировке."
              : "Linked entry not found. Select a turn in the Waterfall."}</p>}
            {view === "waterfall" && !target && <OutputAdvice all={all} lang={lang} inspect={() => {
              setInitialCap("2000"); setView("whatif");
            }} />}
            {view === "waterfall" && <Problems items={trace.problems} lang={lang} jump={jump} />}
            {view === "xray" && <ContextXRay runId={trace.id} all={all} selected={node} lang={lang} select={setSelected} replay={replay} />}
            {view === "whatif" && <WhatIf initialCap={initialCap} runIds={hasOutcomes ? trace.run_ids : undefined} all={all} lang={lang} jump={jump} />}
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
        {view !== "xray" && <div className="inspector-slot" onKeyDown={(event) => {
          if (event.key === "Escape" && node) { event.preventDefault(); close(); }
        }}>
          <NodeInspector key={node?.id} node={node} problems={trace.problems?.filter(item => item.target === node?.id)} lang={lang} onClose={close} />
        </div>}
      </div>
      {view !== "xray" && <HotkeysBar lang={lang} onExpand={expand} onCollapse={collapse} onClose={close} />}
    </div>
  );
}
