import base64
import json
import sqlite3
from contextlib import closing

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from burndiff.cli import app
from burndiff.demo import seed_demo
from burndiff.importers.base import Format
from burndiff.importers.watch import Watcher
from burndiff.ir import local_refs, maintenance, packing
from burndiff.ir.db import connect
from burndiff.ir.models import Block, Session, Turn, Usage
from burndiff.ir.repo import Repository
from burndiff.ir.scrub import content_text, scrub
from burndiff.ir.watch_batch import WatchBatch, WatchSession, WatchTurn
from burndiff.web.app import create_app
from burndiff.web.local import local_app
from burndiff.web.storage import Action, Policy, Storage, StorageFull


def batch(index=0, key="fixture"):
    turn = WatchTurn(
        provider="fixture",
        turn_index=index,
        timestamp="2020-01-01T00:00:00Z",
        usage=Usage(input_tokens=42),
        blocks=[Block("file_read", "synthetic" * 50, target_path="sample.txt")],
    )
    return WatchBatch(
        source="codex",
        source_key=key,
        label="fixture",
        session=WatchSession(source_session_id="sample"),
        turns=[turn],
    )


@pytest.mark.parametrize("mode", ["light", "balanced", "full"])
def test_local_modes_and_limit(tmp_path, mode):
    storage = Storage(tmp_path / "history.db")
    storage.initialize()
    assert storage.policy.mode == "balanced"
    storage.save(Policy(mode=mode, limit_mib=1))
    with closing(connect(storage.db)) as conn:
        storage.ingest(conn, batch())
        block = conn.execute("SELECT * FROM blocks").fetchone()
        assert block["preview_200c"] == (
            "" if mode == "light" else ("synthetic" * 50)[:200]
        )
        assert block["target_path"] == (None if mode == "light" else "sample.txt")
        assert (block["blob_id"] is not None) == (mode == "full")
        assert block["token_count"] > 0
        conn.execute(
            "INSERT INTO blobs VALUES (100,'filler',zeroblob(1048576),1048576)"
        )
        conn.commit()
        with pytest.raises(StorageFull):
            storage.ingest(conn, batch(1))
        assert storage.inspect()["paused"]
        assert conn.execute("SELECT count(*) FROM turns").fetchone()[0] == 1


def test_upgrade_preview_and_replay(tmp_path):
    db = tmp_path / "history.db"
    with closing(connect(db)) as conn:
        storage = Storage(db)
        storage.initialize()
        storage.ingest(conn, batch())
        origin = {"Origin": "http://testserver"}
        with TestClient(local_app(tmp_path, "testserver")) as client:
            assert client.get("/local/storage").json()["policy"] == {
                "retention_days": 0,
                "limit_mib": 0,
                "mode": "full",
            }
            url = "/local/prune"
            preview = client.post(
                "/local/storage", headers=origin, json={"retention_days": 1}
            ).json()
            assert preview["runs"] == preview["turns"] == 1
            body = {"confirm": "DELETE", "token": preview["token"]}
            assert client.post(url, json=body).status_code == 403
            assert (
                client.post(
                    url, headers=origin, json={"token": body["token"]}
                ).status_code
                == 422
            )
            storage.ingest(conn, batch(1))
            assert client.post(url, headers=origin, json=body).status_code == 409
            assert conn.execute("SELECT count(*) FROM turns").fetchone()[0] == 2
            body["token"] = client.get("/local/storage").json()["token"]
            assert client.post(url, headers=origin, json=body).json() == {"deleted": 1}
            assert client.post(url, headers=origin, json=body).status_code == 409
        assert conn.execute("SELECT count(*) FROM blobs").fetchone()[0] == 0
        restarted = Storage(db)
        assert restarted.ingest(conn, batch(1))["accepted_turns"] == 0
        assert restarted.ingest(conn, batch(2))["accepted_turns"] == 1
        assert [row[0] for row in conn.execute("SELECT turn_index FROM turns")] == [2]


def test_storage_growth(tmp_path):
    from storage_bench import run

    def measure(mode, unique):
        root = tmp_path / f"{mode}-{unique}"
        root.mkdir()
        return run(root / "history.db", mode, unique)

    assert measure("refs", False) < 0.4 * measure("legacy", False)
    assert measure("refs", True) < 1.15 * measure("legacy", True)


