"""Canonical SQLite schema and connection settings."""

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS outcome_snapshots (
    identity TEXT PRIMARY KEY,
    revision INTEGER NOT NULL,
    payload TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,
    source_key TEXT NOT NULL,
    label TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    completed_at TEXT,
    warning_count INTEGER NOT NULL DEFAULT 0,
    meta_json TEXT,
    UNIQUE (source, source_key)
);

CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY,
    run_id INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    source_session_id TEXT NOT NULL,
    is_sidechain INTEGER NOT NULL DEFAULT 0 CHECK (is_sidechain IN (0, 1)),
    started_at TEXT,
    meta_json TEXT,
    UNIQUE (run_id, source_session_id, is_sidechain)
);

CREATE TABLE IF NOT EXISTS blobs (
    id INTEGER PRIMARY KEY,
    sha256 TEXT NOT NULL UNIQUE,
    zstd_payload BLOB NOT NULL,
    uncompressed_bytes INTEGER NOT NULL CHECK (uncompressed_bytes >= 0)
);

CREATE TABLE IF NOT EXISTS turns (
    id INTEGER PRIMARY KEY,
    session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    turn_index INTEGER NOT NULL CHECK (turn_index >= 0),
    source_turn_id TEXT,
    timestamp TEXT,
    provider TEXT,
    model TEXT,
    input_tokens INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL CHECK (output_tokens >= 0),
    cached_read_tokens INTEGER NOT NULL CHECK (cached_read_tokens >= 0),
    cache_write_tokens INTEGER NOT NULL CHECK (cache_write_tokens >= 0),
    usage_source TEXT NOT NULL CHECK (usage_source IN ('provider', 'estimated', 'truncated')),
    cache_bust_confirmed INTEGER NOT NULL DEFAULT 0 CHECK (cache_bust_confirmed IN (0, 1)),
    cache_bust_reason TEXT,
    cache_bust_jsonpath TEXT,
    cache_bust_diff TEXT,
    cache_bust_wasted_tokens INTEGER,
    cache_bust_cost_usd REAL,
    cost_usd REAL,
    is_compaction INTEGER NOT NULL DEFAULT 0 CHECK (is_compaction IN (0, 1)),
    req_blob_id INTEGER REFERENCES blobs(id),
    meta_json TEXT,
    CHECK (input_tokens >= cached_read_tokens + cache_write_tokens),
    UNIQUE (session_id, turn_index)
);

CREATE TABLE IF NOT EXISTS blocks (
    id INTEGER PRIMARY KEY,
    turn_id INTEGER NOT NULL REFERENCES turns(id) ON DELETE CASCADE,
    block_index INTEGER NOT NULL CHECK (block_index >= 0),
    kind TEXT NOT NULL,
    role TEXT,
    content_hash TEXT NOT NULL,
    token_count INTEGER,
    first_seen_turn INTEGER NOT NULL CHECK (first_seen_turn >= 0),
    last_seen_turn INTEGER NOT NULL CHECK (last_seen_turn >= first_seen_turn),
    target_path TEXT,
    tool_name TEXT,
    args_hash TEXT,
    is_error INTEGER NOT NULL DEFAULT 0 CHECK (is_error IN (0, 1)),
    preview_200c TEXT NOT NULL CHECK (length(preview_200c) <= 200),
    blob_id INTEGER REFERENCES blobs(id),
    UNIQUE (turn_id, block_index)
);

CREATE INDEX IF NOT EXISTS ix_turns_req_blob ON turns(req_blob_id);
CREATE INDEX IF NOT EXISTS ix_blocks_blob ON blocks(blob_id);
CREATE INDEX IF NOT EXISTS ix_blocks_content ON blocks(content_hash);

CREATE TABLE IF NOT EXISTS tool_profiles (
    run_id INTEGER PRIMARY KEY REFERENCES runs(id) ON DELETE CASCADE,
    revision INTEGER NOT NULL,
    signature TEXT,
    latest REAL,
    payload BLOB
);
"""

_READ_MODEL_VERSION = 3
_READ_MODEL_SCHEMA = """
CREATE INDEX IF NOT EXISTS ix_turns_timestamp ON turns(timestamp);

CREATE TABLE IF NOT EXISTS read_model_meta (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    dirty_seq INTEGER NOT NULL,
    generation INTEGER NOT NULL
);
INSERT OR IGNORE INTO read_model_meta VALUES (1, 0, 0);

