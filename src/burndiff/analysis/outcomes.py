"""Attribute unique calls before aggregating roots; findings are annotations only."""

from collections import Counter, defaultdict
from datetime import datetime

from burndiff.ir.classify import identity
from burndiff.ir.outcomes import Snapshot, Task

from .pricing import load_pricing, resolve_turn_cost
from .quadratic import TURN_IDENTITY_SQL, dedupe_run_turns


def _ancestry(tasks, task_id):
    chain = []
    while task_id:
        if task_id in chain:
            return min(chain[chain.index(task_id) :]), len(chain), "cycle"
        if task_id not in tasks:
            return chain[-1], len(chain) - 1, "missing_parent"
        chain.append(task_id)
        task_id = tasks[task_id].parent_id
    conflict = any(tasks[key].root_id not in (None, chain[-1]) for key in chain)
    return chain[-1], len(chain) - 1, "root_mismatch" if conflict else None


def _cost(calls):
    priced = [call["usd"] for call in calls if call["usd"] is not None]
    return {
        "calls": len(calls),
        "priced": len(priced),
        "known_usd": sum(priced) if priced else None,
    }


def _calls(conn, tasks):
    rows = conn.execute(f"""
        SELECT t.id, t.session_id, t.turn_index, t.req_blob_id, t.provider, t.model, t.timestamp,
          t.input_tokens, t.output_tokens, t.cached_read_tokens, t.cache_write_tokens,
          t.usage_source, t.cost_usd, {TURN_IDENTITY_SQL}, s.run_id, s.source_session_id,
          coalesce(json_extract(t.meta_json,'$.cache_write_1h_tokens'),0) cache_write_1h,
          coalesce(json_extract(t.meta_json,'$.kandev_task_id'),
                   json_extract(t.meta_json,'$.tags.kandev_task_id'),
                   json_extract(r.meta_json,'$.kandev_task_id')) task,
          coalesce(json_extract(t.meta_json,'$.kandev_session_id'),
                   json_extract(t.meta_json,'$.tags.kandev_session_id'),
                   json_extract(r.meta_json,'$.tags.kandev_session_id')) session,
          json_extract(t.meta_json,'$.reasoning_effort') effort
        FROM turns t JOIN sessions s ON s.id=t.session_id JOIN runs r ON r.id=s.run_id
        WHERE r.completed_at IS NOT NULL OR r.source='proxy' ORDER BY t.id
    """)
    sessions = defaultdict(set)
    for task in tasks.values():
        for attempt in task.attempts:
            sessions[attempt.session_id].add(task.task_id)
    catalog = load_pricing()
    seen = set()
    for row in dedupe_run_turns(rows):
        response = identity(row["provider_response_id"])
        if row["source"] in ("proxy", "claude"):
            response = identity(row["source_turn_id"])
        if response:
            if response in seen:
                continue
            seen.add(response)
        session = identity(row["session"]) or row["source_session_id"]
        task_id = identity(row["task"])
        if not task_id and len(sessions[session]) == 1:
            task_id = next(iter(sessions[session]))
        call = {
            "run_id": row["run_id"],
            "session_id": row["session_id"],
            "turn_id": row["id"],
            "model": row["model"],
            "effort": identity(row["effort"]),
            "usd": resolve_turn_cost(row, catalog),
        }
        yield task_id, session, response, row["timestamp"], call


def _match(attempts, session, response, timestamp):
    candidates = [attempt for attempt in attempts if attempt.session_id == session]
    exact = [attempt for attempt in candidates if response in attempt.response_ids]
    if exact:
        return exact[0].id if len(exact) == 1 else None
    candidates = [attempt for attempt in candidates if not attempt.response_ids]
    if len(candidates) > 1 and timestamp:
        try:
            instant = datetime.fromisoformat(timestamp)
        except ValueError:
            return None
        if instant.tzinfo and all(
            item.started_at and item.ended_at for item in candidates
        ):
            candidates = [
                item
                for item in candidates
                if item.started_at <= instant < item.ended_at
            ]
    return candidates[0].id if len(candidates) == 1 else None


