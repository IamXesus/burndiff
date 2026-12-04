import { useCallback, useEffect, useId, useRef } from "react";
import { createPortal } from "react-dom";
import { type TimelineTurn, type TurnCacheDiff, useResource } from "../api";
import { fmtInt, fmtUsd } from "../format";
import { COPY, type Lang, bustReasonLabel, stageLabel } from "../i18n";

interface Props {
  turn: TimelineTurn | null;
  onClose: () => void;
  lang: Lang;
}

const FOCUSABLE_SELECTOR =
  'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), summary, [tabindex]:not([tabindex="-1"])';

function setBackgroundInert(inert: boolean): void {
  const shell = document.getElementById("app-shell") as
    | (HTMLElement & { inert: boolean })
    | null;
  if (!shell) return;
  shell.inert = inert;
  if (inert) {
    shell.setAttribute("aria-hidden", "true");
  } else {
    shell.removeAttribute("aria-hidden");
  }
}

function diffLineClass(line: string): string {
  if (line.startsWith("@@") || line.startsWith("---") || line.startsWith("+++")) {
    return "diff-line hunk mono";
  }
  if (line.startsWith("-")) return "diff-line minus mono";
  if (line.startsWith("+")) return "diff-line plus mono";
  return "diff-line ctx mono";
}

