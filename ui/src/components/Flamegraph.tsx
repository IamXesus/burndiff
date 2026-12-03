import { useLayoutEffect, useRef, useState } from "react";
import { flameMetrics, type FlameMetric, type FlameNode } from "../api";
import { number, orderedStages, stageLabel, usd } from "../format";

interface Frame {
  node: FlameNode;
  path: string[];
  start: number;
  width: number;
  stage?: string;
}

function value(node: FlameNode, metric: FlameMetric) {
  return metric === "cost_usd" ? node.quadratic_cost_usd : node[metric];
}

function layout(root: FlameNode, metric: FlameMetric, stage?: string) {
  const rows: Frame[][] = [];
  const total = value(root, metric);

  function visit(frame: Frame, depth: number) {
    (rows[depth] ??= []).push(frame);
    const entries = Object.entries(frame.node.children);
    const children = frame.stage
      ? entries.sort(([, a], [, b]) => value(b, metric) - value(a, metric))
      : orderedStages(entries.map(([name]) => name)).map((name) => [name, frame.node.children[name]] as const);
    let start = frame.start;
    for (const [name, child] of children) {
      const width = 100 * value(child, metric) / total;
      if (width <= 0) continue;
      visit({ node: child, path: [...frame.path, name], start, width, stage: frame.stage ?? name }, depth + 1);
      start += width;
    }
  }

  if (total > 0) visit({ node: root, path: [], start: 0, width: 100, stage }, 0);
  return rows;
}

export function MetricSelect({ metric, onChange }: {
  metric: FlameMetric;
  onChange: (metric: FlameMetric) => void;
}) {
  return (
    <label className="field inline-field">
      <span>Width by</span>
      <select value={metric} onChange={(event) => onChange(event.target.value as FlameMetric)}>
        {Object.entries(flameMetrics).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
      </select>
    </label>
  );
}

export function Flamegraph({ root, metric, stage }: {
  root: FlameNode;
  metric: FlameMetric;
  stage?: string;
}) {
  const [path, setPath] = useState<string[]>([]);
  const currentLabel = useRef<HTMLSpanElement>(null);
  const moveFocus = useRef(false);
  const ancestry = [root];
  for (const name of path) {
    ancestry.push(ancestry[ancestry.length - 1].children[name]);
  }
  const current = ancestry[ancestry.length - 1];
  const rows = layout(current, metric, stage ?? path[0]);
  const amount = (node: FlameNode) => metric === "cost_usd"
    ? usd(value(node, metric)) : `${number(value(node, metric))} tok`;

  useLayoutEffect(() => {
    if (moveFocus.current) {
      currentLabel.current?.focus();
      moveFocus.current = false;
    }
  }, [path]);

  function zoom(target: string[]) {
    moveFocus.current = true;
    setPath(target);
  }

  return (
    <div className="flamegraph">
      <nav className="crumbs" aria-label="Flamegraph zoom">
        {ancestry.slice(0, -1).map((node, depth) => (
          <span key={depth}>
            <button type="button" onClick={() => zoom(path.slice(0, depth))}>
              {depth === 1 && !stage ? stageLabel(node.name) : node.name}
            </button>
            <span aria-hidden="true"> / </span>
          </span>
        ))}
        <span ref={currentLabel} tabIndex={-1} aria-current="location">
          {stage && path.length === 0 || !stage && path.length === 1 ? stageLabel(current.name) : current.name}
        </span>
      </nav>
      {rows.length ? (
        <div className="flame-rows" aria-label={`Flamegraph width by ${flameMetrics[metric]}`}>
          {rows.map((row, depth) => (
            <div className="flame-row" key={depth}>
              {row.map((frame) => {
                const label = frame.path.length === 1 && !stage && path.length === 0
                  ? stageLabel(frame.node.name) : frame.node.name;
                const style = { insetInlineStart: `${frame.start}%`, width: `${frame.width}%` };
                const title = `${label} · ${amount(frame.node)}`;
                return frame.path.length ? (
                  <button
                    className="frame"
                    data-stage={frame.stage}
                    key={JSON.stringify(frame.path)}
                    style={style}
                    type="button"
                    title={title}
                    aria-label={`Zoom into ${title}`}
                    onClick={() => zoom([...path, ...frame.path])}
                  ><span>{label}</span></button>
                ) : (
                  <div className="frame frame-root" key="root" data-stage={frame.stage} style={style} title={title}>
                    <span>{label}</span><span>{amount(frame.node)}</span>
                  </div>
                );
              })}
            </div>
          ))}
        </div>
      ) : <p className="muted">No attributed {metric === "cost_usd" ? "cost" : "tokens"} for this selection.</p>}
    </div>
  );
}