def report(conn):
    snapshot = Snapshot.load(conn)
    tasks = {task.task_id: task for task in snapshot.tasks}
    linked = defaultdict(list)
    for request in snapshot.gitlab:
        for key in set(request.task_ids):
            linked[key].append(request.model_dump(exclude={"task_ids"}))
    calls = defaultdict(list)
    unlinked = []
    for key, session, response, timestamp, call in _calls(conn, tasks):
        if not key:
            unlinked.append(call)
            continue
        if key not in tasks:
            tasks[key] = Task.model_construct(task_id=key, revision=1)
        attempt_id = _match(tasks[key].attempts, session, response, timestamp)
        calls[key, attempt_id].append(call)

    trees = {}
    children = Counter(item.parent_id for item in tasks.values())
    for key, task in tasks.items():
        root, depth, issue = _ancestry(tasks, key)
        tree = trees.setdefault(
            root, {"root_id": root, "issues": set(), "tasks": [], "state": "unknown"}
        )
        if issue:
            tree["issues"].add(issue)
        if task.expected_children and children[key] < task.expected_children:
            tree["issues"].add("missing_calls")
            tree["issues"].add("missing_children")
        attempts = []
        for attempt in task.attempts:
            items = calls[key, attempt.id]
            if not items or (
                attempt.response_ids and len(items) < len(set(attempt.response_ids))
            ):
                tree["issues"].add("missing_calls")
            if not all(
                (
                    attempt.workflow_id,
                    attempt.workflow_step_id,
                    attempt.config_revision,
                    attempt.visit,
                    attempt.backend_build,
                )
            ):
                tree["issues"].add("partial_metadata")
            attempts.append(
                dict(
                    **attempt.model_dump(mode="json"), invocations=items, **_cost(items)
                )
            )
        if not attempts or calls[key, None]:
            tree["issues"].add("partial_metadata")
            items = calls[key, None]
            if not items:
                tree["issues"].add("missing_calls")
            attempts.append(
                dict(id=None, kind="unknown", invocations=items, **_cost(items))
            )
        tree["tasks"].append(
            {
                "task_id": key,
                "parent_id": task.parent_id,
                "package": task.package,
                "depth": depth,
                "gitlab": linked[key],
                "attempts": attempts,
                **_cost([call for visit in attempts for call in visit["invocations"]]),
            }
        )

    cohorts = defaultdict(list)
    counts = defaultdict(int)
    incomplete = False
    for root, tree in trees.items():
        task = tasks[root]
        if not tree["issues"].intersection(
            {"cycle", "missing_parent", "root_mismatch"}
        ):
            if task.verified_release_id:
                tree.update(state="delivered", release=task.verified_release_id)
            elif task.state in ("pending", "failed"):
                tree["state"] = task.state
        tree["tasks"].sort(
            key=lambda node: (node["depth"], node["package"] or 0, node["task_id"])
        )
        visits = [visit for node in tree["tasks"] for visit in node["attempts"]]
        items = [call for visit in visits for call in visit["invocations"]]
        if any(not call["model"] or not call["effort"] for call in items):
            tree["issues"].add("partial_metadata")
        returns = [
            call
            for visit in visits
            if visit["kind"] == "return"
            for call in visit["invocations"]
        ]
        tree.update(
            **_cost(items),
            returns=_cost(returns),
            elapsed_seconds=None,
            release_seconds=None,
        )
        intervals = [
            visit for node in tree["tasks"] for visit in tasks[node["task_id"]].attempts
        ]
        if (
            tree["state"] == "delivered"
            and task.verified_release_at
            and "missing_children" not in tree["issues"]
            and len(intervals) == len(visits)
            and intervals
            and all(visit.started_at for visit in intervals)
        ):
            start = min(visit.started_at for visit in intervals)
            if start <= task.verified_release_at:
                tree["release_seconds"] = (
                    task.verified_release_at - start
                ).total_seconds()
        if (
            "missing_children" not in tree["issues"]
            and len(intervals) == len(visits)
            and intervals
            and all(visit.started_at and visit.ended_at for visit in intervals)
        ):
            tree["elapsed_seconds"] = (
                max(visit.ended_at for visit in intervals)
                - min(visit.started_at for visit in intervals)
            ).total_seconds()
        if tree["priced"] < tree["calls"]:
            tree["issues"].add("missing_price")
        if not items:
            tree["issues"].add("missing_calls")
        tree["issues"] = sorted(tree["issues"])
        state = tree["state"]
        counts[state] += 1
        if state in ("delivered", "failed"):
            incomplete |= bool(
                {"missing_price", "missing_calls"}.intersection(tree["issues"])
            )
            cohorts["closed"].extend(items)
        else:
            cohorts[state].extend(items)
    closed = _cost(cohorts["closed"])
    delivered = counts["delivered"]
    return {
        "trees": list(trees.values()),
        "closed": closed,
        "delivered": delivered,
        "failed": counts["failed"],
        "pending": dict(roots=counts["pending"], **_cost(cohorts["pending"])),
        "unknown": dict(roots=counts["unknown"], **_cost(cohorts["unknown"])),
        "unlinked": _cost(unlinked),
        "unlinked_mrs": sum(
            not any(key in tasks for key in mr.task_ids) for mr in snapshot.gitlab
        ),
        "per_delivery_usd": closed["known_usd"] / delivered
        if delivered and not incomplete
        else None,
    }
