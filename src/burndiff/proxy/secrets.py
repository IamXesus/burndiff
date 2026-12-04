"""Redact credentials from trace payloads and process log records."""

import json
import logging
import re
from contextvars import ContextVar
from urllib.parse import parse_qsl, quote, quote_plus

from burndiff.ir.scrub import REDACTED, SECRET_HEADERS, SECRET_QUERY, scrub, scrub_text

active_secrets: ContextVar[tuple[str, ...]] = ContextVar("active_secrets", default=())


def credentials(headers: list[tuple[bytes, bytes]], query: bytes) -> tuple[str, ...]:
    values = {
        value
        for key, value in parse_qsl(query.decode("ascii", "replace"))
        if key.lower() in SECRET_QUERY
    }
    for name, value in headers:
        header = name.decode("ascii", "replace").lower()
        if header in SECRET_HEADERS:
            text = value.decode("latin-1").strip()
            values.add(text)
            if header in {"authorization", "proxy-authorization"} and " " in text:
                values.add(text.split(None, 1)[-1])
    return tuple(sorted(values - {""}, key=lambda value: (-len(value), value)))


def _redact_literals(text: str, values: tuple[str, ...]) -> str:
    if not values:
        return text
    variants = set(values)
    for value in values:
        variants.update(
            (
                quote(value, safe=""),
                quote_plus(value, safe=""),
                json.dumps(value, ensure_ascii=True)[1:-1],
            )
        )
    pattern = "|".join(
        re.escape(value) for value in sorted(variants, key=len, reverse=True)
    )
    return re.sub(pattern, lambda _: REDACTED, text)


def clean(value: object, values: tuple[str, ...]) -> object:
    def redact(item: object) -> object:
        if isinstance(item, str):
            return _redact_literals(item, values)
        if isinstance(item, list):
            return [redact(child) for child in item]
        if isinstance(item, dict):
            return {redact(key): redact(child) for key, child in item.items()}
        return item

    return redact(scrub(value))


class ScrubLogs(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        values = active_secrets.get()
        record.msg = _redact_literals(scrub_text(record.getMessage()), values)
        record.args = ()
        if record.exc_info:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
            record.exc_info = None
        if record.exc_text:
            record.exc_text = _redact_literals(scrub_text(record.exc_text), values)
        if record.stack_info:
            record.stack_info = _redact_literals(scrub_text(record.stack_info), values)
        return True


def configure_logging() -> None:
    loggers = [logging.getLogger()]
    loggers.extend(
        logger
        for logger in logging.root.manager.loggerDict.copy().values()
        if isinstance(logger, logging.Logger)
    )
    handlers = {handler for logger in loggers for handler in logger.handlers}
    if logging.lastResort:
        handlers.add(logging.lastResort)
    for handler in handlers:
        if not any(isinstance(item, ScrubLogs) for item in handler.filters):
            handler.addFilter(ScrubLogs())
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
