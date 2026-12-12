"""Create a fresh, synthetic comparison with a cheaper but failed follow-up."""

import json
import sys
from contextlib import closing
from pathlib import Path

from burndiff.demo import seed_demo
from burndiff.ir.db import connect
from burndiff.ir.outcomes import Snapshot
from burndiff.ir.repo import Repository

path = Path(sys.argv[1])
path.touch(exist_ok=False)
with closing(connect(path)) as conn:
    runs = seed_demo(Repository(conn))
    tasks = []
    for day, (version, run) in enumerate(runs.items(), 1):
        conn.execute(
            "UPDATE runs SET meta_json=json_set(meta_json,'$.kandev_task_id',?) WHERE id=?",
            (version, run),
        )
        attempts = [
            {
                "id": session,
                "session_id": session,
                "kind": "work",
                "workflow_id": "demo",
                "workflow_step_id": session,
                "visit": 1,
                "config_revision": version,
                "backend_build": "example",
                "fingerprints": {"tools": str(day) * 64},
                "started_at": f"2026-01-0{day}T00:00:00Z",
                "ended_at": f"2026-01-0{day}T01:00:00Z",
            }
            for (session,) in conn.execute(
                "SELECT source_session_id FROM sessions WHERE run_id=?", (run,)
            )
        ]
        tasks.append({"task_id": version, "revision": 1, "attempts": attempts})
    tasks[0]["verified_release_id"] = "demo-release"
    tasks[1]["state"] = "failed"
    Snapshot.model_validate_json(json.dumps({"tasks": tasks})).save(conn)
    conn.commit()
