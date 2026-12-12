"""Run with `python tests/evidence_bench.py` against disposable synthetic data."""

import asyncio
from contextlib import closing
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

import httpx

from burndiff.ir.db import connect
from burndiff.ir.models import Block, Session, Turn, Usage
from burndiff.ir.repo import Repository
from burndiff.web.app import create_app


def seed(db: Path, count=3200):
    with closing(connect(db)) as conn:
        repo = Repository(conn)
        run = repo.upsert_run(
            "codex", "synthetic", "Token analysis · synthetic fixture"
        )["id"]
        repo.write_turns(
            run,
            [
                Turn(
                    Session(),
                    index,
                    "openai_responses",
                    model="gpt-5.2",
                    usage=Usage(1800, 100, 1200),
                    is_compaction=index % 100 == 99,
                    blocks=[
                        Block("msg", "Synthetic message", "user", token_count=4),
                        Block(
                            "tool_call",
                            "read",
                            tool_name="read_file",
                            args={"line": index},
                        ),
                        Block(
                            "file_read",
                            "synthetic result",
                            "tool",
                            "example.txt",
                            "read_file",
                            args={"line": index},
                            token_count=2000 if index % 100 == 0 else 20,
                        ),
                    ],
                )
                for index in range(count)
            ],
        )
        repo.complete_run(run, 0)
        last = conn.execute("SELECT MAX(id) FROM turns").fetchone()[0]
    return run, f"op:{last}:2"


async def benchmark(db):
    run, target = seed(db)
    base = f"/api/runs/{run}"
    paths = [
        base + "/summary",
        base + "/evidence?offset=0",
        "/api/tools",
        base + "/evidence?target=" + target,
    ]
    transport = httpx.ASGITransport(app=create_app(db))
    async with httpx.AsyncClient(
        transport=transport, base_url="http://local"
    ) as client:
        timings = []
        for _ in range(6):
            sample = []
            for path in paths:
                start = perf_counter()
                response = (await client.get(path)).raise_for_status()
                sample.append(((perf_counter() - start) * 1000, len(response.content)))
                if path == "/api/tools":
                    (profile,) = response.json()["items"]
                    assert profile["calls"] == profile["matched_results"] == 3200
                    assert profile["p95_tokens"] == 20 and len(profile["examples"]) == 5
            assert response.json()["operations"]["items"][-1]["id"] == target
            timings.append(sample)
        for path, (cold, size), *warm in zip(paths, *timings, strict=True):
            print(
                f"{path}: first {cold:.1f} ms, median of 5 repeats {median(ms for ms, _ in warm):.1f} ms, {size} bytes"
            )


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        asyncio.run(benchmark(Path(directory) / "synthetic.db"))
