import type { Resource } from "../api";
import { DASHBOARD, type Lang } from "../i18n";

export function ReadError({ error, lang, area }: {
  error: Extract<Resource<unknown>, { status: "error" }>; lang: Lang; area: string;
}) {
  const ru = lang === "ru";
  const reason = error.reason === "network" ? (ru ? "Нет ответа по сети. Проверьте подключение к API." : "No network response. Check the API connection.")
    : error.reason === "format" ? (ru ? "Неверный формат ответа. Проверьте совместимость версий UI и API." : "Unexpected response format. Check UI and API versions.")
    : `HTTP ${error.reason}. ${ru ? "Проверьте доступ к ресурсу на сервере." : "Check access to the server resource."}`;
  return <div className="read-error" role="alert"><strong>API · {area}</strong> {DASHBOARD[lang].failed} {reason}{" "}
    <button type="button" onClick={error.retry}>{ru ? "Повторить чтение" : "Retry read"}</button></div>;
}
