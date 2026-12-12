# Desktop candidate builds

Build natively on each target, from a clean checkout. The manual-only
`desktop.yml` matrix targets Windows x64 (ZIP), macOS arm64 and x64, Linux
glibc x64 and arm64 (tar.gz). It does not publish releases or use signing
credentials. Runner availability, OS trust policies and native dependencies must
be checked before distribution. Windows ARM, 32-bit and musl are not targeted.
Only Linux x64 (Debian 12) has been exercised locally; all other targets and the
workflow itself are unverified. No minimum OS version has been certified.

Build host only: Node 24, pnpm from `ui/package.json`, uv, CPython 3.12 and
native packaging tools (binutils on Linux). From the repository root:

```sh
pnpm --dir ui install --frozen-lockfile
pnpm --dir ui build
uv sync --locked --python 3.12
uv pip install pyinstaller==6.22.3
uv run --no-sync python desktop/build.py
```

The build fetches cl100k_base once and verifies the pinned SHA-256 before
bundling it with the interpreter, native modules, local prices and Vite assets.
The build creates `dist/burndiff-<os>-<arch>.*` and a SHA-256 sidecar. Smoke runs
automatically; repeat with `uv run --no-sync python desktop/smoke.py <archive>`
only on a trusted local build. It extracts into a temporary home, clears PATH,
points HTTP proxies at a closed loopback port, checks HTML and assets, consents to
an empty synthetic source, stops and restarts, then removes JS in the temporary
copy and requires a diagnostic. This is not OS-level network isolation. Before
distribution repeat disconnected on clean native machines, including browser
opening, Ctrl+C and removal. Do not bypass security prompts.

Local personal mode uses one watcher, 16-turn batches with a 50 ms yield,
10 seconds between scans, cursor checkpoints and at most 16 cached readers.
Run details and cleanup previews are requested on demand. A size pause may
require more than one cleanup or a larger limit. Back up while stopped; changing
mode cannot recover previously omitted content. Pruning is logical deletion,
not forensic erasure. Restoring a pre-cleanup backup also restores old cursors.
