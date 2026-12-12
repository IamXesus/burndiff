# Kandev adapter and optional panel

Public source inspected at `kdlbs/kandev@888a658ce613cc4fa745f5758465bf05a2883033`.
These are source contracts, not evidence that a particular installation, exporter
or credentials are available. No request to a running Kandev instance is needed.

## Automatic file selection

`burndiff import <log> --kandev`, `burndiff watch --path <logs> --kandev` and
launcher opt-in read `~/.burndiff/local/kandev.json`. Supply the normalized
[snapshot](../../tests/fixtures/outcomes.json) or this Burndiff envelope:

```json
{"history":[{"revision":1,"task":{"id":"first","parent_id":"root"},
 "turns":[{"id":"turn-1","session_id":"worker","task_id":"first",
   "started_at":"2026-01-01T10:20:00Z","completed_at":"2026-01-01T10:30:00Z",
   "metadata":{"workflow_step_id_at_start":"work","workflow_step_transition_id_at_start":11}}],
 "transitions":[{"id":"11","to_workflow_id":"ship","to_workflow_step_id":"work"}]}]}
```

- [Task and Turn](https://github.com/kdlbs/kandev/blob/888a658ce613cc4fa745f5758465bf05a2883033/apps/backend/internal/task/models/models.go):
  use explicit parent, turn IDs, timestamps and start stamps only. A turn is an
  execution attempt, not a billed call. Current workflow, state, descriptions,
  arbitrary metadata and raw review text are not copied. The history projection
  never asserts a successful delivery. Missing ancestor records are flagged.
- [Step ledger](https://github.com/kdlbs/kandev/blob/888a658ce613cc4fa745f5758465bf05a2883033/apps/backend/internal/task/handlers/step_transition_handlers.go):
  producer may supply task-scoped `items` from all pages of
  `GET /api/v1/tasks/:id/step-transitions` as `transitions`. Require an exact
  stamped transition ID and matching destination step. Only set envelope field
  `complete_history: true` if every entry from task creation is accounted for;
  only then count entries for this task/step through the current numeric ledger
  ID ([ordering](https://github.com/kdlbs/kandev/blob/888a658ce613cc4fa745f5758465bf05a2883033/apps/backend/internal/task/repository/sqlite/step_transitions.go)).
  A final page alone does not establish historical completeness.
- Missing contracts: an authorized atomic producer with monotonic task revisions
  and complete execution/config/build/package stamps; a structured rework-to-finding
  and MR association; trusted verified-release evidence per root. Invocation
  identity/model/effort also depend on the selected provider logs. No current
  profile, Done state or merge is substituted for missing evidence.

## Panel module, not an installed plugin

[UI module](ui/bundle.js) uses the upstream
[task panel registration](https://github.com/kdlbs/kandev/blob/888a658ce613cc4fa745f5758465bf05a2883033/docs/decisions/2026-08-01-plugin-task-panel-contributions.md)
and [host React binding](https://github.com/kdlbs/kandev/blob/888a658ce613cc4fa745f5758465bf05a2883033/apps/backend/cmd/plugin-fixture/fixture-package/ui/bundle.js).
For an authorized host package with ID `burndiff`, include the module as its UI
entry. No package is installed or enabled by Burndiff. The default link assumes
an operator-provided `/burndiff/` redirect to the profiler root (preserve the
fragment); alternatively configure `profiler` in the bundle before packaging.
Only clicking the estimate button requests the same-origin read-only route
`/burndiff/api/outcomes/task?task_id=…`. An authenticated operator-managed proxy
must enforce task/tree access before forwarding to `GET /api/outcomes/task`;
do not forward arbitrary profiler routes or distribute ingest tokens. No proxy:
the link still works when configured, but the panel reports unavailable data.
Tested against a synthetic host only. In standalone mode open
`/#outcomes?task=first` directly on the profiler.
