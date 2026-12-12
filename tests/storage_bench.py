"""Run each mode in a fresh process: python tests/storage_bench.py legacy|refs|delta [unique]."""

import json
import random
import resource
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from burndiff.analysis.quadratic import analyze_run, workflow_runs
from burndiff.ir.db import connect
from burndiff.ir.models import Block, Session, Turn, Usage
from burndiff.ir.repo import Repository


def workload(unique=False, count=96):
    rng = random.Random(21)
    messages = []
    for index in range(count):
        if unique or index == 72:
            messages = []
        if index == 48 and not unique:
            messages = messages[:24]
        messages.append({"role": "user", "content": rng.randbytes(1024).hex()})
        if index == 60 and not unique:
            messages[1] = messages[-1]
        yield {
            "messages": messages.copy(),
            "model": "gpt-4o",
            "unknown": [index, True, None],
        }


def run(db, mode, unique):
    conn = connect(db)
    if mode != "legacy":
        from burndiff.ir.packing import enable

        enable(conn)
    repo = Repository(conn)
    run_id = repo.upsert_run("proxy", "synthetic", "test")["id"]
    start = perf_counter()
    ids = []
    seen = set()
    occurrences = 0
    previous = []
    for index, request in enumerate(workload(unique)):
        messages = request["messages"]
        occurrences += len(messages)
        seen.update(item["content"] for item in messages)
        if mode == "delta" and index % 8:
            prefix = 0
            for left, right in zip(messages, previous):
                if left != right:
                    break
                prefix += 1
            if prefix:
                request = dict(
                    request, messages=messages[prefix:], parent=ids[-1], prefix=prefix
                )
        previous = messages
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            blob = repo.store_blob(request)
            ids.append(blob)
            repo.write_turns(
                run_id,
                [
                    Turn(
                        Session(),
                        index,
                        "openai_chat",
                        model="gpt-4o",
                        usage=Usage(100, 10),
                        blocks=[Block('request',messages[-1])],
                        is_compaction=index==72,
                        req_blob_id=blob,
                    )
                ],
            )
    elapsed = perf_counter() - start
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    size = sum(path.stat().st_size for path in db.parent.iterdir())

    def read(blob):
        result = json.loads(repo.read_blob(blob))
        if "parent" in result:
            result["messages"] = (
                read(result.pop("parent"))["messages"][: result.pop("prefix")]
                + result["messages"]
            )
        return result

    order = random.Random(42).sample(range(len(ids)), len(ids))
    start = perf_counter()
    for index in order:
        read(ids[index])
    latency = (perf_counter() - start) * 1000 / len(ids)
    for blob, expected in zip(ids, workload(unique)):
        assert read(blob) == expected
    start = perf_counter()
    if mode != "delta":
        burn = analyze_run(conn, workflow_runs(conn)[0], use_cache=False)
        assert burn.flamegraph.quadratic_tokens>0
    print(
        mode,
        unique,
        len(seen),
        occurrences,
        size,
        round(len(ids) / elapsed, 1),
        round(latency, 3),
        round((perf_counter() - start) * 1000, 2),
        resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
    )
    conn.close()
    return size


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        run(Path(directory) / "synthetic.db", sys.argv[1], "unique" in sys.argv)
