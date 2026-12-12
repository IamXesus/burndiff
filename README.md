# burndiff

[Русская версия](README.ru.md)

`burndiff` profiles token usage in local agent runs. Import JSONL transcripts or
capture model calls through an HTTP proxy, then use the CLI and web profiler to
find repeated work, investigate cache busts, and compare workflow versions.
Runs are stored in a local SQLite database. Imports, reports, and the demo work
offline.

[Deliveries and cost per verified release](docs/outcomes.md): optional offline
Kandev/GitLab export, local consent, remote collector and task links.

[Burndiff for bb](plugins/burndiff/README.md) is an optional thread action for reported usage and local profiler links.

## Standalone desktop (candidate builds)

No installed Python, Node or Docker needed. These are unsigned candidates, not a
published release. See [build targets and checks](docs/desktop.md). Choose a trusted
archive matching your OS and CPU. Compare its SHA-256 with the adjacent `.sha256`
before extracting the **whole** archive to a new folder:

- Windows x64: `Get-FileHash .\burndiff-windows-x64.zip`, extract in Explorer,
  then run `.\burndiff\burndiff.exe` in PowerShell.
- macOS arm64/x64: `shasum -a 256 -c burndiff-macos-arm64.tar.gz.sha256`,
  `tar -xzf burndiff-macos-arm64.tar.gz`, then `./burndiff/burndiff` (Intel: replace `arm64` with `x64`).
- Linux x64/arm64: `sha256sum -c burndiff-linux-x64.tar.gz.sha256`,
  `tar -xzf burndiff-linux-x64.tar.gz`, then `./burndiff/burndiff` (ARM: replace `x64` with `arm64`).

Do not bypass OS security warnings. The local browser opens on loopback; use
`--no-open` and the printed URL if needed. No network is needed after extraction.
Stop with Ctrl+C in the terminal and wait for shutdown; closing the tab does not stop watching.
For upgrades, stop first, back up `~/.burndiff/local/` and keep the previous program folder.
To uninstall, remove the extracted folder. Keep the data folder to retain history,
or remove it separately only after backup if you want to forget history, settings
and replay protection. Never delete the original agent directories.

**Storage** controls future personal imports. Light retains metrics, hashes and
metadata but no block text or target paths; path and content analysis is limited.
Balanced (fresh default) also keeps paths and 200-character excerpts. Full keeps
compressed scrubbed blocks. Titles, metadata and excerpts can still be sensitive.
Existing unconfigured databases keep Full with both limits off. Changing mode does
not rewrite history. New defaults: 90 days and 1024 MiB; zero disables each limit.
The size threshold pauses imports between batches, not a hard disk quota. SQLite
indexes, WAL and in-flight writes can exceed it. Save and preview, then explicitly
confirm to remove block detail from local runs whose last turn has expired; if full and none
expired, review one oldest run at a time. Space is reused, not necessarily returned
to the OS. Session watermarks skip pruned turns even on replay. Original logs stay
untouched. Docker, remote ingest and the optional `ui` server keep their existing behavior.

See [Storage: analysis, optimization and rollback](docs/storage.md) for the local dashboard,
CLI, archive and pin controls, image and JSONL options, and synthetic measurements.

## Quick start

Download the wheel from the `python-distributions` CI artifact or build it from
source. The wheel requires Python 3.12 or later and includes the web UI.

```sh
uvx --from ./dist/burndiff-0.3.2-py3-none-any.whl burndiff --version
uvx --from ./dist/burndiff-0.3.2-py3-none-any.whl burndiff demo
```

The version command prints `0.3.2`. Add `--offline` to `uvx` once the required
Python environment and dependencies are cached. To install into an active Python
environment, run `pip install ./dist/burndiff-0.3.2-py3-none-any.whl`.

