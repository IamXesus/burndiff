import { useLayoutEffect, useRef, useState, type KeyboardEvent } from "react";
import { type CompactRun, type EvidencePage, type ReplayEvent, type TraceNode, useResource } from "../api";
import { ReadError } from "../components/ReadError";
import { ReplayContext } from "../components/ContextXRay";
import { Snapshot } from "../components/Snapshot";
import { TraceMarkers, traceLabel } from "../components/TraceWaterfall";
import { fmtDate, fmtDuration, fmtInt, fmtUsd, sessionLabel } from "../format";
import { bustReasonLabel, COPY, DASHBOARD, formatTurnsWord, type Lang, operationLabel } from "../i18n";

type Props = { runId: number; target?: string; offset: number; lang: Lang; openTrace: (selected?: string) => void };

function eventLabel(item: ReplayEvent & Partial<TraceNode>, lang: Lang, previous?: ReplayEvent) {
  const ru = lang === "ru";
  const kind = item.event ?? item.kind ?? "op";
  if (kind === "msg") {
    switch (item.role) {
      case "user": return ru ? "Пользователь" : "User";
      case "assistant": return ru ? "Ассистент" : "Assistant";
      case "system": return ru ? "Система" : "System";
      case "developer": return ru ? "Разработчик" : "Developer";
      default: return ru ? "Сообщение без автора" : "Message · unknown author";
    }
  }
  const tool = item.tool ?? (item.event == null && item.label !== kind ? item.label : null);
  if (kind === "tool_call") return tool ?? operationLabel(item.kind ?? kind, lang);
  if (kind === "tool_result" || kind === "file_read") {
    const result = kind === "file_read" ? DASHBOARD[lang].file_read : ru ? "Результат" : "Result";
    if (tool && previous?.event === "tool_call" && previous.tool === tool && previous.index != null && item.index === previous.index + 1) return result;
    return tool ? `${tool} → ${result}` : `${result} · ${ru ? "инструмент неизвестен" : "unknown tool"}`;
  }
  return operationLabel(kind, lang);
}

function EventStatus({ item, lang }: { item: ReplayEvent; lang: Lang }) {
  const ru = lang === "ru";
  return <>
    {item.exit_code != null && <span>{ru ? "Код выхода" : "Exit code"}: {item.exit_code}</span>}
    {item.is_error && <span className="text-red">{ru ? "Ошибка. Причина неизвестна." : "Failed. Reason unknown."}</span>}
  </>;
}

type PreviewProps = { base: string; id: string; lang: Lang };

function PreviewBody({ base, id, lang }: PreviewProps) {
  const ru = lang === "ru";
  const t = DASHBOARD[lang];
  const body = useRef<HTMLDivElement>(null);
  const result = useResource<EvidencePage>(`${base}/evidence?target=${id}&limit=1&preview=true`);
  const item = result.status === "ready" ? result.data.operations?.items.find(op => op.id === id) : null;
  useLayoutEffect(() => {
    if (result.status !== "loading") body.current?.scrollIntoView?.({ block: "nearest" });
  }, [result.status]);
  return <div ref={body} tabIndex={-1}>
    {result.status === "loading" && <p role="status">{t.loading}</p>}
    {result.status === "error" && <ReadError lang={lang} area={t.payload}
      error={{ ...result, retry: () => { body.current?.focus(); result.retry(); } }} />}
    {result.status === "ready" && <>
      <p role="status">{!item?.preview ? (ru ? "Содержимое недоступно." : "Content unavailable.")
        : item.truncated ? t.truncated : (ru ? "Предпросмотр" : "Preview")}</p>
      {item?.preview && <pre tabIndex={0} className="payload-preview">{item.preview}</pre>}
    </>}
  </div>;
}

function Preview({ base, id, lang }: PreviewProps) {
  const ru = lang === "ru";
  const t = DASHBOARD[lang];
  const [open, setOpen] = useState(false);
  const button = useRef<HTMLButtonElement>(null);
  const label = open ? (ru ? "Скрыть" : "Hide") : (ru ? "Показать содержимое" : "Show content");
  return <div className="replay-preview" onKeyDown={event => {
    if (open && event.key === "Escape") {
      event.stopPropagation();
      setOpen(false);
      button.current?.focus();
    }
  }}>
    <button type="button" className="quiet-button" ref={button} aria-expanded={open} aria-controls={`content-${id}`}
      aria-label={`${label} · ${t.op} ${Number(id.split(":")[2]) + 1}`} onClick={() => setOpen(!open)}>{label}</button>
    <div id={`content-${id}`} hidden={!open}>
      {open && <PreviewBody base={base} id={id} lang={lang} />}
    </div>
  </div>;
}

