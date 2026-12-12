import type { ConfigSnapshot } from "../api";
import type { Lang } from "../i18n";

export function Snapshot({ facts, lang, configOnly = false }: { facts: ConfigSnapshot; lang: Lang; configOnly?: boolean }) {
  const ru = lang === "ru";
  const labels = {
    project: facts.project?.startsWith("cwd-") ? (ru ? "Рабочий каталог" : "Working directory") : (ru ? "Проект" : "Project"),
    config: ru ? "Конфигурация" : "Configuration", client: ru ? "Версия клиента" : "Client version",
    revision: ru ? "Ревизия Git" : "Git revision", model: ru ? "Модель" : "Model", effort: ru ? "Усилие" : "Effort",
    instructions: ru ? "Инструкции" : "Instructions", skills: ru ? "Навыки" : "Skills", schemas: ru ? "Схемы" : "Schemas",
  };
  const identifier = configOnly ? [facts.client, facts.model, facts.effort].filter(Boolean).join(" · ") : facts.config?.slice(0, 10);
  return <details className="config-snapshot" onKeyDown={event => {
    if (event.key === "Escape" && event.currentTarget.open) {
      event.stopPropagation();
      event.currentTarget.open = false;
      event.currentTarget.querySelector("summary")?.focus();
    }
  }}>
    <summary>{ru ? "Снимок конфигурации" : "Configuration snapshot"} · {identifier || facts.config?.slice(0, 10) || (ru ? "Нет данных" : "Not recorded")}</summary>
    <dl>{(Object.keys(labels) as (keyof ConfigSnapshot)[]).map(key => configOnly && key === "project" ? null : <div key={key}>
      <dt>{labels[key]}</dt><dd>{facts[key] ?? "—"}</dd>
    </div>)}</dl>
    <p>{ru ? "Отпечатки отражают только записанные данные. Прочерк — нет сведений." : "Fingerprints reflect recorded fields only. A dash means not recorded."}</p>
  </details>;
}
