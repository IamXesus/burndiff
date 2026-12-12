"""Versioned, allow-listed execution snapshots, never Kandev's current settings."""

import json
import sqlite3
from collections import Counter
from pathlib import Path
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from .watch_batch import MAX_INGEST_BYTES

Key = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_:.@+/-]{1,180}$")]
Number = Annotated[int, Field(gt=0, le=2**63 - 1)]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
SIDECAR = Path("~/.burndiff/local/kandev.json")


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Fingerprints(Record):
    instructions: Digest | None = None
    skills: Digest | None = None
    tools: Digest | None = None
    delegation: Digest | None = None


class Attempt(Record):
    id: Key
    session_id: Key
    kind: Literal[
        "plan", "work", "review", "return", "retry", "qa", "release", "unknown"
    ] = "unknown"
    workflow_id: Key | None = None
    workflow_version: Key | None = None
    fingerprints: Fingerprints | None = None
    config_revision: Key | None = None
    workflow_step_id: Key | None = None
    visit: Number | None = None
    backend_build: Key | None = None
    configured_model: Key | None = None
    configured_effort: Key | None = None
    return_reason: Literal["finding", "qa", "manual", "other"] | None = None
    finding_ids: list[Key] = Field(default_factory=list)
    response_ids: list[Key] = Field(default_factory=list)
    started_at: AwareDatetime | None = None
    ended_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def chronological(self):
        if self.started_at and self.ended_at and self.ended_at < self.started_at:
            raise ValueError("Invalid execution interval")
        return self


class Task(Record):
    task_id: Key
    revision: Number
    parent_id: Key | None = None
    root_id: Key | None = None
    package: Number | None = None
    expected_children: int | None = Field(default=None, ge=0)
    state: Literal["pending", "failed", "done", "unknown"] = "unknown"
    verified_release_id: Key | None = None
    verified_release_at: AwareDatetime | None = None
    attempts: list[Attempt] = Field(default_factory=list)

    @model_validator(mode="after")
    def distinct(self):
        if len({attempt.id for attempt in self.attempts}) != len(self.attempts):
            raise ValueError("Duplicate attempt")
        return self


class MergeRequest(Record):
    project_id: Number
    iid: Number
    revision: Number
    state: Literal["opened", "closed", "merged", "locked", "unknown"]
    task_ids: list[Key] = Field(min_length=1)


def _historical_task(entry):
    task = entry["task"]
    transitions = {str(item["id"]): item for item in entry.get("transitions", [])}
    attempts = []
    for turn in entry["turns"]:
        if turn["task_id"] != task["id"]:
            raise ValueError("Foreign turn")
        stamp = turn.get("metadata") or {}
        step = stamp.get("workflow_step_id_at_start")
        transition = transitions.get(
            str(stamp.get("workflow_step_transition_id_at_start"))
        )
        workflow = None
        visit = None
        if transition and step and transition.get("to_workflow_step_id") == step:
            workflow = transition.get("to_workflow_id")
            if entry.get("complete_history") is True:
                visit = sum(
                    item.get("to_workflow_step_id") == step
                    and int(key) <= int(transition["id"])
                    for key, item in transitions.items()
                )
        attempts.append(
            {
                "id": turn["id"],
                "session_id": turn["session_id"],
                "started_at": turn.get("started_at"),
                "ended_at": turn.get("completed_at"),
                "workflow_step_id": step,
                "workflow_id": workflow,
                "visit": visit,
            }
        )
    return {
        "task_id": task["id"],
        "parent_id": task.get("parent_id"),
        "revision": entry["revision"],
        "attempts": attempts,
    }


class Snapshot(Record):
    tasks: list[Task] = Field(default_factory=list)
    gitlab: list[MergeRequest] = Field(default_factory=list)

    @classmethod
    def read(cls, path: Path):
        path = path.expanduser()
        if not path.is_file():
            raise ValueError("Metadata unavailable")
        with path.open("rb") as stream:
            data = stream.read(MAX_INGEST_BYTES + 1)
        if len(data) > MAX_INGEST_BYTES:
            raise ValueError("Metadata too large")
        try:
            raw = json.loads(data)
        except RecursionError:
            raise ValueError("Invalid execution history") from None
        if isinstance(raw, dict) and "history" in raw:
            try:
                raw.setdefault("tasks", []).extend(
                    _historical_task(item) for item in raw.pop("history")
                )
                data = json.dumps(raw)
            except (AttributeError, TypeError, KeyError, OverflowError):
                raise ValueError("Invalid execution history") from None
        return cls.model_validate_json(data)

    def matching(self, pairs):
        tasks = {item.task_id: item for item in self.tasks}
        selected = set()
        for task in self.tasks:
            if not any(
                (task.task_id, attempt.session_id) in pairs for attempt in task.attempts
            ):
                continue
            key = task.task_id
            while key in tasks and key not in selected:
                selected.add(key)
                key = tasks[key].parent_id
        children = Counter(item.parent_id for item in self.tasks)
        return Snapshot(
            tasks=[
                item.model_copy(
                    update={
                        "expected_children": max(
                            item.expected_children or 0, children[item.task_id]
                        )
                    }
                )
                for item in self.tasks
                if item.task_id in selected
            ],
            gitlab=[
                mr.model_copy(update={"task_ids": links})
                for mr in self.gitlab
                if (links := [key for key in mr.task_ids if key in selected])
            ],
        )

    def save(self, conn: sqlite3.Connection):
        with conn:
            conn.executemany(
                """INSERT INTO outcome_snapshots VALUES (?, ?, ?)
                ON CONFLICT(identity) DO UPDATE SET revision=excluded.revision,
                payload=excluded.payload WHERE excluded.revision > revision""",
                [
                    (
                        f"task:{item.task_id}"
                        if isinstance(item, Task)
                        else f"mr:{item.project_id}:{item.iid}",
                        item.revision,
                        item.model_dump_json(exclude_none=True),
                    )
                    for item in [*self.tasks, *self.gitlab]
                ],
            )

    @classmethod
    def load(cls, conn: sqlite3.Connection):
        result = cls()
        if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name='outcome_snapshots'"
        ).fetchone():
            for key, payload in conn.execute(
                "SELECT identity,payload FROM outcome_snapshots ORDER BY identity"
            ):
                if key.startswith("task:"):
                    result.tasks.append(Task.model_validate_json(payload))
                else:
                    result.gitlab.append(MergeRequest.model_validate_json(payload))
        return result
