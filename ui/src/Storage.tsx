import { useEffect, useRef, useState } from "react";
import { readInitialLang } from "./i18n";

export type Policy = { mode: string; retention_days: number; limit_mib: number; warm_days?: number; cold_days?: number; zero_copy?: boolean; image_metadata?: boolean };
type Breakdown = Record<string, number>;
type Preview = { policy: Policy; disk: number; used: number; paused: boolean; token: string; runs: number; turns: number;
  reusable: number; reclaimable: number; daily: number; weekly: number; forecast: number[]; compression: number; dedup: number;
  categories: Breakdown; sources: Breakdown; projects: Breakdown; images: number[];
  sessions: { id: number; label: string; run: number; bytes: number; pinned?: number; archived?: number; tier: string }[] };

function size(bytes: number) {
  return bytes < 1024 ? `${bytes} B` : bytes < 2 ** 20 ? `${(bytes / 1024).toFixed(1)} KiB` : `${(bytes / 2 ** 20).toFixed(2)} MiB`;
}

function Thumbnail({ id, ru }: { id: number; ru: boolean }) {
  const [src, setSrc] = useState("");
  async function load() {
    try {
      const response = await fetch(`/local/image/${id}`);
      const image = await createImageBitmap(await response.blob(), { resizeWidth: 144 });
      const canvas = document.createElement("canvas");
      canvas.width = image.width; canvas.height = Math.min(image.height, 144);
      canvas.getContext("2d")?.drawImage(image, 0, 0);
      image.close(); setSrc(canvas.toDataURL());
    } catch { setSrc("error"); }
  }
  const label = `${ru ? "Миниатюра" : "Thumbnail"} #${id}`;
  return src === "error" ? <span>{ru ? "Недоступно" : "Unavailable"}</span> : src ? <img alt={label} src={src} /> : <button onClick={load}>{label}</button>;
}

export function Modes({ ru, policy, change }: { ru: boolean; policy: Policy; change: (value: Policy) => void }) {
  const choices = [
    ["Light", ru ? "Метрики и хеши без путей и текста блоков. Меньше деталей." : "Metrics and hashes without block paths or text. Fewer details."],
    ["Balanced", ru ? "Пути и первые 200 символов блока. Фрагменты могут содержать личные данные." : "Paths and the first 200 characters per block. Excerpts may contain private data."],
    ["Full", ru ? "Полные блоки после маскирования. Больше деталей и расход места, возможны секреты." : "Complete scrubbed blocks. More detail and space; secrets may remain."],
  ];
  return <fieldset className="storage-modes">
    <legend>{ru ? "Что сохранять при импорте" : "What to keep on import"}</legend>
    {choices.map(([name, text]) => <label key={name}>
      <input type="radio" name="mode" checked={policy.mode === name.toLowerCase()}
        onChange={() => change({ ...policy, mode: name.toLowerCase() })} />
      <span><strong>{name}</strong> · {text}</span>
    </label>)}
    <p>{ru ? "Во всех режимах остаются названия и метаданные сеансов. Старые записи не меняются." : "All modes retain session titles and metadata. Existing records stay unchanged."}</p>
  </fieldset>;
}

async function request(path: string, body?: unknown) {
  const response = await fetch(`/local/${path}`, body ? {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  } : {});
  if (!response.ok) throw new Error();
  return response.json();
}

