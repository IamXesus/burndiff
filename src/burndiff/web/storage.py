"""Storage policy for consented local history only."""

from contextlib import closing
from pathlib import Path
from threading import RLock
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field, model_validator

from burndiff.ir import maintenance
from burndiff.ir.classify import digest
from burndiff.ir.db import connect
from burndiff.ir.repo import Repository, _identity_key


class Policy(BaseModel):
    image_metadata: bool = False
    zero_copy: bool = False
    warm_days: int = Field(default=0, ge=0, le=3650, strict=True)
    cold_days: int = Field(default=0, ge=0, le=3650, strict=True)
    mode: Literal["light", "balanced", "full"] = "balanced"
    retention_days: int = Field(default=90, ge=0, le=3650, strict=True)
    limit_mib: int = Field(default=1024, ge=0, le=1048576, strict=True)

    @model_validator(mode="after")
    def tier_order(self):
        if self.cold_days and self.warm_days >= self.cold_days:
            raise ValueError("Cold threshold must follow warm")
        return self


class Action(BaseModel):
    action: Literal[
        "stats",
        "analyze",
        "optimize",
        "archive",
        "restore",
        "pin",
        "unpin",
        "cleanup",
        "gc",
    ]
    run: int | None = Field(default=None, gt=0)
    dry_run: bool = True
    confirm: str | None = None


class Confirmation(BaseModel):
    token: str
    confirm: Literal["DELETE"]


class StorageFull(Exception):
    pass


def used_bytes(conn):
    return conn.execute("""
        SELECT (page_count - freelist_count) * page_size
        FROM pragma_page_count, pragma_freelist_count, pragma_page_size
    """).fetchone()[0]


