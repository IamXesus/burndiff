"""Canonical SQLite schema and connection settings."""

import sqlite3
from pathlib import Path

SCHEMA = """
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
"""


def connect(path: str | Path, *, read_only: bool = False) -> sqlite3.Connection:
    if read_only:
        # A request owns the connection, but FastAPI may open and close it on
        # different worker threads. WAL readers use the committed snapshot.
        uri = Path(path).expanduser().resolve().as_uri() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
    else:
        if path != ":memory:":
            path = Path(path).expanduser()
            path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("PRAGMA foreign_keys = ON")
        if not read_only:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(SCHEMA)
    except sqlite3.Error:
        conn.close()
        raise
    return conn