export function StoragePage() {
  const ru = readInitialLang() === "ru";
  const [data, setData] = useState<Preview>();
  const [policy, setPolicy] = useState<Policy>();
  const [state, setState] = useState("loading");
  const dialog = useRef<HTMLDialogElement>(null);
  const [pending, setPending] = useState<{ action: string; run?: number; token?: string; text: string }>();
  const [notice, setNotice] = useState("");
  const names: Record<string, string> = ru ? { optimize: "Оптимизировать", archive: "В архив", restore: "Восстановить", pin: "Закрепить", unpin: "Открепить", gc: "Удалить неиспользуемые блоки", cleanup: "Удалить детали", hot: "Активный", warm: "Тёплый", cold: "Архив", blocks: "Блоки", recipes: "Ссылки", parts: "Фрагменты", images: "Изображения", orphan: "Без ссылок" } : { optimize: "Optimize", archive: "Archive", restore: "Restore", pin: "Pin", unpin: "Unpin", gc: "Remove unused blocks", cleanup: "Delete detail" };
  const title = ru ? "Хранилище" : "Storage";
  useEffect(() => {
    document.title = `${title} · burndiff`;
    let active = true;
    request("maintenance", { action: "stats" }).then(value => {
      if (active) { setData(value); setPolicy(value.policy); setState("ready"); }
    }).catch(() => { if (active) setState("error"); });
    return () => { active = false; };
  }, [title]);
  useEffect(() => {
    if (pending) dialog.current?.showModal();
  }, [pending]);
  async function preview(action: string, run?: number) {
    try {
      const result = await request("maintenance", { action, run });
      const text = action === "optimize" ? `${ru ? "Кандидатов" : "Candidates"}: ${result.candidates}. ${ru ? "Для резервной копии и журнала требуется" : "Backup and journal require"} ${size(result.required)} · ${ru ? "свободно" : "free"} ${size(result.free)}` : action === "gc" ? `${size(result.reclaimable)} · ${ru ? "Место останется внутри SQLite." : "Space stays inside SQLite."}` : action === "cleanup" ? `${ru ? "Безвозвратно удалить текст и превью. Ходов" : "Permanently remove text and previews. Turns"}: ${result.turns}` : `${ru ? "Весь запуск" : "Entire run"} #${run} · ${result.label}`;
      setPending({ action, run, text, token: result.token });
    } catch { setState("error"); }
  }
  async function update(action: string) {
    setState("loading");
    setNotice("");
    try {
      if (action === "save") await request("storage", policy);
      else if (action !== "analyze") {
        const result = await request("maintenance", { action, run: pending?.run, confirm: pending?.token, dry_run: false });
        if (result.backup) setNotice(`${ru ? "Резервная копия" : "Backup"}: ${result.backup}`);
      }
      const value = await request("maintenance", { action: "analyze" });
      setData(value); setPolicy(value.policy); setState("saved");
    } catch { setState("error"); }
  }
  const locked = state === "loading" || state === "editing";
  return <main className="local-setup storage-page">
    <a href="/">← {ru ? "Обзор" : "Overview"}</a> · {ru ? "Настройки" : "Settings"}<h1>{title}</h1>
    {data && policy && <>
      <p>{ru ? "Занято в базе" : "Used in database"}: <strong>{size(data.used)}</strong> · {ru ? "На диске" : "On disk"}: {size(data.disk)}</p>
      <p>{ru ? "Свободно внутри базы" : "Reusable pages"}: {size(data.reusable)} · {ru ? "Можно освободить" : "Reclaimable"}: {size(data.reclaimable)}</p>
      <p>{ru ? "Прирост за сегодня / 7 дней" : "Growth today / 7 days"}: {size(data.daily)} / {size(data.weekly)}<br />{ru ? "Прогноз на 30 дней по разбросу за неделю" : "30-day estimate from weekly range"}: {data.forecast.map(size).join(" – ")}</p>
      <p>{ru ? "Сжатие" : "Compression"} {data.compression}× · {ru ? "Дедупликация" : "Deduplication"} {data.dedup}×</p>
      <div className="storage-actions"><button disabled={locked} onClick={() => update("analyze")}>{ru ? "Анализировать" : "Analyze"}</button>
      {["optimize", "gc"].map(action => <button key={action} disabled={locked || (action === "gc" && !data.reclaimable)} onClick={() => preview(action)}>{names[action]}…</button>)}</div>
      <p role="status">{notice}</p>
      {(["categories", "sources", "projects"] as const).map((field, index) => <details key={field}>
        <summary>{(ru ? ["По категории", "По источнику", "По проекту"] : ["By category", "By source", "By project"])[index]}</summary>
        {Object.entries(data[field]).map(([key, bytes]) => <p className="storage-line" key={key}>{field === "categories" ? key === "previews" && ru ? "Превью" : names[key] ?? key : key}<strong>{size(bytes)}</strong></p>)}
        {field === "categories" && data.images.map(id => <Thumbnail key={id} id={id} ru={ru} />)}
      </details>)}
      <details><summary>{ru ? "Крупнейшие сеансы" : "Largest sessions"}</summary>
        <p>{ru ? "Общие блоки учтены один раз. Действия применяются ко всему запуску." : "Shared blocks count once. Actions affect the whole run."}</p>
        {data.sessions.map(item => <div key={item.id}><p className="storage-line">#{item.id} · {item.label} · {names[item.tier] ?? item.tier}<strong>{size(item.bytes)}</strong></p>
          <div className="storage-actions">{[item.archived ? "restore" : "archive", item.pinned ? "unpin" : "pin"].map(action => <button key={action} disabled={locked} onClick={() => preview(action,item.run)}>{names[action]}…</button>)}</div></div>)}
      </details>
      {data.paused && <p role="alert">{ru ? "Импорт приостановлен. Освободите место или увеличьте лимит." : "Import paused. Free space or raise the limit."}</p>}
      <form onSubmit={event => { event.preventDefault(); void update("save"); }} onChange={() => setState("editing")}>
        <fieldset disabled={state === "loading" || state === "confirm"}>
          <Modes ru={ru} policy={policy} change={setPolicy} />
          <label><input type="checkbox" checked={!!policy.zero_copy} onChange={event => setPolicy({ ...policy, zero_copy: event.target.checked })} />{ru ? "Full: ссылки на локальный JSONL. При замене файла текст станет недоступен." : "Full: reference local JSONL. Replacing the file makes text unavailable."}</label>
          <label><input type="checkbox" checked={!!policy.image_metadata} onChange={event => setPolicy({ ...policy, image_metadata: event.target.checked })} />{ru ? "Для новых запросов прокси сохранять только метаданные изображений. Восстановление невозможно." : "Keep only image metadata for new proxy requests. Images cannot be restored."}</label>
          {(["warm_days", "cold_days"] as const).map((field,index) => <label key={field}>{(ru ? ["Тёплый уровень через, дней", "В архив через, дней"] : ["Warm after, days", "Archive after, days"])[index]}<input type="number" min="0" max="3650" required value={Number.isNaN(policy[field]) ? "" : policy[field] ?? 0} onChange={event => setPolicy({ ...policy, [field]: event.target.valueAsNumber })} /></label>)}
          <label>{ru ? "Срок хранения, дней" : "Retention, days"}<input type="number" min="0" max="3650" required value={Number.isNaN(policy.retention_days) ? "" : policy.retention_days} onChange={event => setPolicy({ ...policy, retention_days: event.target.valueAsNumber })} /></label>
          <label>{ru ? "Лимит базы, МиБ" : "Database limit, MiB"}<input type="number" min="0" max="1048576" required value={Number.isNaN(policy.limit_mib) ? "" : policy.limit_mib} onChange={event => setPolicy({ ...policy, limit_mib: event.target.valueAsNumber })} /></label>
          <p>{ru ? "0 отключает ограничение. Лимит приостанавливает импорт после пакета. Удаление только вручную." : "0 disables a limit. Import pauses after a batch reaches the limit. Deletion is always manual."}</p>
          <button type="submit">{ru ? "Сохранить и проверить" : "Save and preview"}</button>
        </fieldset>
      </form>
      {!["editing", "loading", "error"].includes(state) && <section>
        <h2>{ru ? "Предпросмотр очистки" : "Cleanup preview"}</h2>
        <p>{ru ? "В трассировке и Context X-Ray исчезнут тексты и превью старых локальных сеансов. Метрики, стоимость и журналы останутся." : "Trace and Context X-Ray lose text and previews for old local sessions. Metrics, cost and source logs remain."}</p>
        <p>{ru ? "Запусков" : "Runs"}: {data.runs} · {ru ? "Ходов" : "Turns"}: {data.turns}</p>
        {data.runs > 0 && <button onClick={() => preview("cleanup")}>{names.cleanup}…</button>}
      </section>}
    </>}
    <dialog ref={dialog} aria-labelledby="maintenance-title" onClose={() => setPending(undefined)}>
      {pending && <><h2 id="maintenance-title">{names[pending.action]}</h2><p>{pending.text}</p>
        <footer><button autoFocus onClick={() => dialog.current?.close()}>{ru ? "Отмена" : "Cancel"}</button>
        <button onClick={() => { dialog.current?.close(); void update(pending.action); }}>{names[pending.action]}</button></footer></>}
    </dialog>
    <p role="status">{state === "loading" ? "…" : state === "saved" ? (ru ? "Данные обновлены." : "Updated.") : state === "error" && <a href="/?local=storage">{ru ? "Не удалось обновить данные. Повторить проверку" : "Update failed. Reload preview"}</a>}</p>
  </main>;
}
