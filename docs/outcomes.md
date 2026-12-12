# Deliveries

## Verification

From a checkout with the UI built and the Python environment installed, use a
**new** database (the script refuses existing paths):

```sh
python docs/verification_demo.py verification.db
burndiff ui --db verification.db --no-open
```

Open `http://127.0.0.1:8788/#runs/1` → **What-if**, set the cap to `100`,
open **Verify against deliveries**, choose `v2`, then **Download JSON report**.
The synthetic baseline projects 46,678 fewer tokens. Observed releases fall
from 1/1 to 0/1; a failed delivery is not a free release. Expect a regression
warning **and** insufficient evidence. No model, prompt edit or deployment is involved.

The current scenario identifies oversized results and repeated reads by local
operation links. Its trace must map to a single known delivery tree with full
turn coverage. Compare whole revisions of the same workflow, not filtered calls.
Unlinked legacy data or mixed revisions cannot anchor a report. A change in the
stored fingerprints is evidence of a configuration difference, not proof that
the simulated rule ran. Missing or inconsistent fingerprints remain explicit.

The descriptive gate requires ten closed trees per side, no open or incomplete
trees, complete classification and prices, a release on each side, one observed
build/model/effort profile and all follow-up starts at or after baseline ends.
Acceptance must not fall, returns must not rise, and estimated spend per release
must drop. These are delivery proxies, not answer grading or proof of causation.
Export before leaving: the JSON freezes the scenario and cohort counts, not a
live query. It omits texts, paths, revision names, external IDs and digests.
Local numeric run/operation links, usage and estimated costs remain; share only
if appropriate. Links require the same database and may expire after cleanup.

## Workflow Lab

Open `/#outcomes` and expand **Workflow Lab**. Each root counts once. Filters
must match a single invocation (or a visit with missing invocation data); costs
still include the entire tree. Groups use `workflow_id` and `config_revision`.
Conflicting IDs, revisions or known versions make a tree mixed. Otherwise any
missing ID, revision or expected child makes it unknown. Trees missing children
have no full-tree timing or retry counts. Neither group participates in matching.
The checkbox retains only complete sets of observed (build, model, effort)
tuples shared by closed trees in at least two revisions of the same workflow.
This does not balance sample sizes, task difficulty or package mix. Differences
are descriptive, not causal. Configured models never fill observation gaps.

Optional attempt fields: `workflow_version` and `fingerprints` with keys
`instructions`, `skills`, `tools`, `delegation`. Supply only lowercase 64-hex
SHA-256 digests of canonical, secret-free inputs computed by the exporter at
execution time. Change `config_revision` when effective settings change. Never
send raw inputs or backfill old snapshots. The optional root timestamp
`verified_release_at` (ISO 8601 with offset) measures time from first start to
verification only with `verified_release_id` and complete starts; the last
attempt end is not a release timestamp.

Acceptance = verified roots / (verified + failed). Release cost covers verified
trees only. Cohort spend includes failures and requires complete prices and calls.
Returns count roots with rework among classified roots; retries are separate.
Missing observations are excluded per metric. p90 uses nearest rank for n ≥ 10;
links flag trees strictly above any available p90, not statistical anomalies.

## Import

No Kandev database, network discovery, credentials or per-run tagging. This is a
read-only **file adapter** for a normalized export, not a native Kandev or GitLab
API client. Use one Kandev installation and GitLab instance per burndiff database.

```sh
burndiff import --metadata tests/fixtures/outcomes.json
burndiff import rollout.jsonl --kandev
burndiff watch --path ./chosen-logs --kandev
burndiff import rollout.jsonl --metadata outcomes.json
burndiff watch --path ./chosen-logs --metadata outcomes.json --once
burndiff ui
```

The first command imports synthetic metadata only; without matching transcripts
the price is unknown. The synthetic calls in `tests/test_outcomes.py` exercise
the full example: $7 tree including $1 rework, $3 abandoned, $10 per release.
Open `/#outcomes` or link to `/#outcomes?task=first` (URL-encode the task ID).
The latter shows the containing tree, not an access boundary. `GET /api/outcomes`
returns all trees. See the [optional task panel](../plugins/kandev/README.md).

