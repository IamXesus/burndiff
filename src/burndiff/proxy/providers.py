"""Provider routes, request metadata and normalized response usage."""

import json
import re
from dataclasses import dataclass, field

from burndiff.analysis.cache_diff import messages
from burndiff.ir.models import Usage
from burndiff.ir.scrub import content_text
from burndiff.ir.tokens import count_tokens

_ROUTES = {
    "/v1/chat/completions": ("openai_chat", "https://api.openai.com"),
    "/v1/responses": ("openai_responses", "https://api.openai.com"),
    "/v1/messages": ("anthropic", "https://api.anthropic.com"),
}
_GEMINI = re.compile(
    r"/v1(?:beta)?/models/([^/:]+):(generateContent|streamGenerateContent)"
)


def route(path: str) -> tuple[str, str, str | None] | None:
    if path in _ROUTES:
        provider, origin = _ROUTES[path]
        return provider, origin, None
    if match := _GEMINI.fullmatch(path):
        return "gemini", "https://generativelanguage.googleapis.com", match[1]
    return None


def json_object(data: bytes) -> dict | None:
    try:
        value = json.loads(data)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def _object(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _count(value: object) -> int:
    # Preserve room for separately billed token counters in SQLite.
    return value if type(value) is int and 0 <= value <= (2**63 - 1) // 3 else 0


def _string(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


@dataclass
class ResponseUsage:
    provider: str
    model: str | None = None
    response_id: str | None = None
    counts: dict = field(default_factory=dict)

    def consume(self, data: dict) -> None:
        match self.provider:
            case "openai_chat":
                self._record(data, data.get("usage"))
            case "openai_responses":
                event = data.get("type")
                if event == "response.completed":
                    response = _object(data.get("response"))
                    self._record(response, response.get("usage"))
                elif event == "response.created":
                    self._record(_object(data.get("response")), None)
                elif event in (None, "response"):
                    self._record(data, data.get("usage"))
            case "anthropic":
                event = data.get("type")
                if event == "message_start":
                    message = _object(data.get("message"))
                    self._record(message, message.get("usage"))
                elif event in (None, "message", "message_delta"):
                    self._record(data, data.get("usage"))
            case "gemini":
                self.model = _string(data.get("modelVersion")) or self.model
                self.response_id = _string(data.get("responseId")) or self.response_id
                self.counts.update(_object(data.get("usageMetadata")))

    def _record(self, data: dict, counts: object) -> None:
        self.model = _string(data.get("model")) or self.model
        self.response_id = _string(data.get("id")) or self.response_id
        self.counts.update(_object(counts))

    def normalized(self) -> tuple[Usage | None, dict]:
        fields = self.counts
        if not fields:
            return None, {}
        meta = {}
        written = 0
        match self.provider:
            case "openai_chat":
                total = _count(fields.get("prompt_tokens"))
                cached = _count(
                    _object(fields.get("prompt_tokens_details")).get("cached_tokens")
                )
                output = _count(fields.get("completion_tokens"))
            case "openai_responses":
                total = _count(fields.get("input_tokens"))
                cached = _count(
                    _object(fields.get("input_tokens_details")).get("cached_tokens")
                )
                output = _count(fields.get("output_tokens"))
                details = _object(fields.get("output_tokens_details"))
                meta["reasoning_tokens"] = _count(details.get("reasoning_tokens"))
            case "anthropic":
                cached = _count(fields.get("cache_read_input_tokens"))
                split = _object(fields.get("cache_creation"))
                write_5m = _count(split.get("ephemeral_5m_input_tokens"))
                write_1h = _count(split.get("ephemeral_1h_input_tokens"))
                written = max(
                    _count(fields.get("cache_creation_input_tokens")),
                    write_5m + write_1h,
                )
                uncached = _count(fields.get("input_tokens"))
                total = min(uncached + cached + written, 2**63 - 1)
                written = min(written, total - cached)
                output = _count(fields.get("output_tokens"))
                meta["cache_write_1h_tokens"] = write_1h
                meta["cache_write_5m_tokens"] = max(0, written - write_1h)
            case "gemini":
                total = _count(fields.get("promptTokenCount"))
                cached = _count(fields.get("cachedContentTokenCount"))
                meta["reasoning_tokens"] = _count(fields.get("thoughtsTokenCount"))
                output = (
                    _count(fields.get("candidatesTokenCount"))
                    + meta["reasoning_tokens"]
                )
            case _:
                raise ValueError("Unknown provider")

        if cached > total:
            return Usage(total, output, total, written, source="truncated"), meta
        return Usage(total, output, cached, written), meta


def anthropic_ttl(request: dict, meta: dict) -> int:
    # Mixed 5m/1h writes have a short and a long window. Use the long
    # window for attributing loss of the entire baseline to expiration.
    if meta.get("cache_write_1h_tokens"):
        return 3600

    def long_cache(value: object) -> bool:
        if isinstance(value, dict):
            return _object(value.get("cache_control")).get("ttl") == "1h" or any(
                long_cache(item) for item in value.values()
            )
        return isinstance(value, list) and any(long_cache(item) for item in value)

    return 3600 if long_cache(request) else 300


def estimate_chat(request: dict, events: list[dict]) -> Usage:
    prompt = [
        item.get("content") if isinstance(item, dict) else item
        for item in messages("openai_chat", request)
    ]
    if request.get("tools"):
        prompt.append(request["tools"])
    outputs: dict[int, list[str]] = {}
    for event in events:
        for index, choice in enumerate(event.get("choices") or []):
            choice = _object(choice)
            delta = _object(choice.get("delta"))
            output = outputs.setdefault(_count(choice.get("index", index)), [])
            if text := _string(delta.get("content")):
                output.append(text)
            if calls := delta.get("tool_calls"):
                output.append(content_text(calls))
    return Usage(
        input_tokens=sum(count_tokens(content_text(item)) for item in prompt if item),
        output_tokens=sum(
            count_tokens("".join(parts)) for parts in outputs.values() if parts
        ),
        source="estimated",
    )
