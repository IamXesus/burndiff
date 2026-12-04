"""Reclassify archived proxy captures and atomically apply their new placement."""

import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory

from burndiff.analysis.cache_diff import lineage_hashes
from burndiff.analysis.pricing import PricingCatalog, load_pricing, turn_usage
from burndiff.proxy.ingest import place_turn
from burndiff.proxy.providers import json_object
from burndiff.proxy.tagger import DEFAULT_TAGS

from .classify import classify_proxy_request, digest
from .db import connect
from .models import Session, Turn
from .repo import Repository

_CACHE_FIELDS = (
    "cache_bust_confirmed",
    "cache_bust_reason",
    "cache_bust_jsonpath",
    "cache_bust_diff",
    "cache_bust_wasted_tokens",
    "cache_bust_cost_usd",
)
_UPDATED_FIELDS = ("turn_index", "is_compaction", "meta_json", *_CACHE_FIELDS)
_OFFSET = 1_000_000_000
_SOURCE_ROWS = """
    SELECT t.*, r.source_key AS run_key, r.label AS run_label, r.meta_json AS run_meta,
           r.created_at AS run_created_at, s.source_session_id, s.is_sidechain, s.started_at
    FROM turns AS t JOIN sessions AS s ON s.id = t.session_id
    JOIN runs AS r ON r.id = s.run_id
    WHERE r.source = 'proxy' AND t.id > ? AND t.id <= ? ORDER BY t.id
"""


@dataclass
class ReindexSummary:
    scanned: int = 0
    without_requests: int = 0
    tail: int = 0
    changed: int = 0
    removed_sessions: int = 0
    removed_runs: int = 0


def _request(repo: Repository, blob_id: int | None) -> dict | None:
    return json_object(repo.read_blob(blob_id)) if blob_id is not None else None


def _replay(
    source: Repository,
    plan: Repository,
    after: int,
    through: int,
    summary: ReindexSummary,
    catalog: PricingCatalog,
) -> None:
    def previous_request(row: sqlite3.Row) -> dict | None:
        blob_id = source.conn.execute(
            "SELECT req_blob_id FROM turns WHERE id = ?", (row["id"],)
        ).fetchone()[0]
        return _request(source, blob_id)

    with plan.conn:
        plan.conn.execute("BEGIN")
        for row in source.conn.execute(_SOURCE_ROWS, (after, through)):
            summary.scanned += 1
            if after:
                summary.tail += 1
            meta = json.loads(row["meta_json"] or "{}")
            request = _request(source, row["req_blob_id"])
            turn = Turn(
                Session(
                    row["source_session_id"],
                    bool(row["is_sidechain"]),
                    row["started_at"],
                ),
                0,
                row["provider"],
                source_turn_id=row["source_turn_id"],
                timestamp=row["timestamp"],
                model=row["model"],
                usage=turn_usage(row),
                meta=meta,
                cost_usd=row["cost_usd"],
            )
            if request is None:
                summary.without_requests += 1
                turn.meta = meta if row["meta_json"] is not None else None
                turn.is_compaction = bool(row["is_compaction"])
                for field in _CACHE_FIELDS:
                    setattr(turn, field, row[field])
                run_id = plan.upsert_run(
                    "proxy",
                    row["run_key"],
                    row["run_label"],
                    meta=json.loads(row["run_meta"]) if row["run_meta"] else None,
                )["id"]
                session_id = plan.upsert_session(run_id, turn.session)
                turn.turn_index = plan.conn.execute(
                    "SELECT COALESCE(MAX(turn_index) + 1, 0) FROM turns WHERE session_id = ?",
                    (session_id,),
                ).fetchone()[0]
            else:
                tags = meta.get("tags", {})
                explicit_keys = meta.get("explicit_keys")
                if explicit_keys is None:
                    # v0.2 stored resolved tags only. Preserve observable overrides.
                    explicit_keys = sorted(
                        key
                        for key, value in tags.items()
                        if value != DEFAULT_TAGS.get(key)
                    )
                explicit = {key: tags[key] for key in explicit_keys if key in tags}
                classification = classify_proxy_request(
                    row["provider"], {**request, "model": row["model"]}, explicit
                )
                if "session" in explicit and row["source_session_id"].startswith(
                    "tag:"
                ):
                    # Original session hash can still distinguish tags hidden by redaction.
                    classification = replace(
                        classification, session_key=row["source_session_id"]
                    )
                run_key = (
                    row["run_key"]
                    if classification.run_kind == "tagged"
                    else classification.run_key
                )
                meta.pop("previous_turn_id", None)
                meta.pop("lineage_ambiguous", None)
                meta["tags"] = DEFAULT_TAGS | tags
                meta["explicit_keys"] = explicit_keys
                meta["message_lineage_hashes"] = lineage_hashes(
                    row["provider"], request
                )
                meta["input_length"] = classification.input_length
                if row["source_turn_id"] and "response_id_hash" not in meta:
                    meta["response_id_hash"] = digest(row["source_turn_id"])
                turn.session = Session(
                    f"lineage:{row['id']}", started_at=row["timestamp"]
                )
                turn.is_compaction = classification.has_compaction_item
                run_id = place_turn(
                    plan,
                    turn,
                    classification,
                    run_key,
                    request,
                    previous_request,
                    catalog,
                )
                session_id = plan.upsert_session(run_id, turn.session)
            plan.conn.execute(
                "UPDATE runs SET created_at = MIN(created_at, ?) WHERE id = ?",
                (row["run_created_at"], run_id),
            )
            if plan._insert_turn(session_id, turn, turn_id=row["id"]) is None:
                raise RuntimeError("Two proxy turns received the same reindex position")