export function TurnDrawer({ turn, onClose, lang }: Props) {
  const t = COPY[lang];
  const titleId = useId();
  const drawerRef = useRef<HTMLElement>(null);
  const closeBtnRef = useRef<HTMLButtonElement>(null);
  const diffRes = useResource<TurnCacheDiff>(
    turn ? `/api/turns/${turn.id}/cache-diff` : null,
  );

  const handleClose = useCallback(() => {
    setBackgroundInert(false);
    onClose();
  }, [onClose]);

  useEffect(() => {
    if (!turn) return;
    setBackgroundInert(true);
    closeBtnRef.current?.focus();

    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        handleClose();
        return;
      }
      if (event.key === "Tab" && drawerRef.current) {
        const focusables = Array.from(
          drawerRef.current.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR),
        ).filter((el) => el.offsetParent !== null || el === closeBtnRef.current);

        if (focusables.length === 0) {
          event.preventDefault();
          drawerRef.current.focus();
          return;
        }
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        const active = document.activeElement as HTMLElement | null;

        if (!active || !drawerRef.current.contains(active)) {
          event.preventDefault();
          (event.shiftKey ? last : first).focus();
        } else if (event.shiftKey && active === first) {
          event.preventDefault();
          last.focus();
        } else if (!event.shiftKey && active === last) {
          event.preventDefault();
          first.focus();
        }
      }
    };

    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      setBackgroundInert(false);
    };
  }, [turn, handleClose]);

  if (!turn) return null;

  const detail = diffRes.status === "ready" ? diffRes.data : null;
  const cached = detail ? detail.cached_read_tokens : turn.cached_read_tokens;
  const cacheWrite = detail ? detail.cache_write_tokens : turn.cache_write_tokens;
  const uncached = detail ? detail.uncached_tokens : turn.uncached_tokens;
  const output = detail ? detail.output_tokens : turn.output_tokens;
  const total = cached + cacheWrite + uncached + output;
  const costUsd = detail ? detail.cost_usd : turn.cost_usd;
  const model = detail ? detail.model : turn.model;
  const stage = detail ? detail.stage : turn.stage;
  const latencyMs = detail ? detail.latency_ms : turn.latency_ms;
  const sessionId = detail ? detail.session_id : turn.session_id;
  const turnIndex = detail ? detail.turn_index : turn.turn_index;
  const confirmed = detail ? detail.cache_bust_confirmed : turn.cache_bust_confirmed;
  const reason = detail ? detail.cache_bust_reason : turn.cache_bust_reason;
  const jsonPath = detail?.cache_bust_jsonpath ?? null;
  const diffText = detail?.cache_bust_diff ?? null;
  const wastedTok = detail
    ? detail.cache_bust_wasted_tokens
    : turn.cache_bust_wasted_tokens;
  const wastedCost = detail ? detail.cache_bust_cost_usd : turn.cache_bust_cost_usd;

  const subParts = [
    stageLabel(stage, lang),
    model ?? "—",
    t.drawerSessionCall(sessionId, turnIndex),
  ];
  if (latencyMs !== null && latencyMs !== undefined) {
    subParts.push(`${fmtInt(latencyMs, lang)} ms`);
  }

  const diffLines = diffText ? diffText.replace(/\n$/, "").split("\n") : [];

  const overlay = (
    <>
      <div
        className="drawer-backdrop"
        onClick={handleClose}
        aria-hidden="true"
      />
      <aside
        ref={drawerRef}
        className="drawer"
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        tabIndex={-1}
        data-turn-id={turn.id}
      >
        <div className="drawer-head">
          <h2 id={titleId}>{t.drawerTurnTitle(turn.run_turn_number)}</h2>
          <button
            ref={closeBtnRef}
            type="button"
            className="drawer-close"
            aria-label={t.drawerClose}
            onClick={handleClose}
          >
            ✕
          </button>
        </div>

        <div className="drawer-sub">{subParts.join(" · ")}</div>

        <dl className="kv-list">
          <div className="kv-row">
            <dt>{t.kvCached}</dt>
            <dd className="tabular">
              {fmtInt(cached, lang)} {t.tokUnit}
            </dd>
          </div>
          {cacheWrite > 0 ? (
            <div className="kv-row">
              <dt>{t.kvCacheWrite}</dt>
              <dd className="tabular">
                {fmtInt(cacheWrite, lang)} {t.tokUnit}
              </dd>
            </div>
          ) : null}
          <div className="kv-row">
            <dt>{t.kvUncached}</dt>
            <dd className="tabular">
              {fmtInt(uncached, lang)} {t.tokUnit}
            </dd>
          </div>
          <div className="kv-row">
            <dt>{t.kvOutput}</dt>
            <dd className="tabular">
              {fmtInt(output, lang)} {t.tokUnit}
            </dd>
          </div>
          <div className="kv-row">
            <dt>{t.kvTotal}</dt>
            <dd className="tabular">
              {fmtInt(total, lang)} {t.tokUnit}
            </dd>
          </div>
          <div className="kv-row">
            <dt>{t.kvCost}</dt>
            <dd className="tabular">{fmtUsd(costUsd)}</dd>
          </div>
          <div className="kv-row">
            <dt>{t.kvModel}</dt>
            <dd className="mono">{model ?? "—"}</dd>
          </div>
          <div className="kv-row">
            <dt>{t.kvStage}</dt>
            <dd>{stageLabel(stage, lang)}</dd>
          </div>
          {latencyMs !== null && latencyMs !== undefined ? (
            <div className="kv-row">
              <dt>{t.kvLatency}</dt>
              <dd className="tabular">{fmtInt(latencyMs, lang)} ms</dd>
            </div>
          ) : null}
        </dl>

        {diffRes.status === "loading" ? (
          <progress className="loading-bar" aria-label={t.loadingTurn} />
        ) : null}
        {diffRes.status === "error" ? (
          <p className="alert-banner" role="alert">
            {diffRes.message}
          </p>
        ) : null}

        {confirmed === 1 ? (
          <div className="callout" data-cache-status="confirmed_bust">
            <div>
              <strong>{t.drawerBustTitle}</strong> — {t.drawerReason}:{" "}
              {bustReasonLabel(reason, lang)}{" "}
              {reason ? <span className="mono">({reason})</span> : null}
              {jsonPath ? (
                <>
                  , {t.drawerPath}: <code>{jsonPath}</code>
                </>
              ) : null}
            </div>
            <div>
              {t.drawerWasted(
                wastedTok !== null && wastedTok !== undefined
                  ? fmtInt(wastedTok, lang)
                  : "—",
                fmtUsd(wastedCost),
              )}
            </div>
          </div>
        ) : reason === "prefix_drift_unconfirmed" ? (
          <div className="callout callout-info" data-cache-status="prefix_drift_unconfirmed">
            <div>
              <strong>{t.drawerDriftTitle}</strong>
            </div>
            <div>{t.drawerDriftBody}</div>
            {jsonPath ? (
              <div>
                {t.drawerPath}: <code>{jsonPath}</code>
              </div>
            ) : null}
          </div>
        ) : turnIndex === 0 ? (
          <div className="callout callout-neutral" data-cache-status="first_turn">
            <strong>{t.drawerFirstTurn}</strong>
          </div>
        ) : !reason ? (
          <div className="callout callout-calm" data-cache-status="no_bust">
            <strong>{t.drawerNoBust}</strong>
          </div>
        ) : (
          <div className="callout callout-neutral" data-cache-status="other">
            <strong>{bustReasonLabel(reason, lang)}</strong>
          </div>
        )}

        {diffLines.length > 0 ? (
          <div>
            <div className="diff-heading">{t.drawerDiffHeading}</div>
            <div
              className="diff-box"
              role="region"
              aria-label={t.drawerDiffAria}
            >
              {diffLines.map((line, idx) => (
                <div key={idx} className={diffLineClass(line)}>
                  {line || " "}
                </div>
              ))}
            </div>
          </div>
        ) : null}
      </aside>
    </>
  );

  return createPortal(overlay, document.body);
}
