import gzip
import json

import pytest

from burndiff.ir import tokens
from burndiff.ir.models import Usage
from burndiff.proxy.capture import ResponseCapture
from burndiff.proxy.providers import ResponseUsage, anthropic_ttl, estimate_chat, route


@pytest.mark.parametrize(
    ("path", "provider", "origin", "model"),
    [
        ("/v1/chat/completions", "openai_chat", "https://api.openai.com", None),
        ("/v1/responses", "openai_responses", "https://api.openai.com", None),
        ("/v1/messages", "anthropic", "https://api.anthropic.com", None),
        (
            "/v1beta/models/gemini-2.5-flash:streamGenerateContent",
            "gemini",
            "https://generativelanguage.googleapis.com",
            "gemini-2.5-flash",
        ),
        (
            "/v1/models/gemini-2.5-flash:generateContent",
            "gemini",
            "https://generativelanguage.googleapis.com",
            "gemini-2.5-flash",
        ),
    ],
)
def test_official_provider_routes(path, provider, origin, model):
    assert route(path) == (provider, origin, model)
    assert route("//unrecognized.invalid/v1/messages") is None


def test_openai_responses_completed_usage_via_split_gzip_sse():
    capture = ResponseCapture("openai_responses", "gzip", True)
    event = {
        "type": "response.completed",
        "response": {
            "id": "resp_synthetic",
            "model": "gpt-4.1",
            "usage": {
                "input_tokens": 4096,
                "input_tokens_details": {"cached_tokens": 2048},
                "output_tokens": 301,
                "output_tokens_details": {"reasoning_tokens": 123},
            },
        },
    }
    payload = (
        b"\xef\xbb\xbf: heartbeat\r\n\r\ndata: "
        + json.dumps(event).encode()
        + b"\r\n\r\n"
    )
    compressed = gzip.compress(payload)
    for byte in compressed:
        capture.feed(bytes([byte]))
    assert capture.document() == [event]
    assert capture.usage.normalized() == (
        Usage(4096, 301, 2048),
        {"reasoning_tokens": 123},
    )
    assert capture.usage.response_id == "resp_synthetic"
    assert capture.usage.model == "gpt-4.1"


def test_anthropic_merges_start_delta_and_tracks_write_ttl():
    result = ResponseUsage("anthropic")
    result.consume(
        {
            "type": "message_start",
            "message": {
                "id": "msg_synthetic",
                "usage": {
                    "input_tokens": 20_000,
                    "cache_read_input_tokens": 16_000,
                    "cache_creation_input_tokens": 4000,
                    "output_tokens": 1,
                    "cache_creation": {
                        "ephemeral_5m_input_tokens": 1000,
                        "ephemeral_1h_input_tokens": 3000,
                    },
                },
            },
        }
    )
    result.consume({"type": "message_delta", "usage": {"output_tokens": 301}})
    usage, meta = result.normalized()
    assert usage == Usage(40_000, 301, 16_000, 4000)
    assert meta == {"cache_write_5m_tokens": 1000, "cache_write_1h_tokens": 3000}
    assert anthropic_ttl({}, meta) == 3600
    assert (
        anthropic_ttl(
            {"tools": [{"cache_control": {"type": "ephemeral", "ttl": "1h"}}]}, {}
        )
        == 3600
    )
    assert anthropic_ttl({}, {}) == 300


@pytest.mark.parametrize("kind", ["object", "array", "sse"])
def test_gemini_usage_from_object_array_or_alt_sse(kind):
    event = {
        "modelVersion": "gemini-2.5-flash",
        "usageMetadata": {
            "promptTokenCount": 2048,
            "cachedContentTokenCount": 1024,
            "candidatesTokenCount": 128,
            "thoughtsTokenCount": 64,
        },
    }
    source = {"object": event, "array": [{"candidates": []}, event], "sse": event}[kind]
    raw = json.dumps(source).encode()
    capture = ResponseCapture("gemini", "", kind == "sse")
    capture.feed(b"data: " + raw + b"\n\n" if kind == "sse" else raw)
    capture.document()
    assert capture.usage.normalized() == (
        Usage(2048, 192, 1024),
        {"reasoning_tokens": 64},
    )


def test_chat_usage_keeps_total_and_estimates_offline_if_missing(monkeypatch):
    monkeypatch.setenv("TIKTOKEN_CACHE_DIR", "")
    tokens._encoding.cache_clear()
    try:
        usage = ResponseUsage("openai_chat")
        all_counts = {
            "prompt_tokens": 8000,
            "completion_tokens": 32,
            "prompt_tokens_details": {"cached_tokens": 4096},
        }
        usage.consume({"usage": None})
        assert usage.normalized() == (None, {})
        request = {"messages": [{"role": "user", "content": "abcdefghijklmnop"}]}
        events = [
            {"choices": [{"index": 0, "delta": {"content": text}}]}
            for text in ("abc", "defghijklm")
        ]
        assert estimate_chat(request, events) == Usage(4, 3, source="estimated")
        usage.consume({"usage": all_counts})
        assert usage.normalized() == (Usage(8000, 32, 4096), {})
    finally:
        tokens._encoding.cache_clear()


def test_responses_usage_inside_final_event_larger_than_tee():
    from burndiff.proxy.capture import TEE_LIMIT

    capture = ResponseCapture("openai_responses", "", True)
    chunks = [
        b'data: {"type":"response.completed","response":{"output":[{"text":"',
        b"x" * (TEE_LIMIT + 10),
        b'"}],"id":"resp_long","usage":{"input_tokens":1999,"output_tokens":1499}}}\n\n',
    ]
    for chunk in chunks:
        capture.feed(chunk)
    assert capture.body.truncated
    assert len(capture.body.data) == TEE_LIMIT
    assert capture.document() == []
    assert capture.usage.response_id == "resp_long"
    assert capture.usage.normalized()[0] == Usage(1999, 1499)
