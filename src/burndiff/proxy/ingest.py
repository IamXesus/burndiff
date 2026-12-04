"""Link and persist a completed proxy trace in the canonical IR."""

import hashlib
import json
import sqlite3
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
from burndiff.ir.db import connect
from burndiff.ir.models import Block, Session, Turn, Usage
from burndiff.ir.repo import Repository
from burndiff.ir.scrub import content_text

from .capture import REQUEST_LIMIT, BoundedBytes, DecodedBody, ResponseCapture
from .providers import anthropic_ttl, estimate_chat, json_object
from .secrets import clean


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8", errors="replace")).hexdigest()


def _previous(
    conn: sqlite3.Connection,
    run_id: int,
    explicit: str | None,
    turn: Turn,
    response_id: str | None,
    hashes: list[str],
) -> tuple[sqlite3.Row | None, bool]:
    select = """
        SELECT t.*, s.source_session_id
        FROM turns AS t JOIN sessions AS s ON s.id = t.session_id
        WHERE s.run_id = ?
    """
    if explicit:
        return conn.execute(
            select + "AND s.source_session_id = ? ORDER BY t.turn_index DESC LIMIT 1",
            (run_id, explicit),
        ).fetchone(), False

    candidates = conn.execute(select + "AND t.provider = ?", (run_id, turn.provider))
    best = None
    depth = 0
    ambiguous = False
    response_key = _digest(response_id) if response_id else None
    for row in candidates:
        meta = json.loads(row["meta_json"] or "{}")
        if response_key:
            if meta.get("response_id_hash") != response_key:
                continue
            if best is not None:
                return None, True
            best = row
            continue

        prefix = meta.get("message_lineage_hashes", [])
        size = len(prefix)
        if depth <= size < len(hashes) and size and prefix == hashes[:size]:
            if size > depth:
                best, depth, ambiguous = row, size, False
            else:
                ambiguous = True
    return (None if ambiguous else best), ambiguous


def _store(
    repo: Repository,
    tags: dict[str, str],
    turn: Turn,
    request: dict | None,
    response_id: str | None,
    hashes: list[str],
    catalog: PricingCatalog | None = None,
) -> None:
    scope = {k: v for k, v in tags.items() if k != "session"}
    explicit = "tag:" + _digest(tags["session"]) if "session" in tags else None
    conn = repo.conn
    with conn:
        # Keep predecessor selection and the adjacent turn insertion serialized
        # across processes using the same SQLite file.
        conn.execute("BEGIN IMMEDIATE")
        run = repo.upsert_run(
            "proxy", _digest(content_text(scope)), turn.meta["tags"]["run"]
        )
        previous, ambiguous = _previous(
            conn, run["id"], explicit, turn, response_id, hashes
        )
        if ambiguous:
            turn.meta["lineage_ambiguous"] = True
        if previous is not None:
            turn.meta["previous_turn_id"] = previous["id"]
            turn.session = Session(previous["source_session_id"])
            # A branch can refer to an older call. Always append to its session.
            turn.turn_index = conn.execute(
                "SELECT MAX(turn_index) + 1 FROM turns WHERE session_id = ?",
                (previous["session_id"],),
            ).fetchone()[0]
            prev_request = None
            if (
                previous["req_blob_id"] is not None
                and previous["provider"] == turn.provider
            ):
                prev_request = json_object(repo.read_blob(previous["req_blob_id"]))
            prev_meta = json.loads(previous["meta_json"] or "{}")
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
                    prev_request,
                    prev_meta.get("cache_ttl_seconds"),
                    bool(previous["is_compaction"]),
                ),
                request,
                catalog=catalog,
            )
        elif explicit:
            turn.session = Session(explicit, started_at=turn.timestamp)
        if request is not None:
            turn.req_blob_id = repo.store_blob(request)
        repo.write_turns(run["id"], [turn])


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
    if capture.usage.response_id:
        meta["response_id_hash"] = _digest(capture.usage.response_id)
    blocks = []
    if safe_request is not None:
        history = messages(provider, safe_request)
        if history:
            blocks.append(Block("request", history[-1]))
    if response:
        blocks.append(Block("response", clean(response, secrets), role="assistant"))
    catalog = load_pricing()
    turn = Turn(
        Session(str(uuid4()), started_at=timestamp.isoformat()),
        0,
        provider,
        source_turn_id=clean(capture.usage.response_id, secrets),
        timestamp=timestamp.isoformat(),
        model=clean(model, secrets),
        is_compaction=provider == "openai_responses"
        and any(
            isinstance(item, dict) and item.get("type") == "compaction"
            for item in messages(provider, request or {})
        ),
        usage=usage,
        blocks=blocks,
        meta=meta,
        cost_usd=cost_usd(model, usage, meta.get("cache_write_1h_tokens", 0), catalog),
    )
    previous_response_id = (request or {}).get("previous_response_id")
    with closing(connect(db)) as conn:
        _store(
            Repository(conn),
            tags,
            turn,
            safe_request,
            previous_response_id
            if provider == "openai_responses" and isinstance(previous_response_id, str)
            else None,
            hashes,
            catalog,
        )