def test_recipe_images_gc_and_pending(tmp_path):
    db = tmp_path / "history.db"
    storage = Storage(db)
    binary = bytes(range(256)) * 3
    encoded = base64.b64encode(binary).decode()
    image = {"type": "image", "source": {"media_type": "image/png", "data": encoded}}
    request = {
        "instructions": "λ" * 456,
        "tools": [{"name": "tool", "extra": "x" * 900}],
        "messages": [image, image, {"url": "data:image/jpeg;base64," + encoded}],
        "token": "private",
        "extra": [None, True, {}, "λ", 1.125],
    }
    expected = content_text(scrub(request)).encode()
    assert encoded not in content_text(packing.image_metadata(request))
    with closing(connect(db)) as conn:
        packing.enable(conn)
        repo = Repository(conn)
        key = repo.store_blob(request)
        assert repo.read_blob(key) == expected and b"private" not in expected
        assert (
            conn.execute("SELECT count(*) FROM storage_parts WHERE image").fetchone()[0]
            == 1
        )
        assert storage.action(Action(action="gc"))["reclaimable"] == 0
        for index in range(2):
            run = repo.upsert_run("proxy", str(index), "synthetic")["id"]
            repo.write_turns(
                run, [Turn(Session(), 0, "openai", usage=Usage(20), req_blob_id=key)]
            )
        storage.action(Action(action="archive", run=run, dry_run=False))
        with conn:
            conn.execute("DELETE FROM runs WHERE id=1")
            conn.execute(
                "INSERT INTO storage_parts(digest,payload,raw_size,image) VALUES(x'00',zeroblob(55),55,0)"
            )
        preview = storage.action(Action(action="gc"))
        assert preview["reclaimable"] == 55
        storage.action(Action(action="gc", confirm=preview["token"], dry_run=False))
        assert repo.read_blob(key) == expected
        assert storage.action(Action(action="gc"))["reclaimable"] == 0
        storage.action(Action(action="restore", run=run, dry_run=False))
        assert repo.read_blob(key) == expected


def test_migration_reports_retry_and_rollback(tmp_path, monkeypatch):
    db = tmp_path / "history.db"
    with closing(connect(db)) as conn:
        seed_demo(Repository(conn))
        turn = conn.execute(
            "SELECT id FROM turns WHERE cache_bust_confirmed=1"
        ).fetchone()[0]

    def reports(path):
        with TestClient(create_app(path)) as client:
            output = []
            for url in (
                "overview",
                "runs/1",
                "runs/1/trace",
                "runs/1/flamegraph",
                "runs/1/findings",
                f"turns/{turn}/detail",
                f"turns/{turn}/cache-diff",
            ):
                result = client.get("/api/" + url)
                assert result.status_code == 200
                output.append(result.json())
            return output

    before = reports(db)
    cli = CliRunner()
    preview = cli.invoke(app, ["storage", "optimize", "--db", str(db), "--dry-run"])
    assert json.loads(preview.stdout)["candidates"] > 0 and not list(
        tmp_path.glob("*.backup")
    )
    storage = Storage(db)
    action = Action(action="optimize", dry_run=False)
    original = packing.pack
    with monkeypatch.context() as patch:

        def interrupt(*args, **kwargs):
            original(*args, **kwargs)
            raise KeyboardInterrupt

        patch.setattr(packing, "pack", interrupt)
        with pytest.raises(KeyboardInterrupt):
            storage.action(action)
    with closing(connect(db, read_only=True)) as conn:
        assert not packing.enabled(conn)
    result = storage.action(action)
    assert result["changed"] > 0 and reports(db) == before
    restored = tmp_path / "rollback.db"
    with (
        closing(connect(tmp_path / result["backup"], read_only=True)) as backup,
        closing(sqlite3.connect(restored)) as target,
    ):
        backup.backup(target)
        maintenance.check(target)
        assert not packing.enabled(target)
    assert reports(restored) == before


