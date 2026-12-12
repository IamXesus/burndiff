import { useResource } from "../api";
import { ReadError } from "../components/ReadError";
import { fmtUsd } from "../format";
import { DASHBOARD, type Lang } from "../i18n";
import { WorkflowLab } from "./WorkflowLab";

type Cost = { known_usd: number | null; calls: number; priced: number };
type Call = { run_id: number; turn_id: number; session_id: number; model?: string; effort?: string; usd: number | null };
type Attempt = Cost & {
  started_at?: string | null; ended_at?: string | null;
  workflow_version?: string; fingerprints?: Record<string, string | null>;
  id: string | null; kind: string; visit?: number; workflow_id?: string; workflow_step_id?: string;
  config_revision?: string; backend_build?: string; configured_model?: string; configured_effort?: string;
  return_reason?: string; finding_ids?: string[]; session_id?: string; invocations: Call[];
};
type Task = { task_id: string; parent_id?: string; package?: number; attempts: Attempt[];
  gitlab: { project_id: number; iid: number; state: string }[] };
export type Tree = Cost & { root_id: string; release?: string; release_seconds?: number | null; state: string; issues: string[]; tasks: Task[];
  returns: Cost; elapsed_seconds: number | null };
type Report = { trees: Tree[]; connection: { sidecar: string; producer: string; direct: boolean }; closed: Cost; delivered: number; failed: number;
  per_delivery_usd: number | null; unknown: Cost & { roots: number }; pending: Cost & { roots: number };
  unlinked: Cost; unlinked_mrs: number };