CREATE TABLE IF NOT EXISTS dirty_runs (
    run_id INTEGER PRIMARY KEY,
    dirty_seq INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS workflow_summaries (
    workflow_key INTEGER PRIMARY KEY,
    summary TEXT NOT NULL,
    waste_basis BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS workflow_rollups (
    workflow_key INTEGER NOT NULL REFERENCES workflow_summaries ON DELETE CASCADE,
    hour_utc TEXT NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (workflow_key, hour_utc)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS workflow_run_members (
    run_id INTEGER PRIMARY KEY,
    workflow_key INTEGER NOT NULL REFERENCES workflow_summaries ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_workflow_run_members_key
    ON workflow_run_members(workflow_key);
CREATE TABLE IF NOT EXISTS workflow_filtered_waste (
    selector TEXT NOT NULL,
    workflow_key INTEGER NOT NULL REFERENCES workflow_summaries ON DELETE CASCADE,
    selected_count INTEGER NOT NULL,
    waste_tokens INTEGER NOT NULL,
    pricing_key TEXT NOT NULL,
    costs TEXT NOT NULL,
    basis BLOB NOT NULL,
    PRIMARY KEY (selector, workflow_key)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ix_workflow_filtered_waste_key
    ON workflow_filtered_waste(workflow_key);
"""

_RUN_ID = {
    "runs": "{row}.id",
    "sessions": "{row}.run_id",
    "turns": "(SELECT run_id FROM sessions WHERE id = {row}.session_id)",
    "blocks": """(SELECT s.run_id FROM turns AS t JOIN sessions AS s ON s.id = t.session_id
                 WHERE t.id = {row}.turn_id)""",
}


def _install_read_model(conn: sqlite3.Connection) -> None:
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version < 1:
            conn.execute(
                "ALTER TABLE blocks ADD COLUMN token_count_estimated INTEGER NOT NULL DEFAULT 0"
            )
            for statement in _READ_MODEL_SCHEMA.split(";"):
                if statement.strip():
                    conn.execute(statement)
            for table, expression in _RUN_ID.items():
                changed = " OR ".join(
                    f"OLD.{name} IS NOT NEW.{name}"
                    for _, name, *_ in conn.execute(f"PRAGMA table_info({table})")
                )
                for event, rows in (
                    ("INSERT", ("NEW",)),
                    ("UPDATE", ("OLD", "NEW")),
                    ("DELETE", ("OLD",)),
                ):
                    run_ids = " UNION ".join(
                        f"SELECT {expression.format(row=row)} AS run_id" for row in rows
                    )
                    when = f"WHEN {changed}" if event == "UPDATE" else ""
                    conn.execute(f"""
                        CREATE TRIGGER IF NOT EXISTS dirty_{table}_{event.lower()}
                        AFTER {event} ON {table} {when} BEGIN
                            UPDATE read_model_meta SET dirty_seq = dirty_seq + 1 WHERE id = 1;
                            INSERT INTO dirty_runs (run_id, dirty_seq)
                            SELECT candidates.run_id, m.dirty_seq
                            FROM ({run_ids}) AS candidates CROSS JOIN read_model_meta AS m
                            WHERE candidates.run_id IS NOT NULL AND m.id = 1
                            ON CONFLICT (run_id) DO UPDATE SET dirty_seq = excluded.dirty_seq;
                        END
                    """)
        if version < 2:
            conn.execute("INSERT OR IGNORE INTO dirty_runs SELECT id, 0 FROM runs")
        if version < 3:
            for event in ("INSERT", "UPDATE"):
                conn.execute(f"""
                    CREATE TRIGGER IF NOT EXISTS tool_revision_{event.lower()}
                    AFTER {event} ON dirty_runs BEGIN
                        INSERT INTO tool_profiles(run_id, revision)
                        SELECT id, NEW.dirty_seq FROM runs WHERE id = NEW.run_id
                        ON CONFLICT(run_id) DO UPDATE SET revision = excluded.revision,
                            signature = NULL, latest = NULL, payload = NULL;
                    END
                """)
        if version < _READ_MODEL_VERSION:
            conn.execute(f"PRAGMA user_version = {_READ_MODEL_VERSION}")
    except BaseException:
        conn.rollback()
        raise
    conn.commit()


def connect(
    path: str | Path, *, read_only: bool = False, must_exist: bool = False, initialize: bool = True
) -> sqlite3.Connection:
    if read_only or must_exist:
        # A request owns the connection, but FastAPI may open and close it on
        # different worker threads. WAL readers use the committed snapshot.
        mode = "ro" if read_only else "rw"
        uri = Path(path).expanduser().resolve().as_uri() + f"?mode={mode}"
        conn = sqlite3.connect(uri, uri=True, check_same_thread=not read_only)
    else:
        if path != ":memory:":
            path = Path(path).expanduser()
            path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("PRAGMA foreign_keys = ON")
        if not read_only and initialize:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
            conn.executescript(SCHEMA)
            if conn.execute("PRAGMA user_version").fetchone()[0] < _READ_MODEL_VERSION:
                _install_read_model(conn)
    except sqlite3.Error:
        conn.close()
        raise
    return conn
