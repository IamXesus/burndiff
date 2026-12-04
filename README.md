# burndiff

[Русская версия](README.ru.md)

`burndiff` profiles token usage in local agent runs. Import JSONL transcripts or
capture model calls through an HTTP proxy, then use the CLI and web profiler to
find repeated work, investigate cache busts, and compare workflow versions.
Runs are stored in a local SQLite database. Imports, reports, and the demo work
offline.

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
http://127.0.0.1:8788, then open a run from Runs or select both versions in
Compare. Use `demo --no-open` to start the server without opening a browser, or
`demo --no-ui` to seed the database without starting the server. Run
`burndiff ui` to browse existing runs. Both commands accept `--host`, `--port`,
and `--db`. Reload the page after importing or capturing a run.

![Overview with token usage, cache hits, cost, cache busts, and run rankings](docs/overview-dark.png)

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

For an existing database, run `burndiff materialize --db ~/.burndiff/burndiff.db`
before opening the updated dashboard. This fills in historical block token
counts and builds the SQLite summaries. New captures refresh the summaries
incrementally. It is safe to repeat the command.

Overview shows usage, spend, cache hits, and estimated savings. Runs lists
task and thread histories with search and sorting. Filter by source, model,
or time period in the sidebar. The UI offers English and Russian plus dark
and light themes. The screenshots use synthetic data.

![Runs table with source, model, and period filters](docs/runs-dark.png)

Open a run to see its Waterfall, Flamegraph, and Findings views. The Waterfall
groups turns and tool operations by stage and session. Select a row to inspect
token and cost breakdowns, sanitized previews, or available cache diffs.
With focus in the Waterfall, use `↑` and `↓` to navigate, `E` to expand all,
`W` to collapse all, and `Esc` to close the Inspector.

![Waterfall with grouped trace rows and the Inspector showing a cache bust](docs/waterfall-dark.png)

Compare shows absolute B−A and relative-to-A deltas. An unknown value or zero
baseline yields `—` in the relevant relative delta. Group comparisons let you
switch between median and p90 in the table. The side-by-side flamegraphs use a
common scale and show summed totals for groups. The total cost in the summary
includes output.

![Compare showing baseline and candidate workflow groups with token and cost deltas](docs/compare-dark.png)

### Read-only Web API

The API schema is available at `/openapi.json`. All routes below use `GET`.

| Route | Result |
| --- | --- |
| `/api/meta` | Available sources and models, and whether the database contains visible runs |
| `/api/overview` | Token and cost totals, trend, run rankings, and estimated savings |
| `/api/runs` | Runs with canonical IDs |
| `/api/runs/{run_id}` | Run metrics, stages, budget, flamegraph, findings, and sessions |
| `/api/runs/{run_id}/trace` | Task, stage, session, turn, and operation tree |
| `/api/runs/{run_id}/flamegraph?stage=plan&metric=quadratic_tokens` | Flamegraph with the requested node `value`. Omit `stage` for the whole run. Metrics are `quadratic_tokens`, `direct_tokens`, and `cost_usd`. |
| `/api/runs/{run_id}/findings` | Four detectors' findings |
| `/api/runs/{run_id}/timeline` | Calls ordered by stage (`plan`, `dev`, `review`, then other stages alphabetically), session ID, and local index |
| `/api/sessions/{session_id}/timeline` | Calls for one session in local turn order |
| `/api/turns/{turn_id}/cache-diff` | Turn details and available prefix diff, keyed by global turn ID |
| `/api/turns/{turn_id}/detail` | Turn metrics and sanitized block previews |
| `/api/compare?a=v1&b=v2&flow=kandev-mvp` | Comparison by version or run ID |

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
