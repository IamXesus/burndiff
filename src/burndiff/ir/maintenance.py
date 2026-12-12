"""Explicit, transactional maintenance. Storage reports never rewrite source rows."""

import os
import shutil
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path
from tempfile import mkstemp

import zstandard

from . import packing
from .db import connect
from .repo import Repository


def exists(conn, name):
    return (
        conn.execute(
            'SELECT 1 FROM sqlite_master WHERE type="table" AND name=?', (name,)
        ).fetchone()
        is not None
    )


def states(conn):
    if not exists(conn, "storage_runs"):
        return {}
    return {
        row["run_id"]: dict(row) for row in conn.execute("SELECT * FROM storage_runs")
    }


def set_state(conn, run_id, action):
    if action in ("pin", "archive") and exists(conn, "local_ranges"):
        from .local_refs import resolve

        repo = Repository(conn)
        for block in conn.execute(
            """SELECT b.* FROM local_ranges l JOIN blocks b ON b.id=l.block_id
            JOIN turns t ON t.id=b.turn_id JOIN sessions s ON s.id=t.session_id WHERE s.run_id=?""",
            (run_id,),
        ).fetchall():
            value = resolve(conn, block)
            if not value or value == "[detail unavailable]":
                raise ValueError("Local source unavailable")
            data = value.encode()
            blob = repo._blob(
                block["content_hash"], repo.compressor.compress(data), len(data)
            )
            conn.execute("UPDATE blocks SET blob_id=? WHERE id=?", (blob, block["id"]))
            conn.execute("DELETE FROM local_ranges WHERE block_id=?", (block["id"],))
    conn.execute("""CREATE TABLE IF NOT EXISTS storage_runs(
        run_id INTEGER PRIMARY KEY REFERENCES runs(id) ON DELETE CASCADE,
        pinned INTEGER DEFAULT 0, archived INTEGER DEFAULT 0, restored TEXT, warm INTEGER DEFAULT 0)""")
    conn.execute("INSERT OR IGNORE INTO storage_runs(run_id) VALUES(?)", (run_id,))
    if action in ("pin", "unpin"):
        conn.execute(
            "UPDATE storage_runs SET pinned=? WHERE run_id=?", (action == "pin", run_id)
        )
    else:
        archive = action == "archive"
        conn.execute(
            "UPDATE storage_runs SET archived=?,warm=?,restored=CASE WHEN ? THEN CURRENT_TIMESTAMP END WHERE run_id=?",
            (archive, action == "warm", action == "restore", run_id),
        )
        codec = zstandard.ZstdCompressor(
            level={"archive": 12, "warm": 6, "restore": 3}[action]
        )
        decoder = zstandard.ZstdDecompressor()
        for key, payload in conn.execute(
            """SELECT id,zstd_payload FROM blobs WHERE id IN (
            SELECT b.blob_id FROM blocks b JOIN turns t ON t.id=b.turn_id JOIN sessions s ON s.id=t.session_id WHERE s.run_id=?
            UNION SELECT t.req_blob_id FROM turns t JOIN sessions s ON s.id=t.session_id WHERE s.run_id=?)""",
            (run_id, run_id),
        ):
            prefix = packing.MAGIC if payload.startswith(packing.MAGIC) else b""
            result = prefix + codec.compress(decoder.decompress(payload[len(prefix) :]))
            if action == "restore" or len(result) < len(payload):
                conn.execute(
                    "UPDATE blobs SET zstd_payload=? WHERE id=?", (result, key)
                )


def check(conn):
    if (
        conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok"
        or conn.execute("PRAGMA foreign_key_check").fetchone()
    ):
        raise ValueError("Database integrity check failed")


def backup(db):
    descriptor, name = mkstemp(prefix=db.name + ".", suffix=".backup", dir=db.parent)
    os.close(descriptor)
    with (
        closing(connect(db, read_only=True)) as source,
        closing(sqlite3.connect(name)) as target,
    ):
        source.backup(target)
        check(target)
        if (
            target.execute("PRAGMA page_count").fetchone()[0]
            != source.execute("PRAGMA page_count").fetchone()[0]
        ):
            raise ValueError("Incomplete backup")
    return Path(name)


def candidates(conn):
    repo = Repository(conn)
    for key, whole, size in conn.execute(
        """SELECT id,NOT EXISTS(SELECT 1 FROM turns WHERE req_blob_id=blobs.id),uncompressed_bytes FROM blobs WHERE substr(zstd_payload,1,4)<>?
        AND (id IN (SELECT req_blob_id FROM turns WHERE req_blob_id IS NOT NULL)
             OR id IN (SELECT blob_id FROM blocks WHERE kind IN ('request','response','image')))
        ORDER BY id""",
        (packing.MAGIC,),
    ):
        if size > 1024 or packing.IMAGE.search(repo.read_blob(key)):
            yield key, whole


def optimize(db, conn, dry_run):
    pages, size = conn.execute(
        "SELECT page_count,page_size FROM pragma_page_count,pragma_page_size"
    ).fetchone()
    required = pages * size * 3
    free = shutil.disk_usage(db.parent).free
    result = {
        "candidates": sum(1 for _ in candidates(conn)),
        "required": required,
        "free": free,
    }
    if dry_run or (not result["candidates"] and packing.enabled(conn)):
        return result
    if free < required:
        raise ValueError("Insufficient free space for backup and WAL")
    check(conn)
    result["backup"] = backup(db).name
    packing.enable(conn)
    repo = Repository(conn)
    changed = 0
    for key, whole in candidates(conn):
        raw = repo.read_blob(key)
        payload = packing.pack(conn, raw, repo.compressor, whole=whole)
        conn.execute("UPDATE blobs SET zstd_payload=? WHERE id=?", (payload, key))
        if repo.read_blob(key) != raw:
            raise ValueError("Round trip failed")
        changed += 1
    check(conn)
    return dict(result, changed=changed)