class Storage:
    def __init__(self, db: Path):
        self.db = db
        self.path = (
            db.with_name("storage.json")
            if db.name == "history.db"
            else db.with_name(db.name + ".storage.json")
        )
        self.lock = RLock()
        self.policy = Policy()
        if self.path.exists():
            self.policy = Policy.model_validate_json(self.path.read_bytes())
        elif db.exists() or db.with_name("consent.json").exists():
            self.policy = Policy(mode="full", retention_days=0, limit_mib=0)

    def initialize(self):
        with closing(connect(self.db)) as conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS local_pruned (
                source TEXT, source_key TEXT, session TEXT, side INTEGER, high INTEGER,
                PRIMARY KEY(source,source_key,session,side)) WITHOUT ROWID""")
        if not self.path.exists():
            self.save(self.policy)

    def save(self, policy: Policy):
        with self.lock:
            temp = self.path.with_suffix(".tmp")
            temp.write_text(policy.model_dump_json(), encoding="utf-8")
            temp.replace(self.path)
            self.policy = policy

    def paused(self, conn):
        return bool(
            self.policy.limit_mib and used_bytes(conn) >= self.policy.limit_mib * 2**20
        )

    def ingest(self, conn, batch, refs=None):
        with self.lock:
            if self.paused(conn):
                raise StorageFull
            row = conn.execute(
                "SELECT high FROM local_pruned WHERE source=? AND source_key=? AND session=? AND side=?",
                (
                    batch.source,
                    "watch:" + digest(batch.source_key),
                    digest(_identity_key(batch.session.source_session_id)),
                    batch.session.is_sidechain,
                ),
            ).fetchone()
            if row:
                turns = [turn for turn in batch.turns if turn.turn_index > row[0]]
                if not turns:
                    last = batch.turns[-1]
                    return {
                        "run_id": 0,
                        "accepted_turns": 0,
                        "max_turn_index": last.turn_index,
                        "last_turn_blocks": len(last.blocks),
                    }
                batch = batch.model_copy(update={"turns": turns})
            if (
                refs
                and maintenance.exists(conn, "storage_runs")
                and conn.execute(
                    """SELECT 1 FROM storage_runs f JOIN runs r ON r.id=f.run_id
                WHERE r.source=? AND r.source_key=? AND (f.pinned OR f.archived)""",
                    (batch.source, "watch:" + digest(batch.source_key)),
                ).fetchone()
            ):
                refs = None
            return Repository(
                conn,
                mode=self.policy.mode,
                refs=refs
                if self.policy.zero_copy and self.policy.mode == "full"
                else None,
            ).upsert_watch_batch(batch)

    def inspect(self, confirmation: Confirmation | None = None, *, detail=False):
        with (
            self.lock,
            closing(
                connect(
                    self.db,
                    read_only=not confirmation,
                    must_exist=True,
                    initialize=False,
                )
            ) as conn,
            conn,
        ):
            conn.execute("BEGIN IMMEDIATE" if confirmation else "BEGIN")
            policy = self.policy
            flags = maintenance.states(conn)
            rows = conn.execute("""
                SELECT r.id, max(julianday(t.timestamp)) AS latest, count(*) AS turns
                FROM runs r JOIN sessions s ON s.run_id=r.id JOIN turns t ON t.session_id=s.id
                WHERE r.source_key GLOB 'watch:*' GROUP BY r.id
                HAVING count(julianday(t.timestamp))=count(*) ORDER BY latest, r.id
            """).fetchall()
            rows = [
                row
                for row in rows
                if not (
                    flags.get(row["id"], {}).get("pinned")
                    or flags.get(row["id"], {}).get("archived")
                )
            ]
            if detail:
                rows = [
                    row
                    for row in rows
                    if conn.execute(
                        """SELECT 1 FROM sessions s JOIN turns t ON t.session_id=s.id JOIN blocks b ON b.turn_id=t.id
                    WHERE s.run_id=? AND (b.blob_id IS NOT NULL OR b.preview_200c<>'') LIMIT 1""",
                        (row["id"],),
                    ).fetchone()
                ]
            cutoff = conn.execute(
                "SELECT julianday('now') - ?", (policy.retention_days,)
            ).fetchone()[0]
            selected = [
                row for row in rows if policy.retention_days and row["latest"] < cutoff
            ]
            if self.paused(conn) and not selected:
                selected = rows[:1]
            ids = [row["id"] for row in selected]
            seq = (
                conn.execute("SELECT dirty_seq FROM read_model_meta").fetchone()[0]
                if maintenance.exists(conn, "read_model_meta")
                else 0
            )
            token = digest(f"{detail}:{seq}:{policy.model_dump_json()}:{ids}")
            if confirmation:
                if not ids or confirmation.token != token:
                    raise HTTPException(409, "Preview changed; review again")
                self._delete(conn, ids, detail=detail)
                return {"deleted": len(ids)}
            disk = self.db.stat().st_size
            for suffix in ("-wal", "-shm"):
                try:
                    disk += self.db.with_name(self.db.name + suffix).stat().st_size
                except FileNotFoundError:
                    pass
            return {
                "policy": {
                    key: value
                    for key, value in policy.model_dump().items()
                    if value or key in ("retention_days", "limit_mib")
                },
                "used": used_bytes(conn),
                "paused": self.paused(conn),
                "token": token,
                "runs": len(ids),
                "run_ids": ids,
                "turns": sum(row["turns"] for row in selected),
                "disk": disk,
            }

    @staticmethod
    def _delete(conn, ids, *, detail=False):
        conn.execute("""CREATE TABLE IF NOT EXISTS local_pruned (
            source TEXT, source_key TEXT, session TEXT, side INTEGER, high INTEGER,
            PRIMARY KEY(source,source_key,session,side)) WITHOUT ROWID""")
        conn.execute("CREATE TEMP TABLE candidates (id INTEGER PRIMARY KEY)")
        for run_id in ids:
            for row in conn.execute(
                """
                SELECT r.source,r.source_key,s.source_session_id,s.is_sidechain,max(t.turn_index)
                FROM runs r JOIN sessions s ON s.run_id=r.id JOIN turns t ON t.session_id=s.id
                WHERE r.id=? GROUP BY s.id
            """,
                (run_id,),
            ):
                conn.execute(
                    "INSERT OR REPLACE INTO local_pruned VALUES (?,?,?,?,?)",
                    (*row[:2], digest(row[2]), *row[3:]),
                )
            conn.execute(
                """INSERT OR IGNORE INTO candidates SELECT b.blob_id FROM blocks b
                JOIN turns t ON t.id=b.turn_id JOIN sessions s ON s.id=t.session_id
                WHERE s.run_id=? AND b.blob_id IS NOT NULL""",
                (run_id,),
            )
            if detail:
                scope = "SELECT t.id FROM turns t JOIN sessions s ON s.id=t.session_id WHERE s.run_id=?"
                if maintenance.exists(conn, "local_ranges"):
                    conn.execute(
                        f"DELETE FROM local_ranges WHERE block_id IN (SELECT id FROM blocks WHERE turn_id IN ({scope}))",
                        (run_id,),
                    )
                conn.execute(
                    f"UPDATE blocks SET blob_id=NULL,preview_200c='' WHERE turn_id IN ({scope})",
                    (run_id,),
                )
            else:
                conn.execute("DELETE FROM runs WHERE id=?", (run_id,))
        if maintenance.exists(conn, "pending_requests"):
            conn.execute(
                "DELETE FROM candidates WHERE id IN (SELECT blob FROM pending_requests WHERE expires>=unixepoch())"
            )
        conn.execute("""
            DELETE FROM blobs WHERE id IN candidates AND id NOT IN (
                SELECT blob_id FROM blocks WHERE blob_id IS NOT NULL UNION
                SELECT req_blob_id FROM turns WHERE req_blob_id IS NOT NULL)
        """)

    def action(self, request: Action):
        action = request.action
        if action == "cleanup":
            confirmation = (
                None
                if request.dry_run
                else Confirmation(token=request.confirm or "", confirm="DELETE")
            )
            return self.inspect(confirmation, detail=True)
        write = not request.dry_run and action not in ("stats", "analyze")
        with (
            self.lock,
            closing(
                connect(self.db, read_only=not write, must_exist=True, initialize=False)
            ) as conn,
            conn,
        ):
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            if action == "optimize":
                return maintenance.optimize(self.db, conn, not write)
            if action in ("pin", "unpin", "archive", "restore"):
                row = conn.execute(
                    "SELECT id,label FROM runs WHERE id=?", (request.run,)
                ).fetchone()
                if not row:
                    raise ValueError("Select an existing run")
                if write:
                    maintenance.set_state(conn, request.run, action)
                return dict(row, action=action, applied=write)
            report = maintenance.inventory(conn)
            if action == "gc":
                seq = (
                    conn.execute("SELECT dirty_seq FROM read_model_meta").fetchone()[0]
                    if maintenance.exists(conn, "read_model_meta")
                    else 0
                )
                token = digest(f"gc:{seq}:{report['reclaimable']}")
                if write:
                    if request.confirm != token:
                        raise HTTPException(409, "Review GC preview")
                    maintenance.inventory(conn, collect=True)
                return {
                    "token": token,
                    "reclaimable": report["reclaimable"],
                    "applied": write,
                }
            for session in report["sessions"]:
                age = session["age"] or 0
                session["tier"] = (
                    "cold"
                    if session.get("archived")
                    else "warm"
                    if session.get("warm")
                    or (
                        not session.get("restored")
                        and self.policy.warm_days
                        and age >= self.policy.warm_days
                    )
                    else "hot"
                )
            return {**self.inspect(detail=True), **report}

    def maintain(self, conn):
        threshold = self.policy.warm_days or self.policy.cold_days
        if not threshold:
            return
        with self.lock, conn:
            conn.execute("BEGIN IMMEDIATE")
            flags = maintenance.states(conn)
            for row in conn.execute(
                """SELECT r.id,julianday('now')-max(julianday(t.timestamp)) age FROM runs r JOIN sessions s ON r.id=s.run_id JOIN turns t ON s.id=t.session_id
                WHERE r.source_key GLOB 'watch:*' GROUP BY r.id HAVING count(julianday(t.timestamp))=count(*) AND age>=? AND count(*)<=128 ORDER BY age DESC,r.id""",
                (threshold,),
            ):
                state = flags.get(row[0], {})
                if not (
                    state.get("pinned")
                    or state.get("archived")
                    or state.get("restored")
                ):
                    cold = self.policy.cold_days and row["age"] >= self.policy.cold_days
                    if state.get("warm") and not cold:
                        continue
                    count, size = conn.execute(
                        """SELECT count(*),coalesce(sum(p.uncompressed_bytes),0) FROM blocks b
                        JOIN turns t ON t.id=b.turn_id JOIN sessions s ON s.id=t.session_id LEFT JOIN blobs p ON p.id=b.blob_id WHERE s.run_id=?""",
                        (row[0],),
                    ).fetchone()
                    if count > 512 or size > 4 * 2**20:
                        continue
                    if (
                        maintenance.exists(conn, "local_ranges")
                        and conn.execute(
                            """SELECT 1 FROM local_ranges l JOIN blocks b ON b.id=l.block_id JOIN turns t ON t.id=b.turn_id
                        JOIN sessions s ON s.id=t.session_id WHERE s.run_id=? LIMIT 1""",
                            (row[0],),
                        ).fetchone()
                    ):
                        continue
                    maintenance.set_state(conn, row[0], "archive" if cold else "warm")
                    break
