const profiler = "/burndiff/";

window.registerKandevPlugin("burndiff", {
  initialize(registry, host) {
    const { createElement: element, useEffect, useState } = host.React;
    const money = value => value == null ? "—" : `$${value.toFixed(4)}`;

    function Breakdown({ taskId }) {
      const ru = document.documentElement.lang.startsWith("ru");
      const [requested, setRequested] = useState(false);
      const [tree, setTree] = useState(null);
      const [failed, setFailed] = useState(false);
      const id = encodeURIComponent(taskId);
      useEffect(() => {
        if (!requested) return;
        const controller = new AbortController();
        fetch(`/burndiff/api/outcomes/task?task_id=${id}`, {
          signal: controller.signal, mode: "same-origin", redirect: "error", cache: "no-store",
        }).then(response => {
          if (!response.ok) throw new Error();
          return response.json();
        }).then(data => {
          if (!controller.signal.aborted && data.tasks.some(task => task.task_id === taskId)) setTree(data);
          else throw new Error();
        }).catch(() => {
          if (!controller.signal.aborted) setFailed(true);
        });
        return () => controller.abort();
      }, [id, requested, taskId]);

      return element("section", { style: { padding: 12, overflowWrap: "anywhere" } },
        element("a", { href: `${profiler}#outcomes?task=${id}`, target: "_blank", rel: "noreferrer" },
          ru ? "Открыть дерево в Burndiff" : "Open tree in Burndiff"),
        !requested && element("p", null, element("button", { type: "button", onClick: () => setRequested(true) },
          ru ? "Запросить оценку по ID задачи" : "Request estimate by task ID")),
        failed && element("p", { role: "status" }, ru ? "Данные недоступны" : "Data unavailable"),
        tree && element("div", null,
          element("p", null, tree.root_id, " · ", ru ? ({delivered:"выпущено",failed:"неудача",pending:"в работе",unknown:"неизвестно"})[tree.state] : tree.state),
          element("p", null, ru ? "Оценка API, не списания: " : "API estimate, not spend: ", money(tree.known_usd),
            ` · ${tree.priced}/${tree.calls}`, tree.partial && (ru ? " · неполные данные" : " · partial data")),
          element("p", null, ru ? "В том числе доработки: " : "Includes rework: ", money(tree.rework_usd)),
          element("ul", null, tree.tasks.map(task => element("li", { key: task.task_id },
            task.task_id, " · ", money(task.known_usd), ru ? " · попыток: " : " · attempts: ", task.attempts)))),
      );
    }

    registry.registerTaskPanel({
      id: "deliveries", title: "Burndiff", mobileEnabled: true,
      Component: ({ taskId }) => taskId ? element(Breakdown, { key: taskId, taskId }) : null,
    });
  },
});
