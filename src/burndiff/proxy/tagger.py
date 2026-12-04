"""Resolve trace tags while keeping routing bytes and upstream headers intact."""

from collections.abc import Mapping
from urllib.parse import unquote_to_bytes

TAG_PREFIX = b"x-burndiff-"
DEFAULT_TAGS = {
    "flow": "default",
    "ver": "default",
    "stage": "default",
    "run": "default",
}
_TAGS = {*DEFAULT_TAGS, "session"}


def tag_request(
    raw_path: bytes,
    headers: list[tuple[bytes, bytes]],
    defaults: Mapping[str, str] = DEFAULT_TAGS,
) -> tuple[bytes, list[tuple[bytes, bytes]], dict[str, str]]:
    path, forwarded, tags, _ = parse_tags(raw_path, headers, defaults)
    return path, forwarded, tags


def parse_tags(
    raw_path: bytes,
    headers: list[tuple[bytes, bytes]],
    defaults: Mapping[str, str] = DEFAULT_TAGS,
) -> tuple[bytes, list[tuple[bytes, bytes]], dict[str, str], set[str]]:
    tags = dict(defaults)
    explicit_keys = set()
    forwarded = []
    for name, value in headers:
        lower = name.lower()
        if lower.startswith(TAG_PREFIX):
            key = lower[len(TAG_PREFIX) :].decode("ascii", errors="replace")
            if key in _TAGS and value.strip():
                tags[key] = value.decode("latin-1").strip()
                explicit_keys.add(key)
        else:
            forwarded.append((name, value))

    if raw_path.startswith(b"/t/"):
        segment, separator, path = raw_path[3:].partition(b"/")
        if not separator or not segment:
            raise ValueError("Invalid trace tag path")
        for entry in segment.split(b","):
            name, equals, value = entry.partition(b"=")
            key = name.decode("ascii", errors="replace")
            if key not in _TAGS or not equals or not value:
                raise ValueError("Invalid trace tag")
            tags[key] = unquote_to_bytes(value).decode("utf-8")
            explicit_keys.add(key)
        raw_path = b"/" + path

    return raw_path, forwarded, tags, explicit_keys
