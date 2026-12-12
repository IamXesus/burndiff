"""Link and persist a completed proxy trace in the canonical IR."""

import json
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from burndiff.analysis.cache_diff import (
    PreviousCall,
    analyze_cache,
    lineage_hashes,
    messages,
)
from burndiff.analysis.pricing import PricingCatalog, cost_usd, load_pricing
from burndiff.ir.classify import (
    Classification,
    classify_proxy_request,
    digest,
    explicit_run_key,
)
from burndiff.ir.configuration import EFFORTS, observation
from burndiff.ir.db import connect
from burndiff.ir.models import Block, Session, Turn, Usage
from burndiff.ir.repo import Repository
from burndiff.ir.scrub import content_text

from .capture import REQUEST_LIMIT, BoundedBytes, DecodedBody, ResponseCapture
from .providers import anthropic_ttl, estimate_chat, json_object
from .secrets import clean
from .tagger import DEFAULT_TAGS

_HISTORY = """
    SELECT t.*, s.source_session_id, s.is_sidechain, r.id AS run_id,
           r.source_key AS run_key, r.meta_json AS run_meta
    FROM turns AS t JOIN sessions AS s ON s.id = t.session_id
    JOIN runs AS r ON r.id = s.run_id
    WHERE r.source = 'proxy'
"""


def _previous(
    conn: sqlite3.Connection, turn: Turn, classification: Classification, run_key: str
) -> tuple[sqlite3.Row | None, bool]:
    session = classification.session_key
    provider = turn.provider
    if session:
        recover_kandev = classification.run_kind == "thread" and not session.startswith(
            "tag:"
        )
        return conn.execute(
            _HISTORY
            + """
            AND s.source_session_id = ?
            AND (r.source_key = ? OR
                 (? AND json_extract(r.meta_json, '$.run_kind') = 'kandev'))
            ORDER BY (r.source_key = ?) DESC, t.id DESC LIMIT 1
            """,
            (session, run_key, recover_kandev, run_key),
        ).fetchone(), False

    if response_id := classification.previous_response_id:
        rows = conn.execute(
            _HISTORY
            + """
            AND t.provider = ? AND json_extract(t.meta_json, '$.response_id_hash') = ?
            AND (r.source_key = ? OR
                 (? AND json_extract(r.meta_json, '$.run_kind') != 'tagged'))
            ORDER BY t.id DESC
            """,
            (
                provider,
                digest(response_id),
                run_key,
                classification.run_kind == "background",
            ),
        )
        best = rows.fetchone()
        if best and any(row["session_id"] != best["session_id"] for row in rows):
            return None, True
        return best, False

    hashes = turn.meta["message_lineage_hashes"]
    if len(hashes) < 2:
        return None, False
    rows = conn.execute(
        _HISTORY + "AND r.source_key = ? AND t.provider = ? ORDER BY t.id DESC",
        (run_key, provider),
    )
    best = None
    depth = 0
    ambiguous = False
    for row in rows:
        meta = json.loads(row["meta_json"] or "{}")
        prefix = meta.get("message_lineage_hashes", [])
        size = len(prefix)
        equal_retry = classification.run_kind != "tagged" and size == len(hashes) > 1
        if (
            depth <= size
            and size
            and (size < len(hashes) or equal_retry)
            and prefix == hashes[:size]
        ):
            if size > depth:
                best, depth, ambiguous = row, size, False
            elif row["session_id"] != best["session_id"]:
                ambiguous = True
    return (None if ambiguous else best), ambiguous


def _sidechain(
    conn: sqlite3.Connection, run_id: int, classification: Classification, turn: Turn
) -> bool:
    session = classification.session_key
    if not (
        turn.model == "gpt-5.6-luna"
        and session
        and session.startswith("pck:")
        and classification.kandev_session_id
    ):
        return False
    return (
        conn.execute(
            """
        SELECT 1 FROM sessions AS s JOIN turns AS t ON t.session_id = s.id
        WHERE s.run_id = ? AND s.is_sidechain = 0
          AND s.source_session_id LIKE 'pck:%' AND s.source_session_id != ?
          AND t.model != 'gpt-5.6-luna'
          AND json_extract(t.meta_json, '$.kandev_session_id') = ?
        LIMIT 1
        """,
            (run_id, session, classification.kandev_session_id),
        ).fetchone()
        is not None
    )


