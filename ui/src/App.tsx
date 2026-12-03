import { useEffect, useState } from "react";
import { type Run, useResource } from "./api";
import { ComparePage } from "./pages/ComparePage";
import { ProfilerPage } from "./pages/ProfilerPage";

const currentPage = () => window.location.hash === "#compare" ? "Compare" : "Profiler";

export function App() {
  const [page, setPage] = useState(currentPage);
  const runs = useResource<Run[]>("/api/runs");

  useEffect(() => {
    const navigate = () => setPage(currentPage());
    window.addEventListener("hashchange", navigate);
    return () => window.removeEventListener("hashchange", navigate);
  }, []);

  useEffect(() => {
    document.title = `${page} · burndiff`;
  }, [page]);

  return (
    <>
      <header className="topbar">
        <div className="shell topbar-inner">
          <a className="brand" href="#profiler">
            <span className="brand-mark" aria-hidden="true"><i /><i /><i /></span>
            burndiff
          </a>
          <nav aria-label="Main navigation">
            <a href="#profiler" aria-current={page === "Profiler" ? "page" : undefined}>Profiler</a>
            <a href="#compare" aria-current={page === "Compare" ? "page" : undefined}>Compare</a>
          </nav>
        </div>
      </header>
      <main className="shell workspace">
        {runs.status === "loading" ? <progress aria-label="Loading runs" /> : null}
        {runs.status === "error" ? <p role="alert">Could not load runs. {runs.message}</p> : null}
        {runs.status === "ready" && runs.data.length === 0 ? (
          <section className="empty panel">
            <h1>No runs yet</h1>
            <p>Start with <code>burndiff demo</code>, load a transcript with <code>burndiff import</code>,
              or capture requests with <code>burndiff proxy</code>.</p>
          </section>
        ) : null}
        {runs.status === "ready" && runs.data.length > 0 && (
          page === "Compare" ? <ComparePage runs={runs.data} /> : <ProfilerPage runs={runs.data} />
        )}
      </main>
    </>
  );
}
