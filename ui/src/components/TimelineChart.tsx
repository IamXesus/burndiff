import type { Turn } from "../api";
import { number } from "../format";

export function TimelineChart({ turns, onBust }: {
  turns: Turn[];
  onBust: (turn: Turn) => void;
}) {
  if (turns.length === 0) return <p className="muted">No calls for this selection.</p>;
  const maxInput = Math.max(1, ...turns.map((turn) => turn.input_tokens));
  const axisStep = turns.length <= 12 ? 1 : 5;
  return (
    <>
      <div className="chart-key" aria-hidden="true">
        <span><i className="key-input" /> Total input</span>
        <span><i className="key-cached" /> Cache read</span>
        <span><i className="key-bust" /> Confirmed bust</span>
      </div>
      <div className="timeline-layout">
        <div className="timeline-axis" aria-hidden="true">
          <span>{number(maxInput)}</span><span>{number(Math.round(maxInput / 2))}</span><span>0</span>
        </div>
        <div className="timeline-scroll" tabIndex={0} role="region" aria-label="Context growth timeline in input tokens">
          <div className="timeline-plot">
            {turns.map((turn, index) => {
              const input = 100 * turn.input_tokens / maxInput;
              const cached = 100 * turn.cached_read_tokens / maxInput;
              const label = `Call ${turn.turn_index + 1}`;
              return (
                <div className="turn-column" key={turn.id}>
                  <div className="turn-bars">
                    <div className="turn-input" style={{ height: `${input}%` }}
                      title={`${label} · ${number(turn.input_tokens)} input · ${number(turn.cached_read_tokens)} cache read`} />
                    <div className="turn-cached" style={{ height: `${cached}%` }} aria-hidden="true" />
                    {turn.cache_bust_confirmed === 1 && (
                      <button
                        type="button"
                        className="bust-marker"
                        style={{ bottom: `clamp(0px, calc(${input}% - 12px), calc(100% - 24px))` }}
                        aria-label={`Inspect cache bust · ${label}`}
                        title={`Confirmed cache bust · ${label}`}
                        onClick={() => onBust(turn)}
                      ><span aria-hidden="true" /></button>
                    )}
                  </div>
                  <span className="turn-label" aria-hidden="true">
                    {(index % axisStep === 0 || index === turns.length - 1) ? turn.turn_index + 1 : ""}
                  </span>
                </div>
              );
            })}
          </div>
        </div>
      </div>
      <details className="timeline-values">
        <summary>Call data</summary>
        <div className="table-scroll" tabIndex={0} role="region" aria-label="Timeline data">
          <table>
            <thead><tr><th scope="col">Call</th><th scope="col">Input tokens</th><th scope="col">Cache read</th><th scope="col">Cache bust</th></tr></thead>
            <tbody>{turns.map((turn) => (
              <tr key={turn.id}>
                <th scope="row">{turn.turn_index + 1}</th>
                <td>{number(turn.input_tokens)}</td>
                <td>{number(turn.cached_read_tokens)}</td>
                <td>{turn.cache_bust_confirmed === 1 ? "Confirmed" : "—"}</td>
              </tr>
            ))}</tbody>
          </table>
        </div>
      </details>
    </>
  );
}
