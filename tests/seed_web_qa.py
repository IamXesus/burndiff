"""Populate a fresh scratch database for offline browser QA."""

import argparse
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

from burndiff.analysis.prompt import prompt_blocks
from burndiff.ir.db import connect
from burndiff.ir.models import Block, Session, Turn, Usage
from burndiff.ir.repo import Repository

IMAGE = (
    "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR4"
    "nGNgYAAAAAMAASsJTYQAAAAASUVORK5CYII="
)
EXEC = (
    'await tools.exec_command({cmd: "cat docs/contracts/cache-prefix.md"});\n'
    'await tools.exec_command({cmd: "uv run --locked ruff check"});\n'
    'await tools.mcp__kandev__list_tasks_kandev({workflow_id: "offline-fixture"});'
)
SOURCE_TEXT = "\n".join(
    f"record {i:04d} | stage=worker | expected_cache_key=workflow/{i % 7}"
    for i in range(1050)
)


def _records(index: int) -> list[dict]:
    call = f"call_{index}"
    return [
        {
            "type": "reasoning",
            "summary": [
                {
                    "type": "summary_text",
                    "text": "Check the cache prefix and stage scope.",
                }
            ],
        },
        {"type": "custom_tool_call", "name": "exec", "call_id": call, "input": EXEC},
        {
            "type": "custom_tool_call_output",
            "call_id": call,
            "output": [
                {
                    "exit_code": 0,
                    "output": SOURCE_TEXT if index % 4 == 0 else SOURCE_TEXT[:6500],
                },
                {"exit_code": 1 if index == 1 else 0, "output": "Fixture lint result"},
                {
                    "success": True,
                    "output": {"tasks": ["Plan cache behavior", "Review trace output"]},
                },
            ],
        },
    ]


def _workflow(repo: Repository, variant: int, now: datetime) -> None:
    started = now - timedelta(days=variant, hours=4)
    task = f"qa-cache-{variant}"
    label = (
        "Cache lineage validation across planning, implementation, and review"
        if variant == 0
        else f"Cache lineage verification · iteration {variant + 1}"
    )
    version = "before" if variant % 2 == 0 else "after"
    tags = {"flow": "cache-lineage", "ver": version, "run": task}
    meta = {
        "kandev_task_id": task,
        "run_kind": "kandev",
        "tags": tags,
        "label_priority": 10,
    }
    proxy = repo.upsert_run("proxy", task, label, meta=meta)["id"]
    codex = repo.upsert_run("codex", f"rollout-{task}", label, meta=meta)["id"]
    neon = repo.upsert_run("antigravity", f"neon-{task}", label, meta=meta)["id"]
    history = [
        {
            "role": "user",
            "content": [
                {
                    "type": "input_text",
                    "text": "Validate workflow cache behavior with sanitized fixture data.",
                },
                {"type": "input_image", "image_url": IMAGE},
            ],
        },
    ]
    dev = Session(f"{task}:dev")
    plan = Session(f"{task}:plan")
    review = Session(f"{task}:review")
    for index in range(9 + variant):
        date = (started + timedelta(seconds=index * 19)).isoformat()
        response_id = f"resp_{task}_{index}"
        previous = _records(index)
        history.extend(previous)
        req = {
            "input": history,
            "tools": [
                {"name": "repo_index", "description": "Locate committed fixture files"}
            ],
        }
        lost = 5200 if variant % 2 == 0 and index in (0, 3) else 0
        usage = Usage(
            18500 + index * 950, 410 + index * 35, 0 if lost else 12600 + index * 915
        )
        response = {"output": _records(index + 1)[:2]}
        repo.write_turns(
            proxy,
            [
                Turn(
                    dev,
                    index,
                    "openai_responses",
                    source_turn_id=response_id,
                    timestamp=date,
                    model="gpt-5.2",
                    usage=usage,
                    req_blob_id=repo.store_blob(req),
                    meta={
                        "tags": tags | {"stage": "dev"},
                        "latency_ms": 2400 + index * 830,
                    },
                    cache_bust_confirmed=bool(lost),
                    cache_bust_reason="cached_content_changed" if lost else None,
                    cache_bust_jsonpath="$.tools[0].description" if lost else None,
                    cache_bust_diff="--- previous\n+++ current\n-Index original paths\n+Locate committed fixture files"
                    if lost
                    else None,
                    cache_bust_wasted_tokens=lost or None,
                    blocks=[Block("response", response, "assistant")],
                ),
            ],
        )
        if index % 2 == 0:
            repo.write_turns(
                codex,
                [
                    Turn(
                        plan,
                        index,
                        "openai_responses",
                        source_turn_id=response_id,
                        timestamp=date,
                        model="gpt-5.2",
                        usage=usage,
                        meta={
                            "turn_id": f"ctx_{task}_{index}",
                            "provider_response_id": response_id,
                            "tags": tags | {"stage": "plan"},
                        },
                        blocks=[
                            block
                            for _, block in prompt_blocks(
                                "openai_responses", {"input": previous}
                            )
                        ],
                    )
                ],
            )
    for index in range(3):
        at = (started - timedelta(minutes=3 - index)).isoformat()
        repo.write_turns(
            codex,
            [
                Turn(
                    Session(f"{task}:planning-notes"),
                    index,
                    "openai_responses",
                    source_turn_id=f"ctx_{task}_plan",
                    timestamp=at,
                    model="gpt-5.2" if index != 2 else "gpt-5.6-luna",
                    meta={
                        "turn_id": f"ctx_{task}_plan",
                        "tags": tags | {"stage": "plan"},
                    },
                    usage=Usage(8200, 320, 4000),
                    is_compaction=index == 2,
                    blocks=[
                        Block(
                            "thinking",
                            "Record findings before handing off implementation.",
                            "assistant",
                        )
                    ],
                )
            ],
        )
        repo.write_turns(
            neon,
            [
                Turn(
                    review,
                    index,
                    "antigravity",
                    timestamp=(started + timedelta(minutes=8 + index)).isoformat(),
                    model="gemini-4-neon",
                    usage=Usage(14200, 540, 9200),
                    meta={"tags": tags | {"stage": "review"}, "latency_ms": 3700},
                    blocks=[
                        Block(
                            "file_read",
                            SOURCE_TEXT[:6900],
                            "tool",
                            target_path="docs/contracts/cache-prefix.md",
                            token_count=1770,
                        ),
                        Block(
                            "msg",
                            "Verified that the comparison and trace agree on token counts.",
                            "assistant",
                        ),
                    ],
                )
            ],
        )
    repo.complete_run(codex, 0)
    repo.complete_run(neon, 0)


def seed(db: Path) -> None:
    db.touch(exist_ok=False)
    now = datetime.now(UTC).replace(second=0, microsecond=0)
    with closing(connect(db)) as conn:
        repo = Repository(conn)
        for variant in range(8):
            _workflow(repo, variant, now)
        for index in range(9):
            run = repo.upsert_run(
                "proxy",
                f"qwen-{index}",
                f"Qwen background probe {index + 1}",
                meta={"run_kind": "single_turn"},
            )["id"]
            repo.write_turns(
                run,
                [
                    Turn(
                        Session(),
                        0,
                        "openai_chat",
                        timestamp=(now - timedelta(minutes=index)).isoformat(),
                        model="qwen3:8b",
                        usage=Usage(145, 12),
                        blocks=[Block("msg", "One-turn background probe", "user")],
                    )
                ],
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    seed(parser.parse_args().database)
