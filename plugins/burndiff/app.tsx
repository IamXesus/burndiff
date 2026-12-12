import { definePluginApp, type BbNavigate, type PluginBrowserBbSdk } from "@get-bb/plugin-sdk/app";
import { toast } from "sonner";
import { profiler, snapshot } from "./snapshot.ts";

function action(ids: string[], sdk: PluginBrowserBbSdk, navigate: BbNavigate) {
  const compare = ids.length === 2;
  return {
    label: compare ? "Compare two threads" : "Analyze this thread",
    icon: "Zap" as const,
    async run() {
      const reports = await Promise.all(ids.map(async id => {
        try {
          return await snapshot(sdk.threads.events, id);
        } catch {
          return "Usage unavailable. Reconnect to bb, check SDK compatibility and retry.";
        }
      }));
      toast.custom(notice => (
        <div style={{ overflowWrap: "anywhere", width: "min(350px, 100vw - 48px)", padding: 16,
          boxSizing: "border-box", background: "Canvas", color: "CanvasText", border: "1px solid GrayText",
          borderRadius: 10, fontSize: 14, lineHeight: 1.5, maxHeight: "75vh", overflowY: "auto" }} onKeyDown={event => {
          if (event.key === "Escape") toast.dismiss(notice);
        }}>
          <strong>Burndiff · latest snapshots only</strong>
          {reports.map((report, index) => <p style={{ marginBlock: 10 }} key={ids[index]}><strong>{ids[index]}</strong>: {report}</p>)}
          <p style={{ marginBlock: 10 }}>Not a full bill. For operation evidence, import separately on this device. Remote files are not copied.</p>
          <form onSubmit={event => {
            event.preventDefault();
            const run = String(new FormData(event.currentTarget).get("run") ?? "");
            if (!navigate.openUrl(profiler(run, compare))) toast.error("Open Burndiff manually at 127.0.0.1:8788.");
          }}>
            {!compare && <label>Local run ID (optional) <input name="run" inputMode="numeric" autoComplete="off"
              pattern="[1-9][0-9]*" size={8} style={{ border: "1px solid", borderRadius: 4, padding: 4 }} /></label>}
            <button type="submit" style={{ display: "block", marginTop: 8, textDecoration: "underline" }}>
              Open local {compare ? "Compare" : "profiler"} ↗
            </button>
          </form>
          <p style={{ marginBlock: 10 }}>Not opening? Start Burndiff on 127.0.0.1:8788 and retry.</p>
          <button type="button" onClick={() => toast.dismiss(notice)}>Dismiss</button>
        </div>
      ), { duration: Infinity });
    },
  };
}

export default definePluginApp(app => {
  if (!app.slots.experimental_threadAction) {
    toast.error("Burndiff needs a bb release with thread actions (SDK 0.6.255).");
    return;
  }
  app.slots.experimental_threadAction({
    id: "analyze",
    title: "Analyze this thread",
    icon: "Zap",
    group: "burndiff",
    item: ({ thread, sdk, navigate }) => action([thread.id], sdk, navigate),
    experimental_bulkItem: ({ threads, sdk, navigate }) => threads.length === 2 && threads[0].id !== threads[1].id
      ? action(threads.map(thread => thread.id), sdk, navigate) : null,
  });
});
