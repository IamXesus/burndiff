"""Bounded inspection of a separate copy of the upstream byte stream."""

import json
import re
import zlib
from collections.abc import Callable

import ijson
import zstandard

from .providers import ResponseUsage, json_object

REQUEST_LIMIT = 16 * 1024 * 1024
TEE_LIMIT = 4 * 1024 * 1024
_CHUNK = 64 * 1024
_NEWLINE = re.compile(rb"\r\n|\r|\n")


class BoundedBytes:
    def __init__(self, limit: int):
        self.data = bytearray()
        self.limit = limit
        self.truncated = False

    def add(self, data: bytes) -> None:
        available = self.limit - len(self.data)
        self.data.extend(data[:available])
        self.truncated |= len(data) > available


_USAGE_FIELDS = {
    "prompt_tokens",
    "completion_tokens",
    "cached_tokens",
    "input_tokens",
    "output_tokens",
    "reasoning_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
    "ephemeral_5m_input_tokens",
    "ephemeral_1h_input_tokens",
    "promptTokenCount",
    "cachedContentTokenCount",
    "thoughtsTokenCount",
    "candidatesTokenCount",
}
_ID_FIELDS = {"type", "id", "model", "modelVersion", "responseId"}
_USAGE_CONTAINERS = {
    "usage",
    "usageMetadata",
    "prompt_tokens_details",
    "input_tokens_details",
    "output_tokens_details",
    "cache_creation",
}


@ijson.coroutine
def _select_usage(result: dict):
    stack = []
    field = None
    while True:
        event, value = yield
        if event == "map_key":
            field = value
        elif event in ("start_map", "start_array"):
            # An array cannot contribute provider fields at an object path.
            prefix = (*stack[-1], field) if stack else ()
            stack.append(prefix if event == "start_map" else (*prefix, None))
            field = None
        elif event in ("end_map", "end_array"):
            stack.pop()
            field = None
        elif event in ("number", "string") and stack:
            path = stack[-1]
            rest = path[1:] if path and path[0] in ("message", "response") else path
            keep_id = not rest and field in _ID_FIELDS and isinstance(value, str)
            keep_usage = bool(rest) and all(
                part in _USAGE_CONTAINERS for part in rest
            )
            if keep_id or (
                keep_usage and field in _USAGE_FIELDS and type(value) is int
            ):
                node = result
                for part in path:
                    node = node.setdefault(part, {})
                node[field] = value
            field = None


class _UsageEvent:
    """Project usage and IDs even when the SSE event embeds a large response."""

    def __init__(self) -> None:
        self.result: dict = {}
        # Keep the C-extension coroutine graph acyclic: yajl2_c is not GC-tracked.
        self.parser = ijson.basic_parse_coro(_select_usage(self.result))
        self.failed = False

    def feed(self, chunk: bytes) -> None:
        if self.parser is None:
            return
        try:
            self.parser.send(chunk)
        except ijson.JSONError:
            self.failed = True
            self.parser = None

    def finish(self) -> dict | None:
        parser, self.parser = self.parser, None
        if self.failed or parser is None:
            return None
        try:
            parser.close()
        except ijson.JSONError:
            self.failed = True
            return None
        return self.result


class SSE:
    """Frame SSE across chunk boundaries, with a separate live usage parser."""

    def __init__(self, consume: Callable[[dict], None], *, usage_only: bool = False):
        self.consume = consume
        self.usage_only = usage_only
        self.head = bytearray()
        self.line_started = False
        self.data_line = False
        self.trailing_cr = False
        self.event = None

    def feed(self, chunk: bytes) -> None:
        if self.trailing_cr and chunk.startswith(b"\n"):
            chunk = chunk[1:]
        self.trailing_cr = chunk.endswith(b"\r")
        start = 0
        for delimiter in _NEWLINE.finditer(chunk):
            self._append(chunk[start : delimiter.start()])
            self._end_line()
            start = delimiter.end()
        self._append(chunk[start:])

    def _append(self, chunk: bytes) -> None:
        if not self.line_started:
            # At most BOM + "data: " is needed to classify a line.
            needed = 9 - len(self.head)
            self.head.extend(chunk[:needed])
            if len(self.head) < 9:
                return
            self._start_line()
            chunk = chunk[needed:]
        if self.data_line and chunk:
            self.event.feed(chunk) if self.usage_only else self.event.add(chunk)

    def _start_line(self) -> None:
        self.line_started = True
        line = bytes(self.head).removeprefix(b"\xef\xbb\xbf")
        self.data_line = line == b"data" or line.startswith(b"data:")
        if self.data_line:
            if self.event is None:
                self.event = (
                    _UsageEvent() if self.usage_only else BoundedBytes(TEE_LIMIT)
                )
            self._append(line[5:].removeprefix(b" "))

    def _end_line(self) -> None:
        if not (self.line_started or self.head):
            if self.event is not None:
                if self.usage_only:
                    event = self.event.finish()
                else:
                    event = (
                        None if self.event.truncated else json_object(self.event.data)
                    )
                if event:
                    self.consume(event)
                self.event = None
        else:
            if not self.line_started:
                self._start_line()
            if self.data_line:
                self._append(b"\n")
        self.head.clear()
        self.line_started = self.data_line = False


