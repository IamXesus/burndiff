import { useCallback, useLayoutEffect, useRef, useState } from "react";

export interface TooltipData {
  title: string;
  rows: [string, string][];
  x: number;
  y: number;
}

export interface TooltipHandlers {
  show: (x: number, y: number, title: string, rows: [string, string][]) => void;
  hide: () => void;
}

export function useTooltip(): {
  tooltip: TooltipData | null;
  handlers: TooltipHandlers;
} {
  const [tooltip, setTooltip] = useState<TooltipData | null>(null);

  const show = useCallback(
    (x: number, y: number, title: string, rows: [string, string][]) => {
      setTooltip({ x, y, title, rows });
    },
    [],
  );

  const hide = useCallback(() => {
    setTooltip(null);
  }, []);

  return { tooltip, handlers: { show, hide } };
}

export function VizTooltip({ data }: { data: TooltipData | null }) {
  const ref = useRef<HTMLDivElement>(null);
  const [pos, setPos] = useState<{ left: number; top: number }>({ left: 0, top: 0 });

  useLayoutEffect(() => {
    if (!data || !ref.current) return;
    const pad = 14;
    let x = data.x + pad;
    let y = data.y + pad;
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const rect = ref.current.getBoundingClientRect();
    if (x + rect.width > vw - 8) x = Math.max(8, data.x - rect.width - pad);
    if (y + rect.height > vh - 8) y = Math.max(8, data.y - rect.height - pad);
    setPos({ left: x, top: y });
  }, [data]);

  if (!data) return null;

  return (
    <div
      ref={ref}
      className="viz-tooltip"
      role="tooltip"
      style={{ left: `${pos.left}px`, top: `${pos.top}px` }}
    >
      <div className="tt-title">{data.title}</div>
      {data.rows.map(([label, value]) => (
        <div className="tt-row" key={label}>
          <span>{label}</span>
          <b className="tabular">{value}</b>
        </div>
      ))}
    </div>
  );
}
