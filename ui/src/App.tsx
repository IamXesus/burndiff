import { ReadError } from "./components/ReadError";
import { useEffect, useState } from "react";
import { type DashboardMeta, type Filters, type RunSummary, useResource } from "./api";
import { Sidebar } from "./components/Sidebar";
import { COPY, DASHBOARD, readInitialLang, readInitialTheme, safeStorageSet } from "./i18n";
import { ComparePage } from "./pages/ComparePage";
import { OverviewPage } from "./pages/OverviewPage";
import { RunDetailPage } from "./pages/RunDetailPage";
import { RunsPage } from "./pages/RunsPage";
import { OutcomesPage } from "./pages/OutcomesPage";

type Route = { page: "overview" | "runs" | "compare" | "legacy" } | { page: "detail"; id: number; target?: string } | { page: "outcomes"; task?: string };

function readRoute(): Route {
  const hash = window.location.hash;
  if (hash === "#outcomes" || hash.startsWith("#outcomes?")) {
    return { page: "outcomes", task: new URLSearchParams(hash.split("?")[1]).get("task") ?? undefined };
  }
  const run = /^#runs\/(\d+)(?:\/(turn:\d+|op:\d+:\d+))?$/.exec(hash);
  if (run) return { page: "detail", id: Number(run[1]), target: run[2] };
  if (hash === "#runs") return { page: "runs" };
  if (hash === "#compare") return { page: "compare" };
  if (hash === "#profiler") return { page: "legacy" };
  return { page: "overview" };
}

const DEFAULT_FILTERS: Filters = { source: "", model: "", period: "all", hideNoise: true };
const EMPTY_RUNS: RunSummary[] = [];
const EMPTY_FACETS: string[] = [];

function isNoise(run: RunSummary) {
  return run.is_single_turn || run.run_kind === "background";
}

export function App() {
  const [route, setRoute] = useState(readRoute);
  const [lang, setLang] = useState(readInitialLang);
  const [theme, setTheme] = useState(readInitialTheme);
  const [filters, setFilters] = useState(DEFAULT_FILTERS);
  const [lastRun, setLastRun] = useState<number | null>(null);
  const meta = useResource<DashboardMeta>("/api/meta");
  const needsRuns = route.page === "compare" || route.page === "legacy";
  const runs = useResource<RunSummary[]>(needsRuns ? "/api/runs" : null);
  const readyRuns = runs.status === "ready" ? runs.data : EMPTY_RUNS;
  const facets = meta.status === "ready" ? meta.data : null;
  const t = DASHBOARD[lang];

  useEffect(() => {
    const onHash = () => setRoute(readRoute());
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    document.querySelector('meta[name="color-scheme"]')?.setAttribute("content", theme);
    safeStorageSet("burndiff-theme", theme);
  }, [theme]);

  useEffect(() => {
    document.documentElement.lang = lang;
    safeStorageSet("burndiff-lang", lang);
  }, [lang]);

  useEffect(() => {
    const page = route.page === "detail" || route.page === "legacy" ? t.run : t[route.page];
    document.title = `${page} · burndiff`;
    if (route.page === "detail") setLastRun(route.id);
  }, [route, t]);

  useEffect(() => {
    if (document.scrollingElement) document.scrollingElement.scrollTop = 0;
  }, [route]);

  useEffect(() => {
    const onStorage = ({ key, newValue }: StorageEvent) => {
      if (key === "burndiff-theme" && (newValue === "light" || newValue === "dark")) setTheme(newValue);
      if (key === "burndiff-lang" && (newValue === "en" || newValue === "ru")) setLang(newValue);
    };
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, []);

  const visibleRuns = filters.hideNoise ? readyRuns.filter((run) => !isNoise(run)) : readyRuns;
  const legacyRun = visibleRuns.find((run) => run.id === lastRun)?.id ??
    visibleRuns.find((run) => !isNoise(run))?.id ?? visibleRuns[0]?.id;
  const id = route.page === "detail" ? route.id : route.page === "legacy" ? legacyRun : undefined;
  const compareRuns = visibleRuns.filter((run) =>
    (!filters.source || (run.sources ?? [run.source]).includes(filters.source)) &&
    (!filters.model || run.models?.includes(filters.model)) &&
    (filters.period === "all" || (run.last_turn_at != null &&
      Date.parse(run.last_turn_at) >= Date.now() - { "24h": 1, "7d": 7, "30d": 30 }[filters.period] * 86400000)),
  );

  return (
    <div id="app-shell" className="dashboard viz-root">
      <a className="skip-link visually-hidden" href="#main-content" onClick={(event) => {
        event.preventDefault();
        document.getElementById("main-content")?.focus();
      }}>{COPY[lang].skipToContent}</a>
      <Sidebar page={route.page} filters={filters} onFilters={setFilters}
        local={facets?.local}
        sources={facets?.sources ?? EMPTY_FACETS} models={facets?.models ?? EMPTY_FACETS} lang={lang} theme={theme}
        onLang={() => setLang((value) => value === "en" ? "ru" : "en")}
        onTheme={() => setTheme((value) => value === "dark" ? "light" : "dark")} />
      <main id="main-content" className={id !== undefined ? "main-shell trace-shell" : "main-shell"} tabIndex={-1}>
        {meta.status === "error" && <ReadError error={meta} lang={lang} area={lang === "ru" ? "Фильтры" : "Filters"} />}
        {needsRuns && runs.status === "error" && <ReadError error={runs} lang={lang} area={t.runs} />}
        {route.page === "overview" && <OverviewPage filters={filters} lang={lang}
          emptyDatabase={facets?.has_runs === false}
          onClear={() => setFilters(DEFAULT_FILTERS)} />}
        {route.page === "runs" && <RunsPage filters={filters} lang={lang} onClear={() => setFilters(DEFAULT_FILTERS)} />}
        {route.page === "outcomes" && <OutcomesPage key={route.task} task={route.task} lang={lang} />}
        {route.page === "compare" && (runs.status === "ready" ? (
          <div className="screen"><ComparePage runs={compareRuns} lang={lang} /></div>
        ) : runs.status === "loading" && <p className="screen" role="status">{t.loading}</p>)}
        {id !== undefined && <RunDetailPage key={id} runId={id} local={facets?.local} lang={lang} target={route.page === "detail" ? route.target : undefined} />}
        {route.page === "legacy" && id === undefined && runs.status !== "error" &&
          <p className="screen" role="status">
            {runs.status === "ready" ? t.empty : t.loading}
          </p>}
      </main>
    </div>
  );
}