def test_local_source_is_bounded_redacted_and_restart_safe(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    path = tmp_path / ".claude/projects/example.jsonl"
    path.parent.mkdir(parents=True)
    safe = "sample " * 100
    line = (
        json.dumps({"type": "assistant", "message": {"content": safe + "sk-private"}})
        + "\n"
    )
    path.write_text(line)
    storage = Storage(tmp_path / "history.db")
    storage.initialize()
    storage.save(Policy(mode="full", zero_copy=True))
    with closing(connect(storage.db)) as conn:

        def scan():
            watcher = Watcher(
                tmp_path / "cursor.json",
                "fixture",
                lambda _: pytest.fail(),
                local_db=storage.db,
                local_send=lambda batch, refs: storage.ingest(conn, batch, refs),
            )
            return watcher.scan([path], Format.CLAUDE)

        assert scan() == 1
        block = conn.execute("SELECT * FROM blocks").fetchone()
        assert not block["blob_id"] and local_refs.resolve(conn, block) == scrub(
            safe + "sk-private"
        )
        local_refs._paths.clear()
        assert scan() == 0 and local_refs.resolve(conn, block) == scrub(
            safe + "sk-private"
        )
        path.write_text(line.replace("sample", "change"))
        assert local_refs.resolve(conn, block) == "[detail unavailable]"
        path.rename(tmp_path / "old.jsonl")
        path.write_text(line)
        assert local_refs.resolve(conn, block) == "[detail unavailable]"
        path.unlink()
        assert local_refs.resolve(conn, block) == "[detail unavailable]"
        assert conn.execute("SELECT count(*) FROM turns").fetchone()[0] == 1


def test_detail_cleanup_and_auto_archive(tmp_path):
    storage = Storage(tmp_path / "history.db")
    storage.initialize()
    storage.save(Policy(mode="full", retention_days=1, warm_days=1, cold_days=2))
    with closing(connect(storage.db)) as conn:
        for key in ("one", "two", "three"):
            storage.ingest(conn, batch(key=key))
        storage.action(Action(action="pin", run=1, dry_run=False))
        storage.maintain(conn)
        assert maintenance.states(conn)[2]["archived"]
        preview = storage.action(Action(action="cleanup"))
        assert preview["runs"] == 1
        storage.action(
            Action(action="cleanup", dry_run=False, confirm=preview["token"])
        )
        assert conn.execute("SELECT sum(input_tokens) FROM turns").fetchone()[0] == 126
        assert conn.execute("SELECT count(blob_id) FROM blocks").fetchone()[0] == 2
        assert (
            Storage(storage.db).ingest(conn, batch(key="three"))["accepted_turns"] == 0
        )
        assert conn.execute("SELECT count(*) FROM blobs").fetchone()[0] == 1


def test_migration_serializes_ingest_and_preflight(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from types import SimpleNamespace

    storage = Storage(tmp_path / "history.db")
    storage.initialize()
    with closing(connect(storage.db)) as conn:
        seed_demo(Repository(conn))
    action = Action(action="optimize", dry_run=False)
    with monkeypatch.context() as patch:
        patch.setattr(
            maintenance.shutil, "disk_usage", lambda _: SimpleNamespace(free=0)
        )
        with pytest.raises(ValueError, match="Insufficient"):
            storage.action(action)
        assert not list(tmp_path.glob("*.backup"))
    write_started = Event()
    locked = Event()
    release = Event()
    original = maintenance.backup

    def wait_backup(db):
        locked.set()
        assert release.wait(3)
        return original(db)

    def ingest():
        with closing(connect(storage.db, initialize=False)) as conn:
            write_started.set()
            return Storage(storage.db).ingest(conn, batch())

    monkeypatch.setattr(maintenance, "backup", wait_backup)
    with ThreadPoolExecutor(max_workers=2) as pool:
        migration = pool.submit(storage.action, action)
        assert locked.wait(3)
        pending = pool.submit(ingest)
        assert write_started.wait(3)
        release.set()
        result = migration.result(timeout=5)
        assert pending.result(timeout=5)["accepted_turns"] == 1
    for db, expected in [(storage.db, 1), (tmp_path / result["backup"], 0)]:
        with closing(connect(db, read_only=True)) as conn:
            maintenance.check(conn)
            assert (
                conn.execute(
                    "SELECT count(*) FROM runs WHERE source_key GLOB 'watch:*'"
                ).fetchone()[0]
                == expected
            )
