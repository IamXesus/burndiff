import { useEffect, useRef, useState } from "react";
import type { Lang } from "../i18n";
import { fmtInt } from "../format";

type Snapshot = {
  scope: string; cursor: string; partial: boolean;
  burn: { turns: number; provider_turns: number };
  warnings: {
    read?: { turn: number; count: number };
    retry?: { turn: number; count: number };
    cache?: { turn: number; lost: number };
  };
};

export function LiveDiagnostics({ runId, lang }: { runId: number; lang: Lang }) {
  const [enabled, setEnabled] = useState(false);
  const [report, setReport] = useState<Snapshot>();
  const [status, setStatus] = useState<"waiting" | "ready" | "retry" | "gone">("waiting");
  const toggle = useRef<HTMLButtonElement>(null);
  const ru = lang === "ru";

  useEffect(() => {
    if (!enabled) return;
    const controller = new AbortController();
    let timer: number;
    let query = "";
    async function poll() {
      try {
        const response = await fetch(`/local/live/${runId}${query}`, { signal: controller.signal, cache: "no-store" });
        if (controller.signal.aborted) return;
        if (response.status === 404) {
          setStatus("gone");
          return;
        }
        if (!response.ok) throw new Error();
        const next: Snapshot = await response.json();
        if (controller.signal.aborted) return;
        if (next.cursor) {
          query = `?scope=${next.scope}&cursor=${next.cursor}`;
          setReport(next);
        }
        setStatus("ready");
      } catch {
        if (controller.signal.aborted) return;
        setStatus("retry");
      }
      timer = window.setTimeout(poll, 5000);
    }
    void poll();
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [enabled, runId]);

  useEffect(() => {
    if (!enabled) return;
    function close(event: KeyboardEvent) {
      if (event.key !== "Escape" || event.defaultPrevented) return;
      setEnabled(false);
      toggle.current?.focus();
    }
    document.addEventListener("keydown", close);
    return () => document.removeEventListener("keydown", close);
  }, [enabled]);

  const { read, retry, cache } = report?.warnings ?? {};
  const step = ru ? "Ход" : "Turn";
  return <div className="live-diagnostics">
    <button type="button" ref={toggle} aria-expanded={enabled} onClick={() => {
      setReport(undefined); setStatus("waiting"); setEnabled(!enabled);
    }}>{enabled ? (ru ? "Остановить диагностику" : "Stop diagnostics") : (ru ? "Включить диагностику" : "Start live diagnostics")}</button>
    {enabled && <div role="status">
      {status === "waiting" && (ru ? "Проверяем…" : "Checking…")}
      {status === "retry" && (ru ? "Связь потеряна. Повтор через 5 с." : "Disconnected. Retrying in 5 s.")}
      {status === "gone" && (ru ? "Прогон больше недоступен." : "Run no longer available.")}
      {status === "ready" && report && <>
        <div>{ru ? `Последняя сессия · проверено ходов: ${report.burn.turns}` : `Latest session · turns checked: ${report.burn.turns}`}
          {report.partial && (ru ? " · часть операций пропущена" : " · some operations omitted")}
          {report.burn.provider_turns < report.burn.turns && (ru ? " · неполные данные кеша" : " · incomplete cache data")}</div>
        {read && <p><strong>{step} {read.turn + 1}</strong> · {ru ? `Чтений одного файла: ${read.count}. Используйте уже полученный фрагмент.` : `Same file read ${read.count} times. Reuse the earlier excerpt.`}</p>}
        {retry && <p><strong>{step} {retry.turn + 1}</strong> · {ru ? `Вызовов подряд с теми же параметрами или ошибкой: ${retry.count}. Проверьте результат и измените запрос.` : `${retry.count} consecutive matching calls or failures. Check the result and change the request.`}</p>}
        {cache && <p><strong>{step} {cache.turn + 1}</strong> · {ru ? `Повторное использование кеша снизилось на ${fmtInt(cache.lost, lang)} токенов. Проверьте начало промпта.` : `Cache reuse fell by ${fmtInt(cache.lost, lang)} tokens. Check for prompt prefix changes.`}</p>}
        {!read && !retry && !cache && (ru ? "Нет предупреждений." : "No warnings.")}
      </>}
    </div>}
  </div>;
}
