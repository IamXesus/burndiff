import type { Metrics } from "../api";
import { fmtTok, fmtUsd, orderedStages } from "../format";
import { COPY, type Lang, stageLabel } from "../i18n";

interface Props {
  total: Metrics;
  stages: Record<string, Metrics>;
  activeStage: string;
  onSelect: (stage: string) => void;
  lang: Lang;
}

export function StagePipeline({ total, stages, activeStage, onSelect, lang }: Props) {
  const t = COPY[lang];
  const keys = orderedStages(Object.keys(stages));

  const useCost = keys.every((k) => stages[k]?.cost_usd !== null);
  const rawMax = Math.max(
    0,
    ...keys.map((k) => {
      const m = stages[k];
      return useCost ? (m?.cost_usd ?? 0) : (m?.total_tokens ?? 0);
    }),
  );

  const items = [
    {
      key: "all",
      label: t.allStages,
      turns: total.turns,
      cost: total.cost_usd,
      tokens: total.total_tokens,
      pct: 100,
    },
    ...keys.map((key) => {
      const m = stages[key];
      const val = useCost ? (m.cost_usd ?? 0) : m.total_tokens;
      return {
        key,
        label: stageLabel(key, lang),
        turns: m.turns,
        cost: m.cost_usd,
        tokens: m.total_tokens,
        pct: rawMax > 0 ? Math.min(100, (val / rawMax) * 100) : 0,
      };
    }),
  ];

  return (
    <section className="card">
      <div className="card-head">
        <h2>{t.pipelineTitle}</h2>
      </div>
      <p className="card-sub">{t.pipelineSub}</p>
      <div className="pipeline" role="group" aria-label={t.pipelineTitle}>
        {items.map((item) => {
          const active = activeStage === item.key;
          return (
            <button
              key={item.key}
              type="button"
              className={`pipe-item${active ? " active" : ""}`}
              aria-pressed={active}
              onClick={() => onSelect(item.key)}
            >
              <div className="name">{item.label}</div>
              <div className="meta tabular">
                {item.turns} {t.turnsShort} · {fmtUsd(item.cost)} · {fmtTok(item.tokens)}{" "}
                {t.tokUnit}
              </div>
              <div className="bar-track" aria-hidden="true">
                <div className="bar-fill" style={{ width: `${item.pct}%` }} />
              </div>
            </button>
          );
        })}
      </div>
    </section>
  );
}
