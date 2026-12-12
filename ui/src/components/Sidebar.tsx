import type { Filters } from "../api";
import { COPY, DASHBOARD, type Lang, type Theme } from "../i18n";

interface Props {
  local?: boolean;
  hasOutcomes: boolean;
  page: "overview" | "runs" | "tools" | "contextView" | "compare" | "cohorts" | "detail" | "legacy" | "outcomes";
  filters: Filters;
  onFilters: (next: Filters) => void;
  sources: string[];
  models: string[];
  lang: Lang;
  theme: Theme;
  onLang: () => void;
  onTheme: () => void;
}

export function Sidebar({ local, hasOutcomes, page, filters, onFilters, sources, models, lang, theme, onLang, onTheme }: Props) {
  const t = DASHBOARD[lang];
  const active = page === "detail" || page === "legacy" ? "runs" : page === "cohorts" ? "compare" : page;
  const nav = [["overview", "▦"], ["runs", "≡"], ["tools", "⌘"], ["contextView", "▤"], ["compare", "⇄"], ["outcomes", "↳"]] as const;
  const periods = [
    ["all", t.allTime], ["24h", t.hour24], ["7d", t.day7], ["30d", t.day30],
  ] as const;
  return (
    <aside className="sidebar">
      <a className="brand" href="#overview">
        <span className="brand-mark" aria-hidden="true"><i /><i /><i /></span>
        burndiff
      </a>
      <nav className="side-nav" aria-label={COPY[lang].mainNav}>
        {nav.map(([key, icon]) => (key !== "outcomes" || hasOutcomes) && (
          <a key={key} href={key === "contextView" ? "#context" : `#${key}`} aria-current={active === key ? "page" : undefined}>
            <span aria-hidden="true">{icon}</span>{t[key]}
          </a>
        ))}
        {local && <a href="/?local=storage"><span aria-hidden="true">▤</span>{lang === "ru" ? "Хранилище" : "Storage"}</a>}
      </nav>
      {["overview", "runs", "tools", "compare"].includes(page) && <section className="side-filters" aria-label={t.filters}>
        <h2>{t.filters}</h2>
        <div className="side-field">
          <label htmlFor="filter-source">{t.source}</label>
          <select id="filter-source" value={filters.source} onChange={(e) => onFilters({ ...filters, source: e.target.value })}>
            <option value="">{t.all}</option>
            {sources.map((source) => <option key={source}>{source}</option>)}
          </select>
        </div>
        <div className="side-field">
          <label htmlFor="filter-model">{t.model}</label>
          <select id="filter-model" value={filters.model} onChange={(e) => onFilters({ ...filters, model: e.target.value })}>
            <option value="">{t.all}</option>
            {models.map((model) => <option key={model}>{model}</option>)}
          </select>
        </div>
        <div className="side-field">
          <label htmlFor="filter-period">{t.period}</label>
          <select id="filter-period" value={filters.period} onChange={(e) => onFilters({ ...filters, period: e.target.value as Filters["period"] })}>
            {periods.map(([value, name]) => <option key={value} value={value}>{name}</option>)}
          </select>
        </div>
        <label className="noise-toggle">
          <input type="checkbox" checked={filters.hideNoise} onChange={(e) => onFilters({ ...filters, hideNoise: e.target.checked })} />
          <span>{t.hideNoise}</span>
        </label>
      </section>}
      <div className="side-settings">
        <button type="button" onClick={onLang} aria-label={COPY[lang].langToggleLabel}>
          {lang.toUpperCase()}
        </button>
        <button type="button" onClick={onTheme} aria-label={theme === "dark" ? COPY[lang].themeToLight : COPY[lang].themeToDark}>
          <span aria-hidden="true">{theme === "dark" ? "◐" : "☼"}</span> {t[theme]}
        </button>
      </div>
    </aside>
  );
}