def place_turn(
    repo: Repository,
    turn: Turn,
    classification: Classification,
    run_key: str,
    request: dict | None,
    read_request: Callable[[sqlite3.Row], dict | None],
    catalog: PricingCatalog,
) -> int:
    """Assign a turn and compare its cache with the chosen predecessor."""
    conn = repo.conn
    previous, ambiguous = _previous(conn, turn, classification, run_key)
    meta = turn.meta
    if ambiguous:
        meta["lineage_ambiguous"] = True

    run_meta = {"run_kind": classification.run_kind}
    if classification.run_kind == "tagged":
        run_meta["tags"] = DEFAULT_TAGS | {
            key: meta["tags"][key]
            for key in meta["explicit_keys"]
            if key in DEFAULT_TAGS
        }
    if classification.kandev_task_id and classification.run_kind == "kandev":
        run_meta["kandev_task_id"] = classification.kandev_task_id
    if previous is not None and previous["run_key"] != run_key:
        run_id = previous["run_id"]
        run_meta = json.loads(previous["run_meta"] or "{}")
    else:
        run_id = repo.upsert_run("proxy", run_key, classification.label, meta=run_meta)[
            "id"
        ]
    if classification.label_priority and run_meta.get("run_kind") == "kandev":
        repo.upgrade_run_label(
            run_id, classification.label, classification.label_priority
        )

    meta["run_kind"] = run_meta.get("run_kind", classification.run_kind)
    meta["is_single_turn"] = classification.is_single_turn and previous is None
    prior_meta = json.loads(previous["meta_json"] or "{}") if previous else {}
    for key in ("kandev_task_id", "kandev_session_id"):
        if value := getattr(classification, key) or prior_meta.get(key):
            meta[key] = value
    meta["tags"]["stage"] = classification.stage or prior_meta.get("tags", {}).get(
        "stage", "default"
    )
    if previous is not None:
        meta["previous_turn_id"] = previous["id"]
        turn.session = Session(
            previous["source_session_id"], bool(previous["is_sidechain"])
        )
        turn.turn_index = conn.execute(
            "SELECT MAX(turn_index) + 1 FROM turns WHERE session_id = ?",
            (previous["session_id"],),
        ).fetchone()[0]
        if turn.provider == previous["provider"]:
            old_window = prior_meta.get("codex_window_id")
            window = meta.get("codex_window_id")
            old_length = prior_meta.get("input_length")
            length = classification.input_length
            if turn.provider == "openai_responses":
                turn.is_compaction |= bool(
                    (old_window and window and old_window != window)
                    or (
                        old_length is not None
                        and old_length >= 10
                        and length is not None
                        and length * 2 < old_length
                    )
                )
            analyze_cache(
                turn,
                PreviousCall(
                    Usage(
                        previous["input_tokens"],
                        previous["output_tokens"],
                        previous["cached_read_tokens"],
                        previous["cache_write_tokens"],
                        previous["usage_source"],
                    ),
                    previous["timestamp"],
                    read_request(previous),
                    prior_meta.get("cache_ttl_seconds"),
                    bool(previous["is_compaction"]),
                ),
                request,
                catalog=catalog,
            )
    elif classification.session_key:
        turn.session = Session(
            classification.session_key,
            _sidechain(conn, run_id, classification, turn),
            turn.timestamp,
        )
    return run_id


def _store(
    repo: Repository,
    turn: Turn,
    request: dict | None,
    classification: Classification,
    run_key: str,
    catalog: PricingCatalog,
) -> None:
    def read_request(row: sqlite3.Row) -> dict | None:
        blob_id = row["req_blob_id"]
        return json_object(repo.read_blob(blob_id)) if blob_id is not None else None

    blocks = repo._prepare_blocks(turn)
    with repo.conn:
        # Keep predecessor selection and the adjacent turn insertion serialized.
        repo.conn.execute("BEGIN IMMEDIATE")
        run_id = place_turn(
            repo, turn, classification, run_key, request, read_request, catalog
        )
        if request is not None:
            turn.req_blob_id = repo.store_blob(request)
        repo._write_prepared_turns(run_id, [(turn, blocks)])


