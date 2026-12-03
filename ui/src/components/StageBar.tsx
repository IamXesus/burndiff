import { orderedStages, stageLabel } from "../format";

interface Props {
  stages: string[];
  active: string | null;
  onChange: (stage: string | null) => void;
}

export function StageBar({ stages, active, onChange }: Props) {
  return (
    <div className="stage-bar" role="group" aria-label="Workflow stage">
      <button type="button" aria-pressed={active === null} onClick={() => onChange(null)}>
        All stages
      </button>
      {orderedStages(stages).map((stage) => (
        <button key={stage} type="button" aria-pressed={active === stage} onClick={() => onChange(stage)}>
          <span className="stage-dot" data-stage={stage} aria-hidden="true" />
          {stageLabel(stage)}
        </button>
      ))}
    </div>
  );
}