**Automatic opt-in:** `--kandev` or the separate local launcher checkbox reads
`~/.burndiff/local/kandev.json` on the agent machine. No per-run configuration:
match both marker IDs in selected transcripts, keep complete matched tasks and
ancestors, and restrict MR links to those tasks. Omitted children reduce coverage.
Watch rechecks the file even when logs do not grow. `--metadata PATH` instead
authorizes the entire explicit offline export. Both modes require explicit
transcript paths in CLI watch. No background network discovery.
Launcher consent persists. Deliveries distinguishes file readability/matches,
unknown external producer availability and no direct Kandev connection. A separate
UI server does not monitor the collector's file. Reload after the
next scan. Missing/invalid files keep the last good data. Stop and remove the
local consent file to reselect sources; disabling does not erase stored history.

**Remote:** set the same private `BURNDIFF_INGEST_TOKEN` via a secret manager on
receiver and agent host. Start `burndiff ui --no-open` behind an authenticated
TLS reverse proxy. Restrict reads too: the token only protects writes. On the
agent host run `burndiff watch --path ./chosen-logs --kandev
--target https://profiler.example`. This explicitly uploads the selected logs
(including existing history and potentially sensitive content) and allow-listed
metadata via bearer-authenticated `/api/ingest` and `/api/ingest/metadata`.
Choose a new isolated log directory for future-only collection. The viewer needs
only a browser. Never expose the UI directly. Retry after disconnect; the cursor
and revisions make replay safe. No remote action occurs in local launcher mode.

## Source contract and limits

For source evidence and the raw turn/transition projection, see
[Kandev field contract](../plugins/kandev/README.md). GitLab's
[MR API](https://docs.gitlab.com/api/merge_requests/) defines `project_id`,
`iid` and `state`; `revision` and `task_ids` are exporter fields, not GitLab facts.

Use the [fixture](../tests/fixtures/outcomes.json) and strict
[schema](../src/burndiff/ir/outcomes.py). Publish JSON atomically, at most 8 MiB.
Supply only opaque identifiers, never prompts, review text, credentials, URLs or
configuration bodies. Extra fields are rejected. Each task or MR is a complete
snapshot; increase its positive `revision` when it changes, retaining prior
attempts. Equal/older revisions are ignored. Omission does not delete records.

| Fields | Source and availability |
| --- | --- |
| `task_id`, `session_id` | Kandev Task/Session ID markers parsed by `ir/classify.py` and stored as `kandev_task_id`, `kandev_session_id`; otherwise an unambiguous exact transcript session ID. |
| `parent_id`, `root_id`, `package`, `state` | Exported execution ancestry and package number. Follow parent only, never dependencies. Related-task contracts expose parent links, not immutable historical snapshots. Missing parents, cycles and inconsistent roots are flagged. |
| `id`, `kind`, `workflow_id`, `workflow_step_id`, `visit`, `config_revision`, `backend_build` | Producer records a stable attempt ID per task, step entry ordinal per task/step, effective immutable revision or fingerprint and build at execution. Workflow/step IDs exist in task contracts; current definitions cannot prove history. |
| `started_at`, `ended_at`, `response_ids` | Optional timezone-aware execution bounds and provider IDs. Match within session by explicit IDs first, otherwise unique visit or non-overlapping interval `[start,end)`. Ambiguity stays unknown. Elapsed is last end minus first start, not summed parallel work. |
| `configured_model`, `configured_effort` | Optional execution snapshot only. Observed model is the recorded invocation model; effort comes from Codex usage/turn context or proxy request, not proof of provider internals. Missing values stay unknown. |
| `return_reason`, `finding_ids` | Structured cause on the rework visit (`kind: return`); `retry` is separate. Finding IDs annotate, never multiply costs. |
| `verified_release_id` | Trusted producer's evidence ID on the root only, after verified release. Not independently checked online. Done, QA, a child or merge never deliver a root. |
| `gitlab` | Normalized `project_id` + MR `iid`, `state`, `revision`, `task_ids` from the exporter. Shared references are informational only. |

An automated upstream execution-event export covering these fields was **not**
verified. Without a producer, historical values remain unknown; never backfill
from today's settings. The adapter does not poll Kandev or mutate tasks.

All-time cohort = known API-rate estimates for delivered + explicitly failed
trees divided by delivered roots. Pending and unknown roots and unlinked calls
are separate. No releases, missing expected calls or missing prices give an
undefined ratio; partial sums show priced/recorded calls. This is not actual
spend. Deduplication uses provider response IDs and the existing proxy/Codex
pairing; without stable IDs only stored turn identity is known. Missing traces
not referenced by any export cannot be detected. The return subtotal is already
in the tree. Reopen the page to refresh after import.