def inventory(conn, *, collect=False):
    conn.execute(
        "CREATE TEMP TABLE owners(blob INTEGER PRIMARY KEY, session INTEGER, stamp TEXT, uses INTEGER)"
    )
    conn.execute("""INSERT INTO owners SELECT blob,min(session_id),min(timestamp),count(*) FROM (
        SELECT b.blob_id blob,t.session_id,t.timestamp FROM blocks b JOIN turns t ON t.id=b.turn_id WHERE b.blob_id IS NOT NULL
        UNION ALL SELECT req_blob_id,session_id,timestamp FROM turns WHERE req_blob_id IS NOT NULL) GROUP BY blob""")
    if exists(conn, "pending_requests"):
        conn.execute(
            "INSERT OR IGNORE INTO owners SELECT blob,0,NULL,1 FROM pending_requests WHERE expires>=unixepoch()"
        )
    conn.execute(
        "CREATE TEMP TABLE parts(id INTEGER PRIMARY KEY, session INTEGER, stamp TEXT, uses INTEGER)"
    )
    payloads = Counter()
    days = Counter()
    sizes = Counter()
    logical = raw = 0
    for row in conn.execute(
        """SELECT b.id,o.session,o.stamp,o.uses,b.uncompressed_bytes,length(b.zstd_payload),
        CASE WHEN substr(b.zstd_payload,1,4)=? THEN b.zstd_payload END FROM blobs b LEFT JOIN owners o ON o.blob=b.id ORDER BY b.id""",
        (packing.MAGIC,),
    ):
        key, session, stamp, uses, size, stored, recipe = row
        if session is None:
            payloads["orphan"] += stored
            continue
        logical += size * uses
        sizes[session] += stored
        days[(stamp or "unknown")[:10]] += stored
        payloads["recipes" if recipe else "blocks"] += stored
        if recipe:
            items = packing.manifest(recipe)
            raw += sum(len(item.encode()) for item in items if isinstance(item, str))
            conn.executemany(
                """INSERT INTO parts VALUES(?,?,?,1) ON CONFLICT(id) DO UPDATE SET uses=uses+1""",
                (
                    (abs(item), session, stamp)
                    for item in items
                    if isinstance(item, int)
                ),
            )
        else:
            raw += size
    images = []
    if packing.enabled(conn):
        for (
            key,
            session,
            stamp,
            size,
            stored,
            image,
        ) in conn.execute("""SELECT p.id,o.session,o.stamp,p.raw_size,length(p.payload),p.image
            FROM storage_parts p LEFT JOIN parts o ON o.id=p.id"""):
            if session is None:
                payloads["orphan"] += stored
                continue
            sizes[session] += stored
            days[(stamp or "unknown")[:10]] += stored
            payloads["images" if image else "parts"] += stored
            if image and len(images) < 12:
                images.append(key)
            raw += size
        if collect:
            conn.execute(
                "DELETE FROM storage_parts WHERE id NOT IN (SELECT id FROM parts)"
            )
    if collect:
        conn.execute("DELETE FROM blobs WHERE id NOT IN (SELECT blob FROM owners)")
    stored = sum(sizes.values())
    for (
        session,
        stamp,
        amount,
    ) in conn.execute("""SELECT t.session_id,date(t.timestamp),sum(length(cast(b.preview_200c AS BLOB)))
        FROM turns t JOIN blocks b ON b.turn_id=t.id GROUP BY t.session_id,date(t.timestamp)"""):
        payloads["previews"] += amount
        sizes[session] += amount
        days[stamp] += amount
    sessions = []
    sources, projects = Counter(), Counter()
    flags = states(conn)
    for row in conn.execute("""SELECT s.id,r.id run,r.source,r.label,coalesce(json_extract(r.meta_json,'$.project'),json_extract(r.meta_json,'$.tags.project'),json_extract(r.meta_json,'$.tags.flow'),'—') project,
        julianday('now')-max(julianday(t.timestamp)) age FROM sessions s JOIN runs r ON r.id=s.run_id JOIN turns t ON s.id=t.session_id GROUP BY s.id"""):
        amount = sizes[row["id"]]
        sources[row["source"]] += amount
        projects[str(row["project"])] += amount
        sessions.append(dict(row, bytes=amount, **flags.get(row["run"], {})))
    daily = [
        days[row[0]]
        for row in conn.execute(
            "WITH RECURSIVE n(i) AS (VALUES(0) UNION ALL SELECT i+1 FROM n WHERE i<6) SELECT date('now','-'||i||' days') FROM n"
        )
    ]
    conn.execute("DROP TABLE owners")
    conn.execute("DROP TABLE parts")
    return {
        "categories": payloads,
        "sources": sources,
        "projects": projects,
        "images": images,
        "sessions": sorted(sessions, key=lambda item: item["bytes"], reverse=True)[:20],
        "daily": daily[0],
        "weekly": sum(daily),
        "forecast": [min(daily) * 30, max(daily) * 30],
        "compression": round(raw / stored, 2) if stored else 0,
        "dedup": round(logical / raw, 2) if raw else 0,
        "reclaimable": payloads["orphan"],
        "reusable": conn.execute(
            "SELECT freelist_count*page_size FROM pragma_freelist_count,pragma_page_size"
        ).fetchone()[0],
    }
