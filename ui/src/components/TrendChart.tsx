import type { Overview } from "../api";
import { fmtDate, fmtInt, fmtPct, fmtTok } from "../format";
import { COPY, DASHBOARD, type Lang } from "../i18n";

export function TrendChart({ series, hourly, lang }: {
  series: Overview["timeseries"]; hourly: boolean; lang: Lang;
}) {
  const t = DASHBOARD[lang];
  const max = Math.max(1, ...series.map((point) => point.total_tokens));
  const first = Date.parse(series[0]?.timestamp ?? "");
  const interval = hourly ? 3600000 : 86400000;
  const range = (Date.parse(series.at(-1)?.timestamp ?? "") - first || 0) + interval;
  const left = 44, right = 594, top = 14, bottom = 159;
  const x = (date: string) => left + (right - left) * ((Date.parse(date) - first + interval / 2) / range);
  const y = (ratio: number) => bottom - (bottom - top) * ratio;
  const width = Math.min(42, (right - left) * interval / range * 0.72);
  const markers = [...new Set([0, Math.floor((series.length - 1) / 2), series.length - 1])];
  return (
    <section className="panel trend-panel">
      <div className="panel-title">
        <h2>{t.trend}</h2>
        <div className="legend-inline" aria-hidden="true">
          <span><i className="blue-dot" />{t.tokens}</span>
          <span><i className="green-dot" />{t.cacheHit}</span>
        </div>
      </div>
      {series.length === 0 ? <p className="empty-note">{t.emptySeries}</p> : (
        <>
          <svg className="trend-chart" viewBox="0 0 640 194" role="img" aria-label={`${t.trend}. ${t.tokens}, ${t.cacheHit}`}>
            {[0, 0.25, 0.5, 0.75, 1].map((fraction) => (
              <g key={fraction}>
                <line x1={left} x2={right} y1={y(fraction)} y2={y(fraction)} className="chart-grid" />
                <text x={left - 7} y={y(fraction) + 4} textAnchor="end">{fmtTok(max * fraction)}</text>
                <text x={right + 7} y={y(fraction) + 4}>{fmtPct(fraction * 100, 0)}</text>
              </g>
            ))}
            {series.map((point) => (
              <rect key={point.timestamp} x={x(point.timestamp) - width / 2} width={width}
                y={y(point.total_tokens / max)} height={bottom - y(point.total_tokens / max)}
                rx={2} className="chart-bars">
                <title>{fmtDate(point.timestamp, lang, hourly)} · {fmtInt(point.total_tokens, lang)} · {fmtPct(point.cache_hit_percent)}</title>
              </rect>
            ))}
            <polyline points={series.map((point) => `${x(point.timestamp)},${y(point.cache_hit_percent / 100)}`).join(" ")} className="chart-line" />
            {series.length <= 31 && series.map((point) => (
              <circle key={point.timestamp} cx={x(point.timestamp)} cy={y(point.cache_hit_percent / 100)} r={2.5} className="chart-point" />
            ))}
            {markers.map((index) => <text key={index} x={x(series[index].timestamp)}
              y={bottom + 24} textAnchor={index === 0 ? "start" : index === series.length - 1 ? "end" : "middle"}>
              {fmtDate(series[index].timestamp, lang, hourly)}
            </text>)}
          </svg>
          <details className="chart-data">
            <summary>{COPY[lang].showAsTable}</summary>
            <table className="data-table">
              <thead><tr><th scope="col">{t.date}</th><th scope="col">{t.tokens}</th><th scope="col">{t.cacheHit}</th></tr></thead>
              <tbody>{series.map((point) => (
                <tr key={point.timestamp}><td>{fmtDate(point.timestamp, lang, hourly)}</td>
                  <td>{fmtInt(point.total_tokens, lang)}</td><td>{fmtPct(point.cache_hit_percent)}</td></tr>
              ))}</tbody>
            </table>
          </details>
        </>
      )}
    </section>
  );
}