export function OutcomesPage({ lang, task }: { lang: Lang; task?: string }) {
  const result = useResource<Report>("/api/outcomes");
  const copy = DASHBOARD[lang];
  const ru = lang === "ru";
  if (result.status === "error") return <ReadError error={result} area={copy.outcomes} lang={lang} />;
  if (result.status !== "ready") return <p role="status">{copy.loading}</p>;
  const data = result.data;
  const labels: Record<string, string> = ru ? {
    missing_children: "нет части дочерних задач",
    readable: "прочитан", unmatched: "прочитан, совпадений нет", disconnected: "недоступен, показан последний снимок", off: "чтение отключено", not_monitored: "не отслеживается сервером", paused: "лимит хранилища",
    delivered: "выпущено", failed: "неудача", pending: "в работе", unknown: "неизвестно", plan: "План", work: "Работа", review: "Ревью", return: "Доработка", retry: "Повтор", release: "Релиз",
    missing_parent: "нет родителя", cycle: "цикл", root_mismatch: "конфликт корня", missing_price: "нет тарифа", missing_calls: "нет части вызовов", partial_metadata: "неполные метаданные",
    finding: "замечание", manual: "вручную", other: "другое", merged: "влито", closed: "закрыто", opened: "открыто", locked: "заблокировано",
  } : { unmatched: "readable, no matches", disconnected: "unavailable, showing last snapshot", not_monitored: "not monitored by server", return: "Rework" };
  const label = (key: string) => key === "qa" ? "QA" : labels[key] ?? key.replaceAll("_", " ");
  const cost = (item: Cost) => `${fmtUsd(item.known_usd)} · ${item.priced}/${item.calls}`;
  const trees = task ? data.trees.filter(tree => tree.tasks.some(node => node.task_id === task)) : data.trees;
  return <div className="screen outcomes" onKeyDown={event => {
    if (event.key !== "Escape") return;
    const details = (event.target as HTMLElement).closest("details[open]");
    if (details) {
      details.removeAttribute("open");
      details.querySelector("summary")?.focus();
    }
  }}>
    <header className="screen-heading"><h1>{copy.outcomes}</h1>
      <p>{ru ? "Файл Kandev" : "Kandev sidecar"}: {label(data.connection.sidecar)} · {ru ? "Экспортёр" : "Producer"}: {label(data.connection.producer)} · {ru ? "Прямое подключение: нет" : "Direct connection: no"}</p>
      <p>{ru ? "Оценка по тарифам API, не фактические расходы. Покрытие: с ценой / все вызовы." : "API rate estimates, not actual spend. Coverage: priced / all calls."}</p>
    </header>
    {!task && !!trees.length && <WorkflowLab trees={trees} lang={lang} />}
    {task ? <p><a href="#outcomes">← {ru ? "Все поставки" : "All deliveries"}</a> · {task}</p> : <section className="panel">
      <h2>{ru ? "На подтверждённый релиз" : "Per verified release"} · {fmtUsd(data.per_delivery_usd)}</h2>
      <p>{ru ? "Расходы ÷ релизы" : "Spend ÷ releases"}: {fmtUsd(data.closed.known_usd)} ÷ {data.delivered} · {ru ? "Неудачи" : "Failures"}: {data.failed} · {data.closed.priced}/{data.closed.calls}</p>
      {data.per_delivery_usd == null && <p>{!data.delivered ? (ru ? "Нет подтверждённых релизов." : "No verified releases.") : (ru ? "Недостаточно данных о вызовах или ценах." : "Incomplete call or price coverage.")}</p>}
      <p>{ru ? "Вне расчёта" : "Excluded"}: {label("pending")} ({data.pending.roots}) {cost(data.pending)} · {label("unknown")} ({data.unknown.roots}) {cost(data.unknown)}</p>
      <p>{ru ? "Без связи с задачей" : "Unlinked"}: {cost(data.unlinked)} · GitLab: {data.unlinked_mrs}</p>
    </section>}
    {!trees.length && <p>{ru ? "Нет данных для дерева. Проверьте выгрузку Kandev или импортируйте снимок:" : "No matching tree. Check the Kandev export or import a snapshot:"} <code>burndiff import --metadata outcomes.json</code></p>}
    {trees.map(tree => <details className="panel" key={tree.root_id} open={!!task}>
      <summary>{tree.root_id} · {label(tree.state)} · {cost(tree)}</summary>
      <p>{ru ? "Релиз" : "Release"}: {tree.release ?? "—"} · {ru ? "Длительность" : "Elapsed"}: {tree.elapsed_seconds == null ? "—" : `${tree.elapsed_seconds} ${ru ? "с" : "s"}`} · {ru ? "В том числе доработки" : "Includes rework"}: {fmtUsd(tree.returns.known_usd)}</p>
      {!!tree.issues.length && <p>{tree.issues.map(label).join(" · ")}</p>}
      {tree.tasks.map(node => <section key={node.task_id} className={node.parent_id ? "child-task" : undefined}>
        <h3>{node.package && `${ru ? "Пакет" : "Package"} ${node.package} · `}
          <a href={`#outcomes?task=${encodeURIComponent(node.task_id)}`}>{node.task_id}</a>{node.parent_id && ` ← ${node.parent_id}`}</h3>
        {node.gitlab.map(mr => <p key={`${mr.project_id}:${mr.iid}`}>GitLab {mr.project_id}!{mr.iid} · {label(mr.state)}</p>)}
        {node.attempts.map(visit => <details key={visit.id ?? ""}>
          <summary>{label(visit.kind)} {visit.visit && `#${visit.visit}`} · {visit.id ?? "—"} · {cost(visit)}</summary>
          <p>{ru ? "Процесс / шаг / ревизия / сборка" : "Workflow / step / revision / build"}: {[visit.workflow_id, visit.workflow_step_id, visit.config_revision, visit.backend_build].map(value => value ?? "—").join(" / ")}</p>
          <p>{ru ? "Сеанс" : "Session"}: {visit.session_id ?? "—"} · {ru ? "Настройки" : "Configured"}: {visit.configured_model ?? "—"} / {visit.configured_effort ?? "—"}</p>
          <p>{ru ? "Версия процесса" : "Workflow version"}: {visit.workflow_version ?? "—"}</p>
          {visit.fingerprints && <dl>{Object.entries(ru ? { instructions: "Инструкции", skills: "Навыки", tools: "Инструменты", delegation: "Делегирование" } : { instructions: "Instructions", skills: "Skills", tools: "Tools", delegation: "Delegation" }).map(([key, name]) =>
            <div key={key}><dt>{name} · SHA-256</dt><dd><code>{visit.fingerprints?.[key] ?? "—"}</code></dd></div>)}</dl>}
          {visit.kind === "return" && <p>{label(visit.return_reason ?? "unknown")} · {visit.finding_ids?.join(", ") || "—"}</p>}
          {visit.invocations.map(call => <p key={call.turn_id}>
            <a href={`#runs/${call.run_id}/turn:${call.turn_id}`}>{ru ? "Прогон / сеанс / вызов" : "Run / session / call"} {call.run_id} / {call.session_id} / {call.turn_id}</a>
            {` · ${ru ? "Наблюдалось" : "Observed"}: ${call.model ?? "—"} / ${call.effort ?? "—"} · ${fmtUsd(call.usd)}`}</p>)}
        </details>)}
      </section>)}
    </details>)}
  </div>;
}
