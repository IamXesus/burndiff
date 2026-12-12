import { useMemo, useState } from "react";
import { fmtDuration, fmtUsd } from "../format";
import type { Lang } from "../i18n";
import { cohorts, describe, dimensions, missing, summarize, type Filters } from "../workflow";
import type { Tree } from "./OutcomesPage";

export function WorkflowLab({ trees, lang }: { trees: Tree[]; lang: Lang }) {
  const ru = lang === "ru";
  const [filters, setFilters] = useState<Filters>({});
  const [matched, setMatched] = useState(false);
  const items = useMemo(() => trees.map(describe), [trees]);
  const options = useMemo(() => dimensions.map(key =>
    [...new Set(items.flatMap(item => item.rows.map(row => row[key])))].sort()), [items]);
  const groups = cohorts(items, filters, matched);
  const shown = [...groups.values()].flat();
  const profiles = new Set(shown.map(item => item.profile));
  const labels = ru ? ["Процесс", "Сборка", "Шаг", "Посещение", "Пакет", "Модель вызова", "Усилие вызова"]
    : ["Workflow", "Build", "Step", "Visit", "Package", "Observed model", "Observed effort"];
  const duration = (seconds: number | null) => fmtDuration(seconds == null ? null : seconds * 1000, lang);
  const ratio = (count: number, total: number) => total ? `${Math.round(count / total * 100)}% (${count}/${total})` : `— (0/0)`;
  const unknown = ru ? "Неизвестно" : "Unknown";
  return <details className="panel workflow-lab">
    <summary>{ru ? "Лаборатория процессов · сравнить версии" : "Workflow Lab · compare versions"}</summary>
    <div className="lab-filters">
      {dimensions.map((key, index) => <label key={key}>{labels[index]}
        <select value={filters[key] ?? ""} onChange={event => setFilters({ ...filters, [key]: event.target.value })}>
          <option value="">{ru ? "Все" : "All"}</option>
          {options[index].map(value => <option key={value} value={value}>{value === missing ? unknown : value}</option>)}
        </select>
      </label>)}
    </div>
    <label className="lab-match"><input type="checkbox" checked={matched} onChange={event => setMatched(event.target.checked)} />
      {ru ? "Только общие для ревизий сочетания сборки, модели и усилия в одном процессе" : "Only build, model and effort combinations shared by revisions of the same workflow"}
    </label>
    <p role="status">{ru ? "Деревья" : "Trees"}: {shown.length}/{items.length} · {ru ? "Фильтры совпадают на одном вызове. Учитывается всё дерево. Различия не доказывают причинную связь." : "Filters match one call. Metrics cover the whole tree. Differences do not establish causation."}</p>
    {(profiles.size > 1 || profiles.has(null)) && <p className="lab-warning">{ru ? "Условия различаются или неизвестны. Сравнение может быть искажено." : "Different or unknown conditions may confound this comparison."}</p>}
    {!shown.length && <p>{ru ? "Нет сопоставимых деревьев. Измените фильтры." : "No matching trees. Adjust the filters."}</p>}
    <div className="lab-groups">
      {[...groups].map(([key, group]) => {
        const stats = summarize(group);
        const versions = [...new Set(group.flatMap(item => item.versions))];
        const name = key === "mixed" ? (ru ? "Смешанные версии" : "Mixed versions") : key === "unknown" ? unknown
          : `${group[0].workflow} / ${group[0].revision}`;
        const metrics = [
          [ru ? "Цена релиза" : "Release cost", stats.cost, fmtUsd],
          [ru ? "До релиза" : "To release", stats.time, duration],
          [ru ? "Длительность" : "Elapsed", stats.elapsed, duration],
          [ru ? "Повторы" : "Retries", stats.retries, (value: number | null) => value ?? missing],
          [ru ? "Доработки" : "Rework cost", stats.rework, fmtUsd],
        ] as const;
        return <section key={key}>
          <h3>{name}</h3>
          <p>{ru ? "Версия" : "Version"}: {versions.join(", ") || missing} · n={group.length} · {ru ? "Вне расчёта" : "Excluded"}: {group.length - stats.closed}</p>
          {stats.small && <p className="lab-warning">{ru ? "Малая выборка: менее 10 завершённых деревьев" : "Small sample: fewer than 10 closed trees"}</p>}
          <p>{ru ? "Принято (релизы)" : "Accepted (released)"}: {ratio(stats.released, stats.closed)}<br />
            {ru ? "С возвратом" : "With returns"}: {ratio(stats.returned, stats.classified)}<br />
            {ru ? "Расходы группы / релиз" : "Cohort spend / release"}: <strong>{fmtUsd(stats.perRelease)}</strong> · {ru ? "с ценой" : "priced"} {stats.priced}/{stats.closed}</p>
          <div className="lab-metrics">
            <span>{ru ? "Показатель" : "Metric"}</span><span>{ru ? "Медиана" : "Median"}</span><span>p90</span><span>n/N</span>
            {metrics.map(([title, metric, format]) => <div key={title}>
              <span>{title}</span><span>{format(metric.median)}</span><span>{format(metric.p90)}</span><span>{metric.count}/{metric.total}</span>
            </div>)}
          </div>
          {!stats.released && <p>{ru ? "Нет подтверждённых релизов" : "No verified releases"}</p>}
          {!!stats.outliers.length && <p>{ru ? "Выше p90" : "Above p90"}: {stats.outliers.map(({ tree }) =>
            <a key={tree.root_id} href={`#outcomes?task=${encodeURIComponent(tree.root_id)}`}>{tree.root_id} </a>)}</p>}
          <details><summary>{ru ? "Деревья по убыванию цены" : "Trees by highest cost"}</summary>
            {stats.ranked.map(({ tree, cost, rework }) =>
              <p key={tree.root_id}><a href={`#outcomes?task=${encodeURIComponent(tree.root_id)}`}>{tree.root_id}</a> · {fmtUsd(cost)} · {duration(tree.elapsed_seconds)} · {ru ? "доработки" : "rework"} {fmtUsd(rework)}</p>)}
          </details>
        </section>;
      })}
    </div>
    <p>{ru ? "n/N — известно из возможных. p90 — от 10 значений. Цена релиза и время до него — только для подтверждённых релизов. Остальные показатели включают неудачи." : "n/N = known / eligible. p90 needs 10 values. Release cost and time to release cover verified releases only. Other metrics include failures."}</p>
  </details>;
}
