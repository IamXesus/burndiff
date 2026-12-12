"""Populate two repeatable, synthetic workflow runs without making API calls."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from .analysis.cache_diff import PreviousCall, analyze_cache
from .analysis.pricing import PricingCatalog, cost_usd, load_pricing
from .ir.models import Session, Turn, Usage
from .ir.repo import Repository
from .ir.scrub import content_text, scrub

FLOW = "kandev-mvp"
_START = datetime(2026, 1, 1, tzinfo=UTC)
_READ = {"name": "read_file", "input_schema": {"type": "object"}}
_UNUSED = {
    "name": "bulk_search",
    "description": "Detailed synthetic search options. " * 120,
    "input_schema": {"type": "object"},
}
_LARGE_READ = (
    "Synthetic configuration entry with defaults and descriptive comments.\n" * 800
)


@dataclass(frozen=True)
class Sample:
    request: dict
    usage: Usage
    seconds: int
    compacted: bool = False


def _user(text: str) -> dict:
    return {"role": "user", "content": text}


def _tool(
    call_id: str, name: str, args: dict, output: str, error: bool = False
) -> list[dict]:
    return [
        {
            "role": "assistant",
            "content": [
                {"type": "tool_use", "id": call_id, "name": name, "input": args},
            ],
        },
        {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": call_id,
                    "content": output,
                    "is_error": error,
                },
            ],
        },
    ]


def _read(result: str) -> list[dict]:
    return _tool("read", "read_file", {"path": "config/example.toml"}, result)


def _requests(history: list[dict], count: int, **prefix) -> list[dict]:
    return [
        {
            **prefix,
            "messages": [
                *history,
                *[_user(f"Check synthetic case {j}.") for j in range(i)],
            ],
        }
        for i in range(count)
    ]


def _original() -> list[tuple[str, str, str, list[Sample]]]:
    usage = Usage(14_000, 160, cache_write_tokens=8000)
    plan = _requests(
        [_user("Plan changes."), *_read(_LARGE_READ)], 6, system="Plan a demo."
    )
    plan[0]["tools"] = [_READ, _UNUSED]
    plan[1]["tools"] = [_UNUSED, _READ]
    for request in plan[2:]:
        request["tools"] = [_READ]
    for request in plan[3:]:
        request["system"] = "Revise the demo plan."
    for request in plan[4:]:
        request["messages"][0] = _user("Plan a rewritten example.")

    history = [_user("Implement the demo."), *_read(_LARGE_READ)]
    commands = [
        _tool(
            f"command-{i}",
            "run_command",
            {"command": "check-fixture"},
            "Process exited with code 1\nOutput:\nFixture check failed."
            if i == 0
            else "Fixture check failed.",
            True,
        )
        for i in range(3)
    ]
    dev = [
        {"messages": [*history, *commands[0]]},
        {"messages": [*history, *commands[0], *commands[1], *commands[2]]},
        {"messages": [_user("Condensed development context.")]},
        {
            "messages": [
                _user("Condensed development context."),
                _user("Check the demo."),
            ]
        },
    ]

    review = [
        {
            "cachedContent": resource,
            "contents": [{"role": "user", "parts": [{"text": "Verify the demo."}]}],
        }
        for resource in ("cachedContents/demo-a", *["cachedContents/demo-b"] * 3)
    ]
    short = _requests(
        [_user("A short synthetic review.")], 2, system="Check the example."
    )
    short[1]["system"] = "Check the revised example."
    return [
        (
            "plan",
            "plan",
            "anthropic",
            [
                Sample(request, usage, sec)
                for request, sec in zip(plan, (0, 10, 20, 30, 40, 400), strict=True)
            ],
        ),
        (
            "dev",
            "dev",
            "anthropic",
            [
                Sample(request, usage, 500 + i * 10, compacted=i == 2)
                for i, request in enumerate(dev)
            ],
        ),
        (
            "review",
            "review",
            "gemini",
            [
                Sample(
                    request, Usage(14_000, 160, 8000 if i % 2 == 0 else 0), 600 + i * 10
                )
                for i, request in enumerate(review)
            ],
        ),
        (
            "review",
            "review-short",
            "anthropic",
            [
                Sample(request, Usage(300, 30), 650 + i * 10)
                for i, request in enumerate(short)
            ],
        ),
    ]


def _improved() -> list[tuple[str, str, str, list[Sample]]]:
    system = "Review the synthetic configuration and summarize changes. " * 35
    result = []
    for stage, count, start in (("plan", 6, 0), ("dev", 4, 500), ("review", 6, 600)):
        history = [_user(f"Run the {stage} stage.")]
        prefix = {"system": system}
        if stage == "plan":
            history += _read("Uses defaults.")
            prefix["tools"] = [_READ]
        requests = _requests(history, count, **prefix)
        samples = [
            Sample(
                request,
                Usage(3200, 100, 2800 if i else 0, 0 if i else 2800),
                start + i * 10,
            )
            for i, request in enumerate(requests)
        ]
        result.append((stage, stage, "anthropic", samples))
    return result


def _capture(
    repo: Repository,
    run_id: int,
    version: str,
    stage: str,
    session_id: str,
    provider: str,
    samples: list[Sample],
    catalog: PricingCatalog,
) -> None:
    model = "claude-sonnet-4" if provider == "anthropic" else "gemini-2.5-flash"
    previous = None
    turns = []
    for index, sample in enumerate(samples):
        timestamp = (_START + timedelta(seconds=sample.seconds)).isoformat()
        tags = {"flow": FLOW, "ver": version, "stage": stage, "run": version}
        request = scrub(sample.request)
        turn = Turn(
            Session(session_id),
            index,
            provider,
            timestamp=timestamp,
            model=model,
            usage=sample.usage,
            is_compaction=sample.compacted,
            req_blob_id=repo.store_blob(request),
            meta={"tags": tags},
            cost_usd=cost_usd(model, sample.usage, catalog=catalog),
        )
        if previous is not None:
            analyze_cache(turn, previous, request, catalog=catalog)
        previous = PreviousCall(sample.usage, timestamp, request, 300, sample.compacted)
        turns.append(turn)
    repo.write_turns(run_id, turns)


def seed_demo(repo: Repository) -> dict[str, int]:
    runs = {}
    catalog = load_pricing()
    with repo.conn:
        repo.conn.execute("BEGIN IMMEDIATE")
        for version, build in (("v1", _original), ("v2", _improved)):
            run = repo.upsert_run("demo", f"{FLOW}:{version}", version)
            run_id = runs[version] = run["id"]
            if run["completed_at"] is not None:
                continue
            repo.conn.execute(
                "UPDATE runs SET meta_json = ? WHERE id = ?",
                (content_text({"tags": {"flow": FLOW, "ver": version}}), run_id),
            )
            for stage, session_id, provider, samples in build():
                _capture(
                    repo, run_id, version, stage, session_id, provider, samples, catalog
                )
            repo.complete_run(run_id, 0)
    return runs
