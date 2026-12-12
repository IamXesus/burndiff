# Burndiff for bb — experimental local adapter

## Install deliberately

Review the source first. A bb frontend plugin acts with your signed-in authority;
there is **no narrower per-plugin SDK permission**. This adapter enforces its
own boundary. Its required server factory is empty. No host entry, skills,
background subscriptions, filesystem reads, ingest endpoint or credentials.

Use a trusted local checkout, Node 24, npm and an existing bb CLI. From the
repository root, in a disposable copy if testing:

```sh
cd plugins/burndiff
npm install --include=dev --ignore-scripts
npm run typecheck
npm test
bb plugin types --check
bb plugin build
bb plugin install .
```

Stop on a version mismatch; do not bypass the install prompt. Path installs
can keep reading this directory. Disable or remove Burndiff in bb's plugin
settings before deleting it. Installing dependencies and building may require
network access. Nothing here publishes a package or opts the repository into
Marketplace discovery.

## Use and reconnect

1. Choose **Analyze this thread**. Only this action requests the latest two
   kinds of usage snapshot for that thread. Where bb offers bulk actions,
   select exactly two distinct threads for **Compare two threads**. Results
   are labeled by bb ID, not inferred from the active tab. Compare reported
   currencies as shown; the adapter never adds snapshots or converts prices.
2. To investigate a cause, independently [import a supported local JSONL](../../README.md#import-transcripts)
   with `burndiff import /path/to/authorized.jsonl` and note the run ID.
   Start `burndiff ui --host 127.0.0.1 --port 8788` against the same database.
   Only use files you are authorized to keep locally. No remote path is read.
3. Enter that numeric **local** ID and choose **Open local profiler** to open
   `#runs/<id>`, or leave it blank for `#runs`. Verify the run before using
   Problems and context diagnostics to jump to a turn or operation. For two
   imports, open **Compare** and pick the baseline and candidate yourself.
   Pricing coverage, findings and operation links come from the normal
   Burndiff engine, not a second implementation in bb.
4. The link opens on the **client device**, not the agent machine. No bb ID,
   usage, transcript or token goes in the URL. `openUrl` reports handling,
   not reachability. If unavailable, restart the trusted local UI and retry;
   for another port use its printed address manually. If bb disconnects,
   reconnect and choose the action again. There is no polling or saved pairing.

## Contract and limits

Checked 2026-12-11 against the [plugin guide](https://getbb.app/plugin-guide),
[Marketplace](https://getbb.app/marketplace), [authoring references](https://github.com/get-bb/bb/tree/fa3e6bc560ad06e2f02e68b5a1e45b2ac0816f07/plugins/bb-guide/skills/bb-plugin-authoring/references)
and the published `@get-bb/plugin-sdk` 0.6.255 app declarations. The manifest
targets SDK `>=0.6.255 <0.7.0`, not a certified desktop release. Upstream
source declared SDK 0.6.262, not available in the registry checked. Thread
actions and bulk selection are experimental; a host without bulk support
can still compare manually in the profiler.

`experimental_threadAction` supplies `thread.id`. For each selected ID,
`sdk.threads.events.list` reads only `thread/tokenUsage/updated` and
`thread/contextWindowUsage/updated`, newest first, one row each. A changed
`providerThreadId` discards the older side. The cumulative provider counter is
not context occupancy; the latter can fall after compaction. The 90% reminder
is a heuristic, not bb's compaction threshold. A missing cost or window is
unknown, not zero. Snapshots can differ in age and omit earlier sessions.

The SDK can expose timeline and tool events, but these may contain private
content. Neither a usage sequence nor a bb thread ID identifies a Burndiff
run, turn or operation. The adapter does not request those payloads or guess
a mapping. The optional local run ID is user-supplied, not verified by bb.

**Validation:** Node tests use synthetic SDK rows. Chromium checks used a
mock registration and navigation host with Sonner, not bb. Before release,
verify installation, selection menus, focus return, a disconnected provider,
local link handling and removal in a disposable real bb profile. No real bb
session, Marketplace listing or end-to-end remote agent was validated.
