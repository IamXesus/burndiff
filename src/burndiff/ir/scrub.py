"""Redact credentials in structured data and text before persistence."""

import json
import re

REDACTED = "[REDACTED]"
SECRET_HEADERS = frozenset(
    {
        "authorization",
        "x-api-key",
        "x-goog-api-key",
        "api-key",
        "cookie",
        "proxy-authorization",
    }
)
SECRET_QUERY = frozenset({"key", "api_key", "token", "access_token"})
_SECRET_NAMES = SECRET_HEADERS | SECRET_QUERY
_HEADER_NAMES = "|".join(sorted(SECRET_HEADERS))
_QUERY_NAMES = "|".join(sorted(SECRET_QUERY))
_QUOTED_HEADER = re.compile(
    rf"""(?P<key>["'](?:{_HEADER_NAMES})["']\s*[:=]\s*)(?P<quote>["'])"""
    r"""(?:\\.|(?!(?P=quote))[^\\])*(?P=quote)""",
    re.IGNORECASE,
)
_HEADER = re.compile(
    rf"""(?P<key>(?<![\w-])(?:{_HEADER_NAMES})[ \t]*[:=][ \t]*)"""
    r"""[^\r\n]*""",
    re.IGNORECASE,
)
_QUERY = re.compile(
    rf"""([?&](?:{_QUERY_NAMES})=)[^&#\s"'<>]*""",
    re.IGNORECASE,
)
_TOKEN = re.compile(
    r"(?<![\w-])(?:Bearer[ \t]+[A-Za-z0-9._~+/-]+=*|"
    r"sk-[\w-]+|AIza[\w-]+|gh[pousr]_[\w-]+|glpat-[\w-]+)",
    re.IGNORECASE | re.ASCII,
)
_SURROGATE = re.compile(r"[\ud800-\udfff]")


def scrub_text(text: str) -> str:
    text = _QUOTED_HEADER.sub(
        lambda match: f"{match['key']}{match['quote']}{REDACTED}{match['quote']}", text
    )
    text = _HEADER.sub(lambda match: f"{match['key']}{REDACTED}", text)
    text = _QUERY.sub(lambda match: match[1] + REDACTED, text)
    return _SURROGATE.sub("\ufffd", _TOKEN.sub(REDACTED, text))


def scrub(value: object) -> object:
    if isinstance(value, dict):
        return {
            scrub_text(key): REDACTED
            if key.strip().lower() in _SECRET_NAMES
            else scrub(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        if (
            len(value) == 2
            and isinstance(value[0], str)
            and value[0].strip().lower() in _SECRET_NAMES
        ):
            return [value[0], REDACTED]
        return [scrub(item) for item in value]
    if isinstance(value, str):
        return scrub_text(value)
    return value


def content_text(value: object) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