class _Deflate:
    def __init__(self, write: Callable[[bytes], None], gzip: bool):
        self.write = write
        self.gzip = gzip
        self.window = 31 if gzip else 15
        self.decoder = zlib.decompressobj(self.window)
        self.first = not gzip

    def feed(self, chunk: bytes) -> None:
        if self.first:
            self.first = False
            # HTTP deflate is zlib-wrapped, but some upstreams send raw DEFLATE.
            if chunk[0] & 15 != 8:
                self.window = -15
                self.decoder = zlib.decompressobj(self.window)
        while chunk:
            if self.decoder.eof:
                self.decoder = zlib.decompressobj(self.window)
            self.write(self.decoder.decompress(chunk, _CHUNK))
            chunk = self.decoder.unconsumed_tail
            if self.decoder.eof:
                chunk = self.decoder.unused_data
                if chunk and not self.gzip:
                    raise ValueError("Unexpected data after deflate stream")

    def complete(self) -> bool:
        return self.decoder.eof


class _ZstdSink:
    def __init__(self, write: Callable[[bytes], None]):
        self._write = write

    def write(self, data: bytes) -> int:
        self._write(data)
        return len(data)


class _Zstd:
    def __init__(self, write: Callable[[bytes], None]):
        # ZstdDecompressionWriter is not GC-tracked, so keep the sink separate.
        self.writer = zstandard.ZstdDecompressor().stream_writer(
            _ZstdSink(write), write_size=_CHUNK
        )

    def feed(self, chunk: bytes) -> None:
        self.writer.write(chunk)

    def complete(self) -> bool:
        return True


class DecodedBody:
    def __init__(self, coding: str, write: Callable[[bytes], None]):
        self.decoders = []
        self.write = write
        self.failed = False
        for encoding in reversed([item.strip().lower() for item in coding.split(",")]):
            if encoding in ("gzip", "x-gzip", "deflate"):
                decoder = _Deflate(self.write, encoding != "deflate")
            elif encoding == "zstd":
                decoder = _Zstd(self.write)
            elif encoding in ("", "identity"):
                continue
            else:
                self.failed = True
                break
            self.decoders.append(decoder)
            self.write = decoder.feed

    def feed(self, chunk: bytes) -> None:
        if self.failed:
            return
        try:
            for start in range(0, len(chunk), _CHUNK):
                self.write(chunk[start : start + _CHUNK])
        except (ValueError, zlib.error, zstandard.ZstdError):
            self.failed = True

    def complete(self) -> bool:
        return not self.failed and all(decoder.complete() for decoder in self.decoders)


class ResponseCapture:
    def __init__(self, provider: str, encoding: str, event_stream: bool):
        self.body = BoundedBytes(TEE_LIMIT)
        self.usage = ResponseUsage(provider)
        self.sse = SSE(self.usage.consume, usage_only=True) if event_stream else None
        body, sse = self.body, self.sse

        def capture(chunk: bytes) -> None:
            body.add(chunk)
            if sse is not None:
                sse.feed(chunk)

        self.decoder = DecodedBody(encoding, capture)

    def feed(self, raw: bytes) -> None:
        self.decoder.feed(raw)

    def document(self) -> list[dict] | dict | None:
        if self.sse:
            events = []
            SSE(events.append).feed(bytes(self.body.data))
            return events
        if self.body.truncated or not self.decoder.complete():
            return None
        try:
            value = json.loads(self.body.data)
        except (ValueError, RecursionError):
            return None
        if isinstance(value, dict):
            self.usage.consume(value)
            return value
        if self.usage.provider == "gemini" and isinstance(value, list):
            documents = [item for item in value if isinstance(item, dict)]
            for item in documents:
                self.usage.consume(item)
            return documents
        return None
