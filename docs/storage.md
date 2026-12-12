# Storage and rollback

In personal mode open **Storage** in the sidebar. The dashboard and CLI share one policy. Always pass the intended database explicitly: personal mode uses `~/.burndiff/local/history.db`, not the default proxy DB. Use only a disposable synthetic database for rehearsal. Never delete or edit the original JSONL files.

```sh
DB="$PWD/synthetic.db"
burndiff --db "$DB" demo --no-ui
burndiff --db "$DB" storage stats
burndiff --db "$DB" storage analyze
burndiff --db "$DB" storage optimize --dry-run
burndiff --db "$DB" storage optimize
burndiff --db "$DB" storage archive --run 1 --dry-run
burndiff --db "$DB" storage archive --run 1
burndiff --db "$DB" storage restore --run 1
burndiff --db "$DB" storage pin --run 1
burndiff --db "$DB" storage unpin --run 1
burndiff --db "$DB" storage cleanup --dry-run
burndiff --db "$DB" storage gc --dry-run
```

Use a new empty directory. `analyze` refreshes the same snapshot as `stats`. `cleanup` and `gc` only preview unless passed `--confirm TOKEN` from the respective current preview. Check run IDs before confirming. `cleanup` removes full text and previews from eligible local watch blocks, not usage, costs, workflow identities or finding inputs such as paths, counts and hashes. Trace and Context X-Ray lose content evidence. Replay watermarks prevent immediate refill. The legacy whole-run prune endpoint remains separate. Neither cleanup nor GC returns pages to the OS automatically. `disk` includes DB, WAL and SHM, not backups; `used` excludes free pages. `reusable` counts free pages and `reclaimable` counts orphan payload bytes, not a promise of disk savings. GC traces live manifests under the SQLite writer lock, including archived and pinned roots. Standalone request writes have a one-hour lease until linked; proxy ingest is atomic.

Breakdowns count stored payload and preview bytes, not indexes or row overhead. Shared data is assigned once to its first owner; project uses recorded project or flow, otherwise `—`. Daily/weekly estimates use UTC event dates, not filesystem changes. The 30-day range extrapolates the lowest and highest of seven days, including empty days. Compression compares unique raw bytes to stored payload; dedup compares logical bytes to unique raw bytes. Binary images affect these ratios. Click a thumbnail to decode it locally; no persistent derivative is written.

## Policy and tiers

```sh
burndiff --db "$DB" storage configure --policy '{"mode":"full","warm_days":14,"cold_days":60,"retention_days":90,"limit_mib":1024}' --dry-run
```

Omit `--dry-run` to save. Restart a running local watcher after CLI configuration. Zero disables each threshold. Hot is normal ingestion, warm attempts stronger compression, cold is a protected in-database archive. The watcher processes at most one eligible run per scan (128 turns, 512 blocks, 4 MiB raw); use manual archive for larger runs or external ranges. Restore returns to ordinary compression and excludes automatic re-archiving. Pin prevents pruning until unpinned; shared content remains readable. Archive and pin materialize local ranges in the running local app and fail if unavailable. No archive is an independent backup.

`zero_copy:true` is opt-in for Full personal watch only. Matching scrubbed string blocks (≥256 characters in lines ≤8 MiB) use a registered local JSONL identity, range and checksum; otherwise storage falls back to normal. Full previews remain. Reads reapply redaction and verify the block hash. Source replacement, missing files or changed referenced lines make detail unavailable, not metrics. Paths never come from remote payloads. Proxy and remote captures remain self-contained. `image_metadata:true` is **lossy** for future proxy requests: recognized inline images become size/hash labels, so originals and exact image diffs cannot be recovered. Set it for the actual proxy database. Local transcript parsers already summarize vision blocks.

## Migration drill

New proxy databases use independent compressed recipes. Opening an existing database does not convert it. Stop clients before a planned migration: reads can continue in WAL mode but writers may time out. Dry-run checks candidates and space (three DB sizes free for backup and journal). `optimize` takes a write lock, verifies integrity and foreign keys, creates a private SQLite backup beside the DB, verifies it and checks reconstructed bytes before committing. Keep its returned filename. Interruption rolls back uncommitted changes; reopen and rerun the preview. Do not mix old clients with the new format.

To roll back on the disposable copy, stop all clients and restore the verified backup to a **new** filename, never over a database with live sidecars:

```sh
python - "$BACKUP" <<'PY'
import sqlite3, sys
from pathlib import Path
source = sqlite3.connect(Path(sys.argv[1]).resolve().as_uri()+'?mode=ro', uri=True)
Path('rollback.db').touch(mode=0o600, exist_ok=False)
target = sqlite3.connect('rollback.db')
source.backup(target)
print(target.execute('PRAGMA integrity_check').fetchall(), target.execute('PRAGMA foreign_key_check').fetchall())
target.close()
source.close()
PY
burndiff --db rollback.db storage stats
```

Set `BACKUP` to the recorded path first. Require `ok`, no foreign key rows and matching reports before switching clients. Retain the previous file and sidecars separately; rollback excludes later writes. If filesystem space is required, use SQLite `VACUUM INTO` on an offline disposable copy with sufficient temporary space and validate the new file before switching. Never infer actual disk return from free pages.

## Reproducible measurements

Run `python tests/storage_bench.py legacy`, then `refs`, then `delta` in separate processes. Append `unique` for the control. Linux, Python 3.12, 96 synthetic chat turns, 2,352 occurrences of 96 messages, branch, edited prefix and compaction. Includes the last request block, indexes and sidecars after WAL checkpoint. One local sample, not a guarantee:

| Workload | Bytes | Turns/s | Random read ms | Analysis ms | Peak RSS KiB |
|---|---:|---:|---:|---:|---:|
| Repeated legacy | 2912256 | 563.2 | 0.053 | 35.37 | 40208 |
| Repeated refs | 385024 | 544.9 | 0.154 | 46.49 | 37432 |
| Unique legacy | 475136 | 2280.2 | 0.007 | 4.57 | 36548 |
| Unique refs | 380928 | 2031.5 | 0.048 | 9.99 | 36816 |

Repeated storage fell 86.8%; unique turns still share their last block with the request. The benchmark-only delta prototype (checkpoint every eight turns) used 380928 bytes but reads took 0.311 ms: only 1.1% smaller than independent references and twice as slow. No delta chains ship. Rates exclude network traffic; read time includes JSON parsing. Run `pytest -q tests/test_storage.py` for regression, interruption, rollback and report comparisons.