def ingest(
    db: Path,
    provider: str,
    path_model: str | None,
    timestamp: datetime,
    tags: dict[str, str],
    status: int,
    request_body: BoundedBytes,
    request_encoding: str,
    capture: ResponseCapture,
    secrets: tuple[str, ...],
    explicit_keys: set[str],
    codex_window_id: str | None,
) -> None:
    decoded = BoundedBytes(REQUEST_LIMIT)
    decoder = DecodedBody(request_encoding, decoded.add)
    if not request_body.truncated:
        decoder.feed(request_body.data)
    request = None
    if not (request_body.truncated or decoded.truncated) and decoder.complete():
        request = json_object(decoded.data)
    safe_request = clean(request, secrets)
    archive_truncated = request_body.truncated or decoded.truncated
    if (
        safe_request is not None
        and len(content_text(safe_request).encode()) > REQUEST_LIMIT
    ):
        archive_truncated = True
        safe_request = None
    hashes = lineage_hashes(provider, safe_request) if safe_request is not None else []
    response = capture.document()
    usage, meta = capture.usage.normalized()
    if usage is None:
        if capture.sse and provider == "openai_chat" and 200 <= status < 300:
            usage = estimate_chat(request or {}, response or [])
        else:
            usage = Usage(source="truncated")
    model = capture.usage.model or (request or {}).get("model") or path_model
    reasoning = (request or {}).get("reasoning")
    effort = reasoning.get("effort") if isinstance(reasoning, dict) else (request or {}).get("reasoning_effort")
    if isinstance(effort, str) and effort in EFFORTS:
        meta["reasoning_effort"] = effort
    if safe_request and (config := observation(safe_request, transcript=False)):
        meta["config_v1"] = config
    model = model if isinstance(model, str) else None
    if provider == "anthropic":
        meta["cache_ttl_seconds"] = anthropic_ttl(request or {}, meta)
    meta.update(
        {
            "tags": clean(tags, secrets),
            "status_code": status,
            "message_lineage_hashes": hashes,
            "request_truncated": archive_truncated,
            "response_truncated": capture.body.truncated
            or not capture.decoder.complete(),
        }
    )
    meta["explicit_keys"] = sorted(explicit_keys)
    if codex_window_id:
        meta["codex_window_id"] = clean(codex_window_id, secrets)
    if capture.usage.response_id:
        meta["response_id_hash"] = digest(capture.usage.response_id)
    blocks = []
    if safe_request is not None:
        history = messages(provider, safe_request)
        if history:
            blocks.append(Block("request", history[-1]))
    if response:
        blocks.append(Block("response", clean(response, secrets), role="assistant"))
    catalog = load_pricing()
    safe_model = clean(model, secrets)
    explicit_tags = {key: meta["tags"][key] for key in explicit_keys}
    # Explicit session IDs are hashed before redaction to preserve their identity.
    if "session" in explicit_tags:
        explicit_tags["session"] = tags["session"]
    classification = classify_proxy_request(
        provider, {**(safe_request or {}), "model": safe_model}, explicit_tags
    )
    run_key = (
        explicit_run_key(tags)
        if classification.run_kind == "tagged"
        else classification.run_key
    )
    if safe_request is not None:
        meta["input_length"] = classification.input_length
    turn = Turn(
        Session(str(uuid4()), started_at=timestamp.isoformat()),
        0,
        provider,
        source_turn_id=clean(capture.usage.response_id, secrets),
        timestamp=timestamp.isoformat(),
        model=safe_model,
        is_compaction=classification.has_compaction_item,
        usage=usage,
        blocks=blocks,
        meta=meta,
        cost_usd=cost_usd(model, usage, meta.get("cache_write_1h_tokens", 0), catalog),
    )
    from burndiff.ir.packing import image_metadata
    from burndiff.web.storage import Storage

    fresh = not db.expanduser().exists()
    if Storage(db.expanduser()).policy.image_metadata:
        safe_request = image_metadata(safe_request)
        for block in turn.blocks:
            block.content = image_metadata(block.content)
    with closing(connect(db)) as conn:
        if fresh:
            from burndiff.ir.packing import enable

            enable(conn)
        _store(Repository(conn), turn, safe_request, classification, run_key, catalog)
