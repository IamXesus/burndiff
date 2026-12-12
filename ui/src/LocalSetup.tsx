import { useEffect, useState, type FormEvent } from "react";
import { readInitialLang, safeStorageSet } from "./i18n";
import "./local.css";
import { Modes, type Policy } from "./Storage";

const agents = { codex: "Codex", claude: "Claude Code", antigravity: "Antigravity" };

export function LocalSetup() {
  const [lang, setLang] = useState(readInitialLang);
  const [counts, setCounts] = useState<Record<string, number | null>>();
  const [selected, setSelected] = useState<string[]>([]);
  const [phase, setPhase] = useState("setup");
  const [policy, setPolicy] = useState<Policy>();
  const ru = lang === "ru";
  const title = ru ? "Какие журналы анализировать?" : "Which logs should burndiff analyze?";

  useEffect(() => {
    document.documentElement.lang = lang;
    document.title = `${title} · burndiff`;
    safeStorageSet("burndiff-lang", lang);
  }, [lang, title]);

  useEffect(() => {
    const controller = new AbortController();
    Promise.all(["/local/sources", "/local/status"].map(async path => {
      const response = await fetch(path, { signal: controller.signal });
      if (!response.ok) throw new Error();
      return response.json();
    })).then(([data, status]) => {
        setPolicy(status.policy);
        setCounts(data);
        setSelected(Object.keys(agents).filter(key => data[key] > 0));
      })
      .catch(() => { if (!controller.signal.aborted) setPhase("error"); });
    return () => controller.abort();
  }, []);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const days = Number(new FormData(event.currentTarget).get("days"));
    setPhase("scanning");
    try {
      const response = await fetch("/local/consent", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ sources: selected, days, policy, kandev: new FormData(event.currentTarget).has("kandev") }),
      });
      if (!response.ok) throw new Error();
      while (true) {
        const status = await (await fetch("/local/status")).json();
        if (status.phase === "ready") {
          if (status.incomplete) setPhase("partial");
          else if (status.empty) setPhase("empty");
          else location.replace("/");
          return;
        }
        if (status.phase !== "scanning") throw new Error();
        await new Promise(resolve => setTimeout(resolve, 400));
      }
    } catch { setPhase("error"); }
  }

  return <main className="local-setup">
    <header><strong>burndiff</strong>
      <button onClick={() => setLang(ru ? "en" : "ru")} lang={ru ? "en" : "ru"}>{ru ? "English" : "Русский"}</button>
    </header>
    <h1>{title}</h1>
    {phase === "setup" && <p>{ru ? "До вашего согласия burndiff только считает файлы и не читает их содержимое." : "Until you allow access, burndiff only counts files. It does not read their contents."}</p>}
    <form onSubmit={submit} hidden={phase !== "setup"}>
      <fieldset disabled={!counts}>
        <legend>{ru ? "Источники" : "Sources"}</legend>
        {Object.entries(agents).map(([key, name]) => <label key={key}>
          <input type="checkbox" checked={selected.includes(key)} onChange={event =>
            setSelected(event.target.checked ? [...selected, key] : selected.filter(item => item !== key))} />
          {name}<span>{!counts ? "…" : counts[key] == null ? (ru ? "Нет доступа" : "Unknown") : `${ru ? "Файлов" : "Files"}: ${counts[key]}`}</span>
        </label>)}
        <label><input type="checkbox" name="kandev" />
          {ru ? "Читать локальную выгрузку Kandev" : "Read local Kandev export"}</label>
        <p><code>~/.burndiff/local/kandev.json</code> · {ru ? "Сопоставление по задаче и сеансу. Нужен внешний экспортёр. Прямого подключения нет." : "Match task and session IDs. Requires an external exporter. No direct connection."}</p>
      </fieldset>
      <p>{ru ? "Если файлов нет, проверьте доступ или выберите источник для будущих сеансов." : "No files? Check permissions or select a source to watch future sessions."}</p>
      <label>{ru ? "Глубина истории в днях" : "Days of history"}
        <input name="days" type="number" min="1" max="3650" defaultValue="7" required />
      </label>
      <p>{ru ? "После согласия burndiff прочитает выбранные журналы и сохранит ходы с датой за этот период и новые ходы в " : "With your permission, burndiff will read the selected logs and store dated turns from this period and new turns in "}
        <code>~/.burndiff/local/</code>. {ru ? "Без телеметрии и пересылки. При перезапуске наблюдение продолжится. Остановка — Ctrl+C." : "No telemetry or forwarding. Watching resumes on restart. Stop with Ctrl+C."}</p>
      {policy && <Modes ru={ru} policy={policy} change={setPolicy} />}
      <footer>
        <button type="submit" disabled={!selected.length}>{ru ? "Разрешить и начать" : "Allow and start watching"}</button>
        <button type="button" onClick={() => setPhase("cancelled")}>{ru ? "Отмена" : "Cancel"}</button>
      </footer>
    </form>
    <div role="status">
      {phase === "scanning" && (ru ? "Анализируем журналы…" : "Analyzing logs…")}
      {phase === "empty" && <>{ru ? "За этот период ходов нет. Наблюдение запущено. Завершите сеанс агента и " : "No turns in this period. Watching is active. Finish an agent session and "}<a href="/">{ru ? "откройте обзор" : "open the overview"}</a>.</>}
      {phase === "cancelled" && <>{ru ? "Наблюдение не запущено. Остановите сервер сочетанием Ctrl+C или " : "Watching has not started. Stop the server with Ctrl+C or "}<a href="/">{ru ? "вернитесь к настройке" : "return to setup"}</a>.</>}
      {phase === "partial" && <>{ru ? "Некоторые записи недоступны или без даты. Проверьте права доступа. " : "Some entries are unreadable or undated. Check permissions. "}<a href="/">{ru ? "Открыть обзор" : "Open overview"}</a></>}
      {phase === "error" && <>{ru ? "Проверьте сервер и доступ к хранилищу. " : "Check the server and storage permissions. "}<a href="/">{ru ? "Повторить" : "Retry"}</a></>}
    </div>
  </main>;
}
