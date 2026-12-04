import { useEffect, useState } from "react";
import { type Run, useResource } from "./api";
import { runOptionLabel } from "./format";
import {
  COPY,
  type Lang,
  type Theme,
  readInitialLang,
  readInitialTheme,
  safeStorageSet,
} from "./i18n";
import { ComparePage } from "./pages/ComparePage";
import { ProfilerPage } from "./pages/ProfilerPage";

type Screen = "profiler" | "compare";

const readScreen = (): Screen =>
  window.location.hash === "#compare" ? "compare" : "profiler";

function applyThemeToDom(theme: Theme) {
  document.documentElement.setAttribute("data-theme", theme);
  const meta = document.querySelector('meta[name="color-scheme"]');
  if (meta) meta.setAttribute("content", theme);
}

export function App() {
  const [screen, setScreen] = useState<Screen>(readScreen);
  const [lang, setLang] = useState<Lang>(readInitialLang);
  const [theme, setTheme] = useState<Theme>(readInitialTheme);
  const [selectedRunId, setSelectedRunId] = useState<number | null>(null);

  const runs = useResource<Run[]>("/api/runs");
  const t = COPY[lang];

  useEffect(() => {
    const onHash = () => {
      const h = window.location.hash;
      if (h === "#compare") setScreen("compare");
      else if (h === "#profiler" || h === "") setScreen("profiler");
    };
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  useEffect(() => {
    applyThemeToDom(theme);
    safeStorageSet("burndiff-theme", theme);
  }, [theme]);

  useEffect(() => {
    document.documentElement.setAttribute("lang", lang);
    safeStorageSet("burndiff-lang", lang);
  }, [lang]);

  useEffect(() => {
    const screenName = screen === "compare" ? t.tabCompare : t.tabProfiler;
    document.title = `${screenName} · burndiff`;
  }, [screen, t.tabCompare, t.tabProfiler]);

  useEffect(() => {
    const onStorage = (event: StorageEvent) => {
      if (event.key === "burndiff-theme") {
        if (event.newValue === "light" || event.newValue === "dark") {
          setTheme(event.newValue);
        }
      } else if (event.key === "burndiff-lang") {
        if (event.newValue === "en" || event.newValue === "ru") {
          setLang(event.newValue);
        }
      }
    };
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, []);

  const readyRuns = runs.status === "ready" ? runs.data : [];
  const activeRunId =
    selectedRunId !== null && readyRuns.some((r) => r.id === selectedRunId)
      ? selectedRunId
      : (readyRuns[0]?.id ?? null);

  const navigate = (next: Screen) => {
    const targetHash = next === "compare" ? "#compare" : "#profiler";
    if (window.location.hash !== targetHash) {
      window.location.hash = targetHash;
    }
    setScreen(next);
  };

  return (
    <div id="app-shell" className="app viz-root">
      <a
        className="skip-link visually-hidden"
        href="#main-content"
        onClick={(e) => {
          e.preventDefault();
          const main = document.getElementById("main-content");
          main?.focus();
        }}
      >
        {t.skipToContent}
      </a>

      <header className="topbar">
        <div className="topbar-left">
          <a
            className="logo"
            href="#profiler"
            onClick={(e) => {
              e.preventDefault();
              navigate("profiler");
            }}
          >
            <span className="dot" aria-hidden="true" />
            burndiff
          </a>

          <nav className="tabs" aria-label={t.mainNav}>
            <button
              type="button"
              className={`tab-btn${screen === "profiler" ? " active" : ""}`}
              aria-current={screen === "profiler" ? "page" : undefined}
              onClick={() => navigate("profiler")}
            >
              {t.tabProfiler}
            </button>
            <button
              type="button"
              className={`tab-btn${screen === "compare" ? " active" : ""}`}
              aria-current={screen === "compare" ? "page" : undefined}
              onClick={() => navigate("compare")}
            >
              {t.tabCompare}
            </button>
          </nav>
        </div>

        <div className="topbar-right">
          {screen === "profiler" && readyRuns.length > 0 && activeRunId !== null ? (
            <select
              className="run-select"
              aria-label={t.runSelectLabel}
              value={activeRunId}
              onChange={(e) => setSelectedRunId(Number(e.target.value))}
            >
              {readyRuns.map((run) => (
                <option key={run.id} value={run.id}>
                  {runOptionLabel(run)}
                </option>
              ))}
            </select>
          ) : null}

          <button
            type="button"
            className="lang-toggle"
            aria-label={t.langToggleLabel}
            onClick={() => setLang((prev) => (prev === "en" ? "ru" : "en"))}
          >
            {lang.toUpperCase()}
          </button>

          <button
            type="button"
            className="theme-toggle"
            aria-label={theme === "dark" ? t.themeToLight : t.themeToDark}
            title={theme === "dark" ? t.themeToLight : t.themeToDark}
            onClick={() => setTheme((prev) => (prev === "dark" ? "light" : "dark"))}
          >
            <span aria-hidden="true">{theme === "dark" ? "🌙" : "☀️"}</span>
          </button>
        </div>
      </header>

      <main id="main-content" tabIndex={-1}>
        {runs.status === "loading" ? (
          <progress className="loading-bar" aria-label={t.loadingRuns} />
        ) : null}

        {runs.status === "error" ? (
          <p className="alert-banner" role="alert">
            {t.errorRuns} {runs.message}
          </p>
        ) : null}

        {runs.status === "ready" && readyRuns.length === 0 ? (
          <section className="card empty-card">
            <h1>{t.emptyTitle}</h1>
            <p>
              {t.emptyBodyPrefix} <code>burndiff demo</code>
              {t.emptyBodyMid1} <code>burndiff import</code>
              {t.emptyBodyMid2} <code>burndiff proxy</code>.
            </p>
          </section>
        ) : null}

        {runs.status === "ready" && readyRuns.length > 0 && activeRunId !== null ? (
          screen === "compare" ? (
            <ComparePage runs={readyRuns} lang={lang} />
          ) : (
            <ProfilerPage runId={activeRunId} lang={lang} />
          )
        ) : null}
      </main>
    </div>
  );
}
