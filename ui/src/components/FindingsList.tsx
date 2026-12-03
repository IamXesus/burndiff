import type { Findings, Session } from "../api";
import { number, usd } from "../format";

export function FindingsList({ findings, stage, sessions }: {
  findings: Findings;
  stage: string | null;
  sessions: Session[];
}) {
  const explosions = findings.tool_output_explosion.filter((item) => !stage || stage === item.stage);
  const reads = findings.file_reread.filter((item) => !stage || item.stages.includes(stage));
  const loops = findings.thrashing_loop.filter((item) => !stage || stage === item.stage);
  const schemas = stage
    ? findings.schema_tax.filter((item) => sessions.some((session) => session.id === item.session_id))
    : findings.schema_tax;

  if (explosions.length + reads.length + loops.length + schemas.length === 0) {
    return <p className="muted">No waste findings for this selection.</p>;
  }

  return (
    <ul className="findings">
      {explosions.map((item, index) => (
        <li key={`explosion-${index}`}>
          <strong>Tool output explosion</strong>
          <code>{item.location}</code>
          <span>{number(item.quadratic_tokens)} quadratic tokens</span>
          <span>Potential savings {number(item.saved_tokens)} tok · {usd(item.saved_cost_usd)}</span>
          {item.preview && <details><summary>Output preview</summary><p>{item.preview}</p></details>}
        </li>
      ))}
      {reads.map((item) => (
        <li key={`reread-${item.target_path}`}>
          <strong>File re-read</strong><code>{item.target_path}</code>
          <span>{item.count} reads{item.post_compaction ? " · after compaction" : ""}
            {item.cross_subagent ? " · across sessions" : ""}</span>
        </li>
      ))}
      {loops.map((item, index) => (
        <li key={`loop-${index}`}>
          <strong>Thrashing loop</strong><code>{item.tool_name}</code>
          <span>{item.count} calls · {item.repeated_args ? "repeated arguments" : "consecutive errors"}</span>
        </li>
      ))}
      {schemas.map((item) => (
        <li key={`schema-${item.session_id}`}>
          <strong>Schema tax</strong>
          <span>Session {item.session_id} · {number(item.input_percent)}% of input</span>
          {item.unused_tools.length > 0 && <span>Unused tools {item.unused_tools.join(", ")}</span>}
        </li>
      ))}
    </ul>
  );
}
