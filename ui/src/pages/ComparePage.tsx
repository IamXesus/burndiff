import { useState } from "react";
import {
  type Comparison, type FlameMetric, type Metric, type MetricValue,
  type Run, type Statistic, metrics, useResource,
} from "../api";
import { Flamegraph, MetricSelect } from "../components/Flamegraph";
import { metricValue, number, orderedStages, runLabel, stageLabel } from "../format";

export function ComparePage({ runs }: { runs: Run[] }) {
  const flows = [...new Set(runs.flatMap((run) => run.flow ? [run.flow] : []))].sort();
  const [flow, selectFlow] = useState(() =>
    runs.find((run) => run.source === "demo")?.flow ??
    (flows.length === 1 && runs.every((run) => run.flow === flows[0]) ? flows[0] : ""),
  );
  const eligible = flow ? runs.filter((run) => run.flow === flow) : runs;

  return (
    <>
      <div className="page-heading">
        <h1>Compare</h1>
        {flows.length > 0 && (
          <label className="field">
            <span>Workflow</span>
            <select value={flow} onChange={(event) => selectFlow(event.target.value)}>
              <option value="">All workflows</option>
              {flows.map((flow) => <option key={flow}>{flow}</option>)}
            </select>
          </label>
        )}
      </div>
      <ComparisonView key={flow} flow={flow} runs={eligible} />
    </>
  );
}

function ComparisonView({ flow, runs }: { flow: string; runs: Run[] }) {
  const runOptions = runs.map((run) => ({ value: String(run.id), label: runLabel(run) }));
  const runIds = new Set(runOptions.map((option) => option.value));
  // The comparison endpoint resolves a numeric reference as an ID first.
  const versions = flow ? [...new Set(runs.flatMap((run) =>
    run.version && !runIds.has(run.version) ? [run.version] : [],
  ))].sort((a, b) => a.localeCompare(b, undefined, { numeric: true })) : [];
  const [a, setA] = useState(() => versions[0] ?? runOptions[0].value);
  const [b, setB] = useState(() => versions[1] ??
    (versions.length === 0 ? runOptions[1]?.value : undefined) ?? "");
  const [metric, setMetric] = useState<FlameMetric>("quadratic_tokens");
  const [stat, setStat] = useState<Statistic>("median");
  const query = new URLSearchParams({ a, b, ...(flow ? { flow } : {}) });
  const result = useResource<Comparison>(a && b ? `/api/compare?${query}` : null);

  function selector(label: string, value: string, onChange: (value: string) => void) {
    return (
      <label className="field">
        <span>{label}</span>
        <select value={value} onChange={(event) => onChange(event.target.value)}>
          <option value="" disabled>Choose a version or run</option>
          {versions.length > 0 && (
            <optgroup label="Versions">{versions.map((version) => <option key={version}>{version}</option>)}</optgroup>
          )}
          <optgroup label="Runs">{runOptions.map((run) => (
            <option key={run.value} value={run.value}>{run.label}</option>
          ))}</optgroup>
        </select>
      </label>
    );
  }

  return (
    <>
      <div className="compare-selectors panel">
        {selector("Baseline (A)", a, setA)}
        {selector("Candidate (B)", b, setB)}
      </div>
      {(!a || !b) && <p className="muted">Choose two runs or versions to compare.</p>}
      {a && b && result.status === "loading" && <progress aria-label="Loading comparison" />}
      {result.status === "error" && <p role="alert">Could not compare runs. {result.message}</p>}
      {result.status === "ready" && (
        <>
          <section className="panel">
            <div className="section-heading">
              <h2>Quadratic Burn Flamegraphs</h2>
              <MetricSelect metric={metric} onChange={setMetric} />
            </div>
            <div className="compare-graphs">
              {(["a", "b"] as const).map((side) => {
                const reference = side === "a" ? a : b;
                const count = result.data[`${side}_run_ids`].length;
                return (
                  <section key={side} className="compare-graph">
                    <h3>{side === "a" ? "Baseline" : "Candidate"} · {runIds.has(reference) ? `#${reference}` : reference}</h3>
                    {count > 1 && <p className="muted">Sum across {count} runs</p>}
                    <Flamegraph key={`${a}/${b}`} root={result.data.flamegraphs[side]} metric={metric} />
                  </section>
                );
              })}
            </div>
          </section>
          <section className="panel compare-deltas">
            <div className="section-heading">
              <h2 id="comparison-metrics">Metric deltas</h2>
              {result.data.mode === "group" && (
                <label className="field inline-field">
                  <span>Across runs</span>
                  <select value={stat} onChange={(event) => setStat(event.target.value as Statistic)}>
                    <option value="median">Median</option>
                    <option value="p90">p90</option>
                  </select>
                </label>
              )}
            </div>
            <DeltaTable result={result.data} statistic={stat} />
          </section>
        </>
      )}
    </>
  );
}

function DeltaTable({ result, statistic }: { result: Comparison; statistic: Statistic }) {
  const read = (value: MetricValue) => value !== null && typeof value === "object" ? value[statistic] : value;
  const stages = orderedStages(Object.keys(result.stages));

  return (
    <div className="table-scroll" tabIndex={0} role="region" aria-labelledby="comparison-metrics">
      <table className="delta-table">
        <thead>
          <tr>
            <th scope="col">Metric</th><th scope="col">Baseline</th><th scope="col">Candidate</th>
            <th scope="col">Δ B − A</th><th scope="col">Δ %</th>
          </tr>
        </thead>
        {[null, ...stages].map((stage) => {
          const values = stage === null ? result : result.stages[stage];
          return (
            <tbody key={stage ?? ""}>
              <tr className="table-section"><th scope="rowgroup" colSpan={5}>{stage === null ? "All stages" : stageLabel(stage)}</th></tr>
              {(Object.keys(metrics) as Metric[]).map((key) => {
                const baseline = read(values.a[key]);
                const delta = read(values.delta[key]);
                const percent = baseline !== null && baseline !== 0 && delta !== null
                  ? 100 * delta / baseline : null;
                return (
                  <tr key={key}>
                    <th scope="row">{metrics[key]}</th>
                    <td>{metricValue(key, baseline)}</td>
                    <td>{metricValue(key, read(values.b[key]))}</td>
                    <td>{metricValue(key, delta, true)}</td>
                    <td>{percent === null ? "—" : `${percent > 0 ? "+" : ""}${number(percent)}%`}</td>
                  </tr>
                );
              })}
            </tbody>
          );
        })}
      </table>
    </div>
  );
}
