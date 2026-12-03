import { useRef, useState } from "react";
import { type FlameMetric, type Run, type RunDetail, type Turn, useResource } from "../api";
import { CacheDiffModal } from "../components/CacheDiffModal";
import { FindingsList } from "../components/FindingsList";
import { Flamegraph, MetricSelect } from "../components/Flamegraph";
import { StageBar } from "../components/StageBar";
import { TimelineChart } from "../components/TimelineChart";
import { number, runLabel, usd } from "../format";

export function ProfilerPage({ runs }: { runs: Run[] }) {
  const [id, setId] = useState(() =>
    (runs.find((run) => run.source === "demo" && run.version === "v1") ?? runs[runs.length - 1]).id,
  );
  const run = useResource<RunDetail>(`/api/runs/${id}`);

  return (
    <>
      <div className="page-heading">
        <h1>Profiler</h1>
        <label className="field">
          <span>Run</span>
          <select value={id} onChange={(event) => setId(Number(event.target.value))}>
            {runs.map((run) => <option key={run.id} value={run.id}>{runLabel(run)}</option>)}
          </select>
        </label>
      </div>
      {run.status === "loading" && <progress aria-label="Loading run" />}
      {run.status === "error" && <p role="alert">Could not load run. {run.message}</p>}
      {run.status === "ready" && <Profile key={id} run={run.data} />}
    </>
  );
}

function Profile({ run }: { run: RunDetail }) {
  const [stage, setStage] = useState<string | null>(null);
  const [metric, setMetric] = useState<FlameMetric>("quadratic_tokens");
  const [sessionId, setSessionId] = useState<number>();
  const [bust, setBust] = useState<Turn | null>(null);
  const dialog = useRef<HTMLDialogElement>(null);

  const sessions = run.sessions.filter((session) => stage === null || session.stages.includes(stage));
  const activeSession = sessions.find((session) => session.id === sessionId) ?? sessions[0];
  const timeline = useResource<{ turns: Turn[] }>(
    activeSession ? `/api/sessions/${activeSession.id}/timeline` : null,
  );
  const summary = stage === null ? run.metrics : run.stages[stage];
  const graph = stage === null ? run.flamegraph : run.flamegraph.children[stage];
  const busts = summary.cache_busts_count;
  const stats = [
    { label: "Total tokens", value: number(summary.total_tokens) },
    { label: "Total cost", value: usd(summary.cost_usd) },
    { label: "Cache hit rate", value: `${number(summary.cache_hit_percent)}%` },
    { label: "Cache busts", value: number(busts), danger: busts !== null && busts > 0 },
  ];

  return (
    <>
      <dl className="kpis">
        {stats.map((stat) => (
          <div className="kpi" key={stat.label} data-danger={stat.danger || undefined}>
            <dt>{stat.label}</dt>
            <dd>{stat.value}</dd>
          </div>
        ))}
      </dl>
      <StageBar stages={Object.keys(run.stages)} active={stage} onChange={setStage} />
      <section className="panel graph-panel">
        <div className="section-heading">
          <h2>Quadratic Burn Flamegraph</h2>
          <MetricSelect metric={metric} onChange={setMetric} />
        </div>
        <Flamegraph key={stage} root={graph} metric={metric} stage={stage ?? undefined} />
      </section>
      <div className="profiler-columns">
        <section className="panel">
          <div className="section-heading">
            <h2>Context Growth &amp; Cache-Bust Timeline</h2>
            {activeSession && (
              <label className="field inline-field">
                <span>Session</span>
                <select value={activeSession.id} onChange={(event) => setSessionId(Number(event.target.value))}>
                  {sessions.map((session) => (
                    <option key={session.id} value={session.id}>
                      #{session.id}{session.is_sidechain ? " · sidechain" : ""}
                    </option>
                  ))}
                </select>
              </label>
            )}
          </div>
          {!activeSession ? <p className="muted">No sessions captured yet.</p> : null}
          {activeSession && timeline.status === "loading" && <progress aria-label="Loading timeline" />}
          {timeline.status === "error" && <p role="alert">Could not load timeline. {timeline.message}</p>}
          {timeline.status === "ready" && (
            <TimelineChart
              turns={timeline.data.turns.filter((turn) => stage === null || turn.stage === stage)}
              onBust={(turn) => {
                setBust(turn);
                dialog.current?.showModal();
              }}
            />
          )}
        </section>
        <section className="panel">
          <h2>Top Waste Findings</h2>
          <FindingsList findings={run.findings} stage={stage} sessions={sessions} />
        </section>
      </div>
      <CacheDiffModal dialogRef={dialog} turn={bust} onClose={() => setBust(null)} />
    </>
  );
}