The demo seeds two synthetic runs, `v1` and `v2`. Open Overview at
http://127.0.0.1:8788, then open a run from Sessions or select both versions in
Compare. Use `demo --no-open` to start the server without opening a browser, or
`demo --no-ui` to seed the database without starting the server. Run
`burndiff ui` to browse existing runs. Both commands accept `--host`, `--port`,
and `--db`. Reload the page after importing or capturing a run.

![Overview with token usage, cache hits, cost, cache busts, and run rankings](docs/overview-dark.png)

### Local startup without Docker

Use the wheel **built from this checkout**, not a registry release. With uv and
Python 3.12+ installed, first run one of these commands (or use `burndiff`
directly after installing the wheel):

```sh
uvx --from ./dist/burndiff-0.3.2-py3-none-any.whl burndiff
uvx --from ./dist/burndiff-0.3.2-py3-none-any.whl burndiff doctor --source codex --source claude --days 7
```

No registration, proxy or agent changes. Open the printed `127.0.0.1` URL if
the browser does not open (`--no-open` skips it). Port 8788 falls back to a
free port. Only filenames are discovered until you allow access. Select Codex,
Claude Code or Antigravity and an initial lookback (7 days by default). A zero
count can mean a missing or inaccessible directory. Check permissions or start
a new agent session. Parsing may read older lines for context; only turns with
an explicit time zone from the cutoff onward enter the local database.

The foreground watcher resumes on subsequent launches. Ctrl+C stops it and
the UI; closing a tab does not. No telemetry or remote forwarding. Protect
`~/.burndiff/local/`: it stores consent, cursor and SQLite data including
potentially sensitive text, separately from `--db` and standalone `watch`.
To choose again, stop burndiff and move this directory aside. To uninstall,
use `pip uninstall burndiff` for a pip install and remove the local directory
only if you no longer need its data. `uvx` and `npx` use caches, not a global install.

`doctor` explicitly requests a one-time scan with no server or saved state.
Repeat `--source` or omit it for all agents. The report excludes future and
undated turns. Unknown model prices are not zero; replay estimates are not
invoices. A warm local check took 0.43 s including Python startup: one synthetic
Antigravity JSONL with three `PLANNER_RESPONSE` records aged 8, 2 and 1 days,
each with 4,000 input and 10 output tokens (two included; target under 60 s).

Optional local launcher (Node 18+, npm, uvx and a trusted local wheel; no
published npm command). Prime uv's dependency cache first. The launcher
does not download Python or binaries. A cold installation needs network access
or a prepopulated cache with a compatible Python and all dependencies.

```sh
npm pack ./npm --pack-destination dist
BURNDIFF_WHEEL="$PWD/dist/burndiff-0.3.2-py3-none-any.whl" \
  npx --offline --yes --package=./dist/burndiff-local-0.3.2.tgz burndiff-local doctor
```

### Docker Compose

```sh
docker compose up --build -d
docker compose run --rm ui demo --no-ui
```

The UI runs at http://127.0.0.1:8788 and the proxy at http://127.0.0.1:8787.
Both ports are published on loopback by default. The services share the
`burndiff-data` volume and use `/data/burndiff.db`. Uvicorn access logging is
disabled on the proxy so URLs containing Gemini's `key` query parameter are
kept out of the access log.

Set `BURNDIFF_INGEST_TOKEN` in the Compose environment to enable HTTP ingest on
`ui`. To use a custom pricing catalog, mount the file read-only in both
services and set `BURNDIFF_PRICING_PATH` to its path inside the containers.
[VM127 upgrade and rollback runbook (Russian)](docs/vm127-upgrade.md)

## Import transcripts

```sh
burndiff import /path/to/transcript.jsonl --flow example --ver v1 --stage plan --run task-42
burndiff runs
burndiff inspect 1
burndiff report 1 --top 10
burndiff report 1 --all
```

Use the run ID printed by `import` in `inspect` and `report`. The default database
is `~/.burndiff/burndiff.db`. Choose a different database with
`burndiff --db /path/to/burndiff.db` or `BURNDIFF_DB_PATH`.