def _max_turn_id(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COALESCE(MAX(id), 0) FROM turns").fetchone()[0]


def _changed(conn: sqlite3.Connection) -> int:
    differs = " OR ".join(f"t.{name} IS NOT p.{name}" for name in _UPDATED_FIELDS)
    return conn.execute(
        f"""
        SELECT COUNT(*) FROM turns AS t JOIN planned.turns AS p ON p.id = t.id
        JOIN planned.sessions AS ps ON ps.id = p.session_id
        JOIN planned.runs AS pr ON pr.id = ps.run_id
        JOIN sessions AS s ON s.id = t.session_id JOIN runs AS r ON r.id = s.run_id
        WHERE s.source_session_id != ps.source_session_id OR s.is_sidechain != ps.is_sidechain
           OR r.source_key != pr.source_key OR {differs}
        """
    ).fetchone()[0]


def _apply(conn: sqlite3.Connection, summary: ReindexSummary) -> None:
    conn.execute(
        """
        INSERT INTO runs (source, source_key, label, created_at, meta_json)
        SELECT source, source_key, label, created_at, meta_json FROM planned.runs WHERE true
        ON CONFLICT (source, source_key) DO UPDATE SET
            label = CASE WHEN COALESCE(json_extract(excluded.meta_json, '$.label_priority'), 0)
                               >= COALESCE(json_extract(runs.meta_json, '$.label_priority'), 0)
                         THEN excluded.label ELSE runs.label END,
            meta_json = json_patch(COALESCE(runs.meta_json, '{}'), CASE
                WHEN COALESCE(json_extract(excluded.meta_json, '$.label_priority'), 0)
                     >= COALESCE(json_extract(runs.meta_json, '$.label_priority'), 0)
                THEN excluded.meta_json
                ELSE json_remove(excluded.meta_json, '$.label_priority') END)
        WHERE excluded.meta_json IS NOT NULL
        """
    )
    conn.execute(
        """
        INSERT INTO sessions (run_id, source_session_id, is_sidechain, started_at)
        SELECT r.id, ps.source_session_id, ps.is_sidechain, ps.started_at
        FROM planned.sessions AS ps JOIN planned.runs AS pr ON pr.id = ps.run_id
        JOIN runs AS r ON r.source = pr.source AND r.source_key = pr.source_key
        WHERE true ON CONFLICT (run_id, source_session_id, is_sidechain) DO NOTHING
        """
    )
    conn.execute(
        """
        UPDATE blocks SET first_seen_turn = p.turn_index, last_seen_turn = p.turn_index
        FROM planned.turns AS p
        JOIN turns AS t ON t.id = p.id AND t.turn_index != p.turn_index
        WHERE blocks.turn_id = t.id
        """
    )
    conn.execute(
        """
        UPDATE turns SET turn_index = turns.turn_index + ?
        FROM reindexed AS p
        WHERE turns.id = p.id AND
              (turns.turn_index != p.turn_index OR turns.session_id != p.destination)
        """,
        (_OFFSET,),
    )
    fields = ", ".join(f"{name} = p.{name}" for name in _UPDATED_FIELDS)
    differs = " OR ".join(f"turns.{name} IS NOT p.{name}" for name in _UPDATED_FIELDS)
    conn.execute(
        f"""
        UPDATE turns SET session_id = p.destination, {fields}
        FROM reindexed AS p
        WHERE turns.id = p.id AND (turns.session_id != p.destination OR {differs})
        """
    )
    summary.removed_sessions = conn.execute(
        """
        DELETE FROM sessions WHERE run_id IN (SELECT id FROM runs WHERE source = 'proxy')
          AND NOT EXISTS (SELECT 1 FROM turns WHERE session_id = sessions.id)
        """
    ).rowcount
    summary.removed_runs = conn.execute(
        """
        DELETE FROM runs WHERE source = 'proxy'
          AND NOT EXISTS (SELECT 1 FROM sessions WHERE run_id = runs.id)
        """
    ).rowcount


def reindex(db: Path, *, dry_run: bool = False) -> ReindexSummary:
    summary = ReindexSummary()
    catalog = load_pricing()
    with TemporaryDirectory(prefix="burndiff-reindex-") as directory:
        path = Path(directory) / "planned.db"
        with (
            closing(connect(db, read_only=True)) as reader,
            closing(connect(path)) as staging,
        ):
            source, plan = Repository(reader), Repository(staging)
            with reader:
                reader.execute("BEGIN")
                seen = _max_turn_id(reader)
                _replay(source, plan, 0, seen, summary, catalog)
                if dry_run:
                    reader.execute("ATTACH DATABASE ? AS planned", (str(path),))
                    summary.changed = _changed(reader)
                    return summary

            with closing(
                sqlite3.connect(
                    Path(db).expanduser().resolve().as_uri() + "?mode=rw", uri=True
                )
            ) as writer:
                writer.execute("PRAGMA busy_timeout = 5000")
                writer.execute("PRAGMA foreign_keys = ON")
                writer.execute("ATTACH DATABASE ? AS planned", (str(path),))
                writer.execute(
                    """
                    CREATE TEMP VIEW reindexed AS
                    SELECT p.*, s.id AS destination
                    FROM planned.turns AS p JOIN planned.sessions AS ps ON ps.id = p.session_id
                    JOIN planned.runs AS pr ON pr.id = ps.run_id
                    JOIN main.runs AS r ON r.source = pr.source AND r.source_key = pr.source_key
                    JOIN main.sessions AS s ON s.run_id = r.id
                        AND s.source_session_id = ps.source_session_id AND s.is_sidechain = ps.is_sidechain
                    """
                )
                while True:
                    with writer:
                        writer.execute("BEGIN IMMEDIATE")
                        if _max_turn_id(writer) == seen:
                            summary.changed = _changed(writer)
                            _apply(writer, summary)
                            return summary
                    # A writer won the race. Read only the new IDs outside the lock.
                    with reader:
                        reader.execute("BEGIN")
                        newer = _max_turn_id(reader)
                        _replay(source, plan, seen, newer, summary, catalog)
                        seen = newer