export function RunEvidence({ runId, target, offset, lang, openTrace }: Props) {
  const ru = lang === "ru";
  const t = DASHBOARD[lang];
  const base = `/api/runs/${runId}`;
  const summary = useResource<CompactRun>(`${base}/summary`);
  const evidence = useResource<EvidencePage>(`${base}/evidence?${target ? `target=${target}` : `offset=${offset}`}`);
  const run = summary.status === "ready" ? summary.data : null;
  const page = evidence.status === "ready" ? evidence.data : null;
  const selected = useRef<HTMLAnchorElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const restore = useRef<string | null>(null);
  useLayoutEffect(() => {
    if (!page) return;
    if (page.target) selected.current?.focus();
    else if (restore.current) document.querySelector<HTMLElement>(`[data-trace-entry="${restore.current}"]`)?.focus();
    else if (offset) heading.current?.focus();
    restore.current = null;
  }, [page, offset]);

  function navigate(event: KeyboardEvent<HTMLElement>) {
    if (event.altKey || event.ctrlKey || event.metaKey || !page) return;
    const current = event.target as HTMLElement;
    if (event.key === "Escape" && page.target) {
      restore.current = `turn:${page.target.split(":")[1]}`;
      window.location.hash = `#runs/${runId}?offset=${page.offset}`;
    } else if (current.dataset.traceEntry && (event.key === "ArrowDown" || event.key === "ArrowUp")) {
      const entries = [...event.currentTarget.querySelectorAll<HTMLElement>("[data-trace-entry]")];
      entries[entries.indexOf(current) + (event.key === "ArrowDown" ? 1 : -1)]?.focus();
    } else return;
    event.preventDefault();
  }

  function pager(data: Pick<EvidencePage, "total" | "offset" | "limit">, turn?: number) {
    if (data.total <= data.limit && !data.offset) return null;
    const link = (start: number) => turn == null ? `#runs/${runId}?offset=${start}` : `#runs/${runId}/op:${turn}:${start}`;
    const end = Math.min(data.offset + data.limit, data.total);
    return <nav className="evidence-nav" aria-label={turn == null ? (ru ? "Ходы" : "Turns") : (ru ? "Операции" : "Operations")}>
      {data.offset > 0 && <a href={link(Math.max(0, data.offset - data.limit))}>‹ {ru ? "Назад" : "Previous"}</a>}
      <span>{fmtInt(Math.min(data.offset + 1, end), lang)}–{fmtInt(end, lang)} / {fmtInt(data.total, lang)}</span>
      {end < data.total && <a href={link(end)}>{ru ? "Далее" : "Next"} ›</a>}
    </nav>;
  }

  return <div className="screen evidence">
    <header className="screen-heading">
      <div className="evidence-bar"><a href="#runs">‹ {t.runs}</a>
        <button type="button" className="quiet-button" onClick={() => openTrace(page?.target ?? target)}>
          {ru ? "Открыть полную трассировку" : "Open full trace"}</button></div>
      <h1>{run ? sessionLabel(run, lang) : `${t.run} #${runId}`}</h1>
      {summary.status === "loading" && <p role="status">{t.loading}</p>}
      {summary.status === "error" && <ReadError error={summary} lang={lang} area={t.overview} />}
      {run && <p className="trace-summary">
        <span>{fmtInt(run.turns, lang)} {formatTurnsWord(run.turns, lang)}</span>
        <span>{fmtInt(run.total_tokens, lang)} {COPY[lang].tokUnit}</span>
        {run.turns > 0 && run.cost_usd != null && <span>{fmtUsd(run.cost_usd)} {run.cost_partial && t.partial}</span>}
        {run.sources.map(source => <span className="badge blue" key={source}>{source}</span>)}
      </p>}
    </header>
    <section className="panel" aria-label={t.replay} onKeyDown={navigate}>
      <div className="evidence-bar"><h2 ref={heading} tabIndex={-1}>{t.replay}</h2>
        {page && pager(page)}</div>
      {evidence.status === "loading" && <p role="status">{t.loading}</p>}
      {evidence.status === "error" && <><ReadError error={evidence} lang={lang} area={t.turn} />
        {target && <a href={`#runs/${runId}`}>{ru ? "К началу прогона" : "Go to first turn"}</a>}</>}
      {page && !page.turns.length && <p role="status">{t.emptyTrace}</p>}
      <ol className="replay-turns">
      {page?.turns.map(turn => {
        const active = page.target === turn.id;
        const expanded = active || page.target?.startsWith(`op:${turn.turn_id}:`);
        const operations = expanded ? page.operations : null;
        const failure = turn.activity?.find(item => item.is_error && ["tool_result", "file_read"].includes(item.event ?? ""))
          ?? turn.activity?.find(item => item.is_error);
        const jump = failure?.target ?? turn.id;
        return <li className="evidence-turn" key={turn.id}>
          <a className="evidence-entry replay-turn" href={expanded ? `#runs/${runId}?offset=${page.offset}` : `#runs/${runId}/${jump}`}
            onClick={() => { if (expanded) restore.current = turn.id; }}
            data-trace-entry={turn.id} aria-expanded={!!expanded} ref={active ? selected : undefined}>
            <span className="replay-heading">
              <strong><span aria-hidden="true">{expanded ? "⌄" : "›"} </span>{traceLabel(turn, lang)}</strong>
              <span>{t.session} {turn.session_id} · {turn.source}</span>
              <span>{turn.model && turn.model !== "unknown" ? turn.model : (ru ? "Модель неизвестна" : "Unknown model")}</span>
              {turn.timestamp && <time dateTime={turn.timestamp}>{fmtDate(turn.timestamp, lang)}</time>}
              <span className="evidence-usage">{[
                turn.duration_ms != null && fmtDuration(turn.duration_ms, lang),
                turn.usage_source === "truncated" ? t.partial : turn.total_tokens != null &&
                  `${turn.usage_source === "estimated" ? "≈" : ""}${fmtInt(turn.total_tokens, lang)} ${COPY[lang].tokUnit}`,
                turn.usage_source !== "truncated" && turn.cost_usd != null && fmtUsd(turn.cost_usd),
              ].filter(Boolean).join(" · ")}</span>
            </span>
            <span className="replay-flow">
              <TraceMarkers node={turn} lang={lang} />
              {turn.status_code != null && <span>HTTP {turn.status_code}{turn.status_code >= 400 && (ru ? " · Причина неизвестна" : " · Reason unknown")}</span>}
              {turn.cache_bust && !(turn.is_compaction && turn.cache_reason === "compaction") &&
                <span>{turn.cache_reason ? bustReasonLabel(turn.cache_reason, lang) : ru ? "Причина неизвестна" : "Reason unknown"}</span>}
              {!expanded && turn.activity?.map((item, index) => <span className={item.is_error ? "text-red" : undefined} key={index}>
                {index > 0 && <span aria-hidden="true">{item.index != null && item.index > index ? "… " : "→ "}</span>}
                {eventLabel(item, lang, turn.activity?.[index - 1])}{item.exit_code != null && ` (${ru ? "код" : "exit"} ${item.exit_code})`}
              </span>)}
              {!expanded && !turn.activity?.length && !turn.status_code && <span>{ru ? "Открыть ход" : "Inspect turn"}</span>}
            </span>
          </a>
          {operations && <div className="evidence-ops">
            <div className="evidence-export">
              <a href={`${base}/evidence/export?target=${turn.id}`} download>
                {ru ? "Скачать данные хода" : "Download turn evidence"} · JSON
              </a>
              <span>{operations.total > operations.limit && (ru ? `Первые ${operations.limit} операций. ` : `First ${operations.limit} operations. `)}
                {ru ? "ID и показатели без текста и аргументов." : "IDs and metrics without content or arguments."}</span>
            </div>
            {turn.snapshot && <Snapshot facts={turn.snapshot} lang={lang} />}
            {turn.turn_id != null && <ReplayContext key={page.target} runId={runId} turnId={turn.turn_id} lang={lang}
              replay={() => selected.current?.focus()} />}
            {pager(operations, turn.turn_id)}
            {!operations.total && <p>{t.noPayload}</p>}
            {operations.items.map(op => <div key={op.id} className="replay-operation">
              <a className="evidence-entry" href={`#runs/${runId}/${op.id}`}
                data-trace-entry={op.id} aria-current={page.target === op.id ? "true" : undefined}
                ref={page.target === op.id ? selected : undefined}>
                <span>#{Number(op.id.split(":")[2]) + 1}</span>
                <strong>{eventLabel(op, lang)}</strong>
                {op.event === "tool_call" && op.tool && <span>{t.tool_call}</span>}
                <EventStatus item={op} lang={lang} />
                {op.direct_tokens != null && <span className="evidence-usage">{fmtInt(op.direct_tokens, lang)} {COPY[lang].tokUnit}</span>}
              </a>
              <Preview base={base} id={op.id} lang={lang} />
              {page.target === op.id && <a className="operation-export" href={`${base}/evidence/export?target=${op.id}`} download>
                {ru ? "Скачать данные операции" : "Download operation evidence"} #{Number(op.id.split(":")[2]) + 1} · JSON
              </a>}
            </div>)}
          </div>}
        </li>;
      })}
      </ol>
    </section>
  </div>;
}