Import a completed JSONL transcript from Antigravity, Claude Code, or Codex. The
importer detects the format or accepts `--format auto|antigravity|claude|codex`.
For Antigravity, pass `--prefer-full` with `transcript.jsonl` to use the adjacent
`transcript_full.jsonl` when it exists. To try the bundled fixture from a source
checkout, run `uv sync` and
`uv run burndiff import tests/fixtures/antigravity_sample.jsonl`.

The importer streams the file and reports how many malformed lines it skipped.
Importing identical content in the same format returns the original run ID.
Re-running an interrupted import preserves the indices of calls already stored.
Re-importing with tags updates the supplied values. The `--run` value also
becomes the run label. The `runs` table shows `Flow` and `Ver`.

In `inspect`, `Input` includes cache reads and writes, and `Usage` shows where
the counts came from. When provider usage is missing, the importer estimates
tokens from the available text using the local `tiktoken` cache or
`max(1, len(text) // 4)` for each nonempty text block. It scrubs authorization
headers, sensitive query parameters, and tokens with known prefixes before
storing block contents in zstd and generating previews.

The Claude Code importer supports text, thinking blocks, tool calls and
results, compaction boundaries, and sidechain sessions. The supported subset was
checked against the Claude Agent SDK documentation and tested with a synthetic
fixture. [Sessions](https://code.claude.com/docs/en/agent-sdk/sessions) · [Token usage](https://code.claude.com/docs/en/agent-sdk/cost-tracking)

## Watch active transcripts

```sh
burndiff watch --once --path /path/to/transcripts --db ~/.burndiff/burndiff.db
burndiff watch --source antigravity --interval 2
```

By default, `watch` discovers Antigravity logs under
`~/.gemini/antigravity-cli/brain`, Codex rollouts under `~/.codex/sessions`,
and Claude Code sessions under `~/.claude/projects`. Repeat `--path` to watch
specific files or directories. A newline completes a JSONL record. The
watcher prefers full Antigravity blocks when both sibling files are
available and follows new turns and tool results from either file.
Committed turns appear immediately in the UI and CLI.

The watcher saves acknowledged positions per destination in
`~/.burndiff/watch-state.json`. Use `--state` to give independent watcher
processes separate cursor files. Restarting with the same cursor resumes
delivery. Retrying a committed batch keeps the same turn IDs and can add
blocks that arrived late. Use `import` for a separate, completed snapshot.
In continuous mode, a trailing Codex legacy counter waits for the next usage
record or task completion so a late provider record can supersede its mirror.

To send batches over a private LAN, set `BURNDIFF_INGEST_TOKEN` to the same
secret on the UI host and the watcher host before starting the processes.

```sh
# On the receiver
burndiff ui --host 0.0.0.0 --no-open
# On the machine with the transcripts
burndiff watch --target http://burndiff.lan:8788
```

`ui --ingest-token` and `watch --token` also accept the token explicitly. With
the token configured, `POST /api/ingest` accepts bearer-authenticated JSON
batches of up to 8 MiB and acknowledges them after the SQLite commit. Use a
local database for individual turns larger than the HTTP limit. The watcher
connects directly to the ingest host, bypasses environment proxies, and
retries transient failures. The ingest route is absent by default.
Run `watch --once --target ...` for a single scan against that receiver. The
remote target replaces `--db`.

A batch identifies a transcript with `source` and `source_key`, carries
`label` and `run_meta`, and includes one `session` and its ordered `turns`.
Keep each `turn_index` stable across retries and include each block's
`token_count` when known. The response includes `run_id`, `accepted_turns`,
`max_turn_index`, and `last_turn_blocks`. The accepted count includes newly
inserted turns and turns whose block lists grew.

### Live diagnostics (off by default)

In the loopback app (`burndiff`), open a run and choose **Start live diagnostics**.
Only this panel refreshes every five seconds. Stop it or leave the trace to end
polling. Reconnects replace the snapshot rather than appending alerts. There is
no agent control, task update or outbound notification.

The panel checks the most recently appended session of the selected run, not
other runs in its workflow. It checks the last 16 turns and up to 64 trailing
blocks per turn. It shows one example per category: two successful reads of
the same path, three consecutive identical tool calls (or failures without
arguments), and confirmed provider cache drops. Missing paths in light storage
prevent read matching. Estimates cannot confirm a cache drop.

For a local MCP client, launch `burndiff mcp --run 42` over stdio (protocol
`2025-11-25`). Replace 42 with the numeric run ID. The default database is
`~/.burndiff/local/history.db`; pass `--db PATH` to select another file.
`current_burn`, `hotspots` (top five, zero-based indices) and `cache_health`
take no arguments and read the same recent window, not lifetime totals.
Responses contain counts only, no transcript text, paths or tool arguments.
Requests are limited to 16 KiB and replies to 4 KiB per line. The client
chooses what to do with these numbers; use a trusted local client.

## Capture model calls

```sh
burndiff proxy --host 127.0.0.1 --port 8787 --db ~/.burndiff/burndiff.db
```

Point your client to the local proxy. It supports OpenAI Chat
(`/v1/chat/completions`), OpenAI Responses (`/v1/responses`), Anthropic Messages
(`/v1/messages`), and Gemini (`/v1beta/models/<model>:generateContent` or
`:streamGenerateContent`, including `?alt=sse`). The path selects the official
upstream by default. For a local mock server or CPA, set
`--upstream http://127.0.0.1:8080` or `BURNDIFF_UPSTREAM`.

The proxy classifies requests by Kandev task and workflow stage from user
messages. Captures and imports sharing a Kandev task can appear in the same
run. A confirmed proxy/Codex match counts once in analytics. For calls outside
Kandev, a stable cache key or thread identity groups calls into a run. Calls
without either context fall into provider/model background runs. The web UI
hides background and single-turn runs by default. Use explicit tags to override
automatic classification, for example to label the planning stage.

```text
http://127.0.0.1:8787/t/flow=kandev,ver=v12,stage=plan,run=task-42/v1/chat/completions
```

You can also send the tags as `X-BurnDiff-Flow`, `X-BurnDiff-Ver`,
`X-BurnDiff-Stage`, and `X-BurnDiff-Run` headers. URL tags take precedence over
headers. Each of the four tags defaults to `default`. The `session` tag or
`X-BurnDiff-Session` header explicitly groups calls into a session. The proxy
strips the tag prefix and BurnDiff headers before forwarding the request.

The proxy forwards the original response body and its `Content-Encoding`. It
decodes gzip, deflate, and zstd separately for analysis, saves up to 16 MiB of
scrubbed request JSON, and analyzes the first 4 MiB of the decoded response for
the archive. It reads usage through the end of SSE streams, marks truncated JSON
as `truncated`, and estimates usage offline for OpenAI Chat SSE without usage
counts. Scrubbing and SQLite writes follow response delivery. Open captured runs
with `burndiff runs` and `burndiff inspect`.

To apply current classification and cache diagnostics to previously archived
proxy requests, preview the changes and then run:

```sh
burndiff reindex --db ~/.burndiff/burndiff.db --dry-run
burndiff reindex --db ~/.burndiff/burndiff.db
```

The dry run reports how many turns would change. Applying the plan updates
classification and cache diagnostics atomically. Reindex keeps existing turns
and blobs and can be run again. Calls without an archived request
retain their run and session. On databases captured before tag provenance was
stored, overrides are inferred from the recorded non-default tags.

## Report and compare

```sh
burndiff --db /tmp/burndiff-demo.db demo --no-ui
burndiff --db /tmp/burndiff-demo.db runs
burndiff --db /tmp/burndiff-demo.db report 1
burndiff --db /tmp/burndiff-demo.db compare v1 v2 --flow kandev-mvp
burndiff --db /tmp/burndiff-demo.db compare v1 v2 --json
```

The demo prints the IDs of its two `kandev-mvp` runs, each with `plan`, `dev`,
and `review` stages. Repeated demos in the same database return the same IDs.

`report RUN_ID` lists the 15 leaf blocks with the highest quadratic token
counts, grouped by stage and category, along with findings from four detectors
and confirmed cache busts. Use `--top N` to change the limit or `--all` to show
every leaf. A shared file directory appears once as `Path prefix`.

Quadratic token counts include each visible appearance of a block in history.
For imported data, a block counts from its first appearance through the turn
before the next compaction, or through the end of the session. For proxy
captures, attribution uses the saved, scrubbed requests. Server-side context
referenced by fields such as `previous_response_id` is unavailable.

A confirmed cache bust requires provider counts on both turns. The previous
turn must have read or written at least 1,024 cache tokens in total, and the
current turn must have read less than 80% of that total. When both prefixes are
available, `burndiff` records the first changed JSONPath and the unified diff.
Lost-cache cost measures the difference between regular and cached input rates
for the lost tokens. The CLI shows `префикс недоступен` when a confirmed bust lacks
a known path.

Input cost is attributed using the average input-token price on each turn,
including cache reads, cache writes, and regular input. If estimated block
sizes exceed the input usage, cost shares are scaled down to the actual input
cost. Run totals include output tokens. When pricing is partial, the total
sums the priced turns and reports how many turns lack a price. The CLI
displays unknown cost as `—` and known zero cost as `$0.00`.

`compare A B` accepts numeric run IDs or values of the `ver` tag. Imported and
proxied stages with identical `flow`, `ver`, and `run` tags are grouped into a
run that can be addressed by any of those stage IDs. Use `--flow` if a version
is ambiguous. Group comparisons report the median and linearly interpolated
p90 across runs. Deltas are B−A. The ten largest node deltas are ranked by
absolute change in quadratic tokens, using medians for groups. In JSON,
`top_drivers` contains up to ten leaf-level deltas. `cached_tokens` counts cache
reads, `cache_write_tokens` counts writes, and `quadratic_tool_waste_tokens`
counts tokens spent resending tool results.

### Web UI

Run pages work without rebuilding an existing database. Overview flags older
estimates until the affected workflows change or you run the optional
`burndiff materialize --db ~/.burndiff/burndiff.db` to backfill token counts
and upgrade old projections. The command is safe to repeat.

**Overview** (`#overview`) ranks observations by affected runs, then by event
count. Follow a sample to the exact turn or operation. An exit code is not a
root cause. Expand advanced analytics for usage, cache, spend and estimated
savings. **Sessions** (`#runs`) lists searchable runs; a run may contain
multiple sessions. Filter by source, model or period in the sidebar. Clearing
filters also reveals background and single-turn runs. The bundled UI works
with the local server offline, in English or Russian, with light and dark themes.
The screenshots use synthetic data.

![Runs table with source, model, and period filters](docs/runs-dark.png)

**Tools** (`#tools`) uses the sidebar filters. Expand a tool for up to five
examples linked to exact Replay events, without loading previews. Errors count
each failed call once; the denominator includes matched calls and explicit
failures, not calls with an unknown outcome. Results without calls are separate.
Mean, nearest-rank p95 and direct tokens use measured outputs, including orphan
results. Context estimates count those outputs on each selected turn carrying
them (for imports, until compaction). Missing sizes are not zeros. Names outside
the safe list are grouped separately from unnamed tools.

The server precomputes tool profiles in the background on startup and after
ingest, checking for external proxy writes every 30 seconds. `tool_profiles`
stores measurements, filter fields and Replay references, not commands or
outputs. Pending runs and filters that cut a session short may still require
archive reads. Initial processing can take time on large databases.

**Context** (`#context`) starts at the last Replay selection when available.
Choose a run, range and turn, then follow a block back to Replay. This view
includes all runs, independent of sidebar filters. **Compare** (`#compare`)
keeps run/version comparisons alongside **Cohorts** (`#cohorts`). Deliveries
and delivery verification appear with saved task snapshots. `#outcomes`,
`#outcomes?task=ID` and `#profiler` still open directly. **Retry read** repeats
only the failed dashboard GET, never a command or model request.

**Evidence for an external agent.** In Replay, expand a turn or select an
operation and use the JSON download. The file stays local until you share it.
Schema v1 includes `burndiff_version`, `scope` (canonical local run, session,
turn and target IDs), `provenance` (source, paired copy and usage origin),
`turn`, `operations`, `coverage`, `assumptions` and `omissions`. A turn includes
its first 30 operations at most; an operation includes only itself. Coverage
counts recorded operations, included, sized and omitted entries. Turn totals
cover the whole turn, not the selection; truncated totals are `null`. Block
sizes can be estimates. Only fixed event and tool names are allowed; no
messages, output, arguments, paths, session names, provider IDs, model names
or configuration are exported, even with a preview open. Review local IDs
and metrics before sharing. No external service or built-in model is called.

In **Session Replay**, expand a turn and open **Context X-Ray** without loading
the full trace. Compare input and block changes with the previous recorded turn
of the same session. Expand a category to see first and last appearances and
link to the block's first Replay operation in that interval. Repeats count
tokens sent after the first appearance across the whole interval, not new calls.
Archived requests show captured blocks, not hidden server history. Imports are
reconstructed until the next compaction. Matches without IDs are estimates.
Missing schemas say nothing about tool use. Unattributed input is the remainder
after sized blocks; a dash means unknown, not zero. Cache loss compares previous
reads plus writes with current reads. A changed section alone cannot prove loss.
The optional cap simulates block sizes on this turn, not billing or response quality.
Recorded compactions start new intervals.
System/developer roles, explicit instruction headers and recognized file reads
such as `SKILL.md` are clues, not proof that a skill ran. Missing history,
unrecorded compactions and tokenizer differences can leave unattributed input
or estimates above reported usage. This is not an exact prompt or a measure of waste.

In **What-if**, set a token cap per successful tool result or remove duplicate
reads. Reset restores the baseline. Deduplication requires matching paths,
tools, arguments and recorded content, with the original still live throughout
the repeat. Redacted content and uncertain batch fragments are not proof.
Each turn applies the reduction once, proportionally to regular and cached
input, until expiry or compaction. Cache writes, output and price tiers stay
fixed. Missing prices remain unknown. This local estimate never reruns a model,
changes a recording or guarantees the same answer.

With saved task snapshots, when a rule affects a result, open **Verify against deliveries** and select a
follow-up revision. [Offline example and report criteria](docs/outcomes.md#verification)
show how to export the projection and measured outcomes without trace content.

**Session Replay** opens first. Turns are ordered by recorded time across
sessions, then by session and turn index for ties or missing dates (undated
turns come last). Generated names fall back to source and run number. Each
row shows a short sequence of recorded events; expand it for the operation
list. Archived prompts are decoded only for the selected turn and its
preceding context. Exit codes and HTTP status are evidence, not a diagnosis.
Only recorded durations and known costs are shown.

Links such as `#runs/1/op:42:3` open the matching page directly, without
loading transcript previews. Use **Show content** to request a single
redacted preview (up to 16 KiB). Use `↑`/`↓` to move between entries and
`Esc` to close the preview or collapse the turn. Choose **Open full trace**
for Waterfall, Flamegraph, and Findings. The Waterfall
groups turns and tool operations by stage and session. Select a row to inspect
token and cost breakdowns, block metadata, or available cache diffs.
With focus in the Waterfall, use `↑` and `↓` to navigate, `E` to expand all,
`W` to collapse all, and `Esc` to close the Inspector.

Same-path reads are observations, not savings. Only matching live content,
tool and recorded arguments in one uncompacted context count as exact repeats.
For a streak of calls A, B, A, only the last A repeats arguments. A single
result of at least 2,000 tokens and a cumulative share above 15% of session
block tokens are independent signals. Savings from clipping to 500 tokens
are estimates; overlapping estimates for the same block are not added twice.
Run `python tests/evidence_bench.py` to time the first and five repeated
local ASGI reads on a synthetic 3,200-turn run, excluding fixture setup.

![Waterfall with grouped trace rows and the Inspector showing a cache bust](docs/waterfall-dark.png)

Compare shows absolute B−A and relative-to-A deltas. An unknown value or zero
baseline yields `—` in the relevant relative delta. Group comparisons let you
switch between median and p90 in the table. The side-by-side flamegraphs use a
common scale and show summed totals for groups. The total cost in the summary
includes output.

![Compare showing baseline and candidate workflow groups with token and cost deltas](docs/compare-dark.png)

**Compare → Cohorts** (`#cohorts`) selects A and B independently, including
background runs. Each side filters individual turns by inclusive UTC dates,
source, model, project and configuration. Means divide selected totals by
distinct recorded sessions with matching turns, not by runs or days. A confirmed
proxy/Codex pair matches either source but counts once, using the proxy session
and usage. The groups may overlap. Missing filter data, mismatches and truncated
usage are excluded separately; estimates are flagged. Known cost covers only
priced turns. Cost per session and its delta require full coverage. Small
samples (under five sessions), mixed sources and models limit interpretation.

Expand a Replay turn to inspect its **Configuration snapshot**. New captures
store only optional fields in existing turn metadata, without scanning Git,
opening project files or backfilling history. `repo-` fingerprints the recorded
remote; `cwd-` identifies only the recorded directory, not a verified repository.
Configuration IDs combine available client version, Git revision, observed model
and effort, and fingerprints of recorded instructions, skills and tool declarations.
Project is a separate filter. The 24-hex SHA-256 prefixes are local comparison
keys, not proof of identical environments. A dash means not recorded. Existing
model and effort observations remain usable without a schema migration.

### Read-only Web API

The API schema is available at `/openapi.json`. All routes below use `GET`.

| Route | Result |
| --- | --- |
| `/api/meta` | Available sources, models and visible runs; `has_outcomes: true` when task snapshots exist |
| `/api/tools?source=codex&period=7d&hide_noise=true` | Tool statistics and bounded Replay examples. Also accepts `model`. |
| `/api/overview` | Token and cost totals, trend, run rankings, and estimated savings |
| `/api/runs` | Runs with canonical IDs |
| `/api/runs/{run_id}` | Run metrics, stages, budget, flamegraph, findings, and sessions |
| `/api/runs/{run_id}/summary` | Canonical turn count, total tokens, cost and sources; no block analysis |
| `/api/runs/{run_id}/evidence/export?target=op:42:0` | JSON attachment, one operation (zero-based) or `target=turn:42` for up to 30. Target required. No preview mode. |
| `/api/runs/{run_id}/evidence` | `offset` and `limit` (default 30, max 100). `target=turn:ID` opens a turn with `op_offset`; `target=op:ID:N` locates both pages. Operation indices start at zero. `preview=true` requires an operation target and returns content only for that operation. |
| `/api/runs/{run_id}/context?turn_id=42` | Selected turn, previous turn, compactions, cache evidence and block lifetimes without content (global turn ID) |
| `/api/runs/{run_id}/trace` | Task, stage, session, turn, and operation tree |
| `/api/runs/{run_id}/flamegraph?stage=plan&metric=quadratic_tokens` | Flamegraph with the requested node `value`. Omit `stage` for the whole run. Metrics are `quadratic_tokens`, `direct_tokens`, and `cost_usd`. |
| `/api/runs/{run_id}/findings` | Four detectors' findings |
| `/api/runs/{run_id}/timeline` | Calls ordered by stage (`plan`, `dev`, `review`, then other stages alphabetically), session ID, and local index |
| `/api/sessions/{session_id}/timeline` | Calls for one session in local turn order |
| `/api/turns/{turn_id}/cache-diff` | Turn details and available prefix diff, keyed by global turn ID |
| `/api/turns/{turn_id}/detail` | Turn metrics and sanitized block previews |
| `/api/compare?a=v1&b=v2&flow=kandev-mvp` | Comparison by version or run ID |
| `/api/cohorts?a_to=2026-03-06&b_from=2026-03-07` | Each `a_` / `b_` prefix accepts `from`, `to`, `source`, `model`, `project`, `config`. `facets` lists up to 100 frequent values per field; totals are not capped. Replay `turns[].snapshot` provides full filter IDs. |

In the run summary, `budget_breakdown` divides tokens among cache reads, other
input, output, and recomputed input from confirmed cache busts. The budget caps
recomputed tokens at the current turn's input minus cache reads. CLI diagnostics
and `cache-diff` report the original loss relative to the previous cache.
`culprits` ranks blocks by quadratic tokens and lists triggered detectors in
`tags`. `waste_summary` counts savings for each block once. The flamegraph's
`cost_usd` metric attributes input cost.

The Codex code-mode parser reads literal tool calls inside `exec` statically.
Recognized operations appear in the Waterfall, flamegraph, and findings. When
no supported call can be identified, the parser keeps the batch as one
operation. The batch's code and text output tokens are distributed across its
operations. Image payloads use a size-based estimate of 256 to 1,600 tokens
per image.

## Local pricing

Built-in rates are in USD per million tokens. Estimated rates for Neon,
Hydrogen, and Argon use Gemini 3.1 Pro pricing. Sol, Astra, and Terra use
GPT-5.2 pricing. Set `BURNDIFF_PRICING_PATH` to a JSON or TOML catalog. Without
this setting, burndiff reads `~/.burndiff/pricing.json` and uses
`~/.burndiff/pricing.toml` when the JSON file is absent. Both formats use
`models` and `aliases` mappings.

```toml
[models."local-model"]
input = 2.0
cached_read = 0.2
cache_write_5m = 2.0
cache_write_1h = 2.0
output = 12.0

[aliases]
my-model = "local-model"
```

Omitted cache-write rates use the `input` rate. Changes apply on the next
operation. A local override takes precedence over recorded costs, and older
records without a cost can be priced from available rates. An unavailable or
invalid selected catalog leaves the built-in rates in effect, including zero
rates for `Qwen*`, `RedHatAI/*`, `*-nvfp4`, `*-oq4*`, `ollama/*`, `vllm/*`,
and `local/*`.

Run metrics and `waste_summary` sum the known `cost_usd`, report
`unpriced_turns`, and set `cost_partial` when the total combines priced and
unpriced turns. For `waste_summary`, the count covers turns carrying blocks
with estimated savings. If none of the relevant turns can be priced,
`cost_usd` is null. An empty total is zero.

## Build and test

```sh
uv sync --locked --python 3.12
uv run --locked ruff check
uv run --locked pytest
pnpm --dir ui install --frozen-lockfile
pnpm --dir ui typecheck
pnpm --dir ui test
pnpm --dir ui build
uv build --python 3.12
```

Use Node.js 24 and pnpm 10.33.2. Vite builds into `src/burndiff/web/static/`.
Build the UI before running `uv build` so the bundle is included in both the
wheel and the sdist. GitHub Actions publishes the bundle as `frontend-static`
and the distributions as `python-distributions`.
