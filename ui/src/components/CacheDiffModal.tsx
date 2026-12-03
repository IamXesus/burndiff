import { type RefObject, useId } from "react";
import { type CacheDiff, type Turn, useResource } from "../api";
import { number, usd } from "../format";

export function CacheDiffModal({ dialogRef, turn, onClose }: {
  dialogRef: RefObject<HTMLDialogElement | null>;
  turn: Turn | null;
  onClose: () => void;
}) {
  const title = useId();
  const diff = useResource<CacheDiff>(turn ? `/api/turns/${turn.id}/cache-diff` : null);

  return (
    <dialog ref={dialogRef} aria-labelledby={title} onClose={onClose}>
      <header className="dialog-heading">
        <h1 id={title}>Cache bust{turn ? ` · Call ${turn.turn_index + 1}` : ""}</h1>
        <form method="dialog"><button autoFocus>Close</button></form>
      </header>
      {turn && diff.status === "loading" && <progress aria-label="Loading cache diff" />}
      {diff.status === "error" && <p role="alert">Could not load cache diff. {diff.message}</p>}
      {diff.status === "ready" && (
        <>
          <dl className="diff-metrics">
            <div><dt>Wasted tokens</dt><dd>{number(diff.data.cache_bust_wasted_tokens)}</dd></div>
            <div><dt>Wasted cost</dt><dd>{usd(diff.data.cache_bust_cost_usd)}</dd></div>
            <div><dt>Reason</dt><dd>{diff.data.cache_bust_reason?.replaceAll("_", " ") ?? "—"}</dd></div>
          </dl>
          {diff.data.cache_bust_jsonpath && <p className="diff-path">JSONPath <code>{diff.data.cache_bust_jsonpath}</code></p>}
          {diff.data.cache_bust_diff ? (
            <pre className="diff-code" tabIndex={0} aria-label="Unified diff with five lines of context">
              {diff.data.cache_bust_diff.split("\n").map((line, index) => (
                <span key={index} data-change={line[0]}>{line}{"\n"}</span>
              ))}
            </pre>
          ) : <p className="muted">{diff.data.cache_bust_reason === "prefix_unavailable"
            ? "Prefix unavailable. No diff was captured for this call."
            : "No prefix diff was captured for this call."}</p>}
        </>
      )}
    </dialog>
  );
}
