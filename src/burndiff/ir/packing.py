"""Independent, ordered recipes for canonical scrubbed JSON. No parent chains."""

import base64
import hashlib
import json
import re
from dataclasses import dataclass

import zstandard

from .scrub import content_text

MAGIC = b"BD1:"


@dataclass(frozen=True)
class RawPart:
    data: bytes


IMAGE = re.compile(
    rb'(?:data:image/[\w.+-]+;base64,|"data":")([A-Za-z0-9+/]+={0,2})(?=")'
)


def image_metadata(value):
    if isinstance(value, list):
        return [image_metadata(item) for item in value]
    if isinstance(value, dict):
        result = {key: image_metadata(item) for key, item in value.items()}
        if str(
            value.get("media_type") or value.get("mime_type") or value.get("mimeType")
        ).startswith("image/") and isinstance(value.get("data"), str):
            result["data"] = image_label(value["data"])
        return result
    if isinstance(value, str):
        return re.sub(
            r"data:image/[\w.+-]+;base64,([A-Za-z0-9+/]+={0,2})",
            lambda match: image_label(match[1]),
            value,
        )
    return value


def image_label(encoded):
    try:
        data = base64.b64decode(encoded, validate=True)
    except ValueError:
        return "[image unavailable]"
    return f"[image: {len(data)} bytes, sha256 {hashlib.sha256(data).hexdigest()}]"


def enabled(conn):
    return bool(
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='storage_parts'"
        ).fetchone()
    )


def enable(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS storage_parts(
        id INTEGER PRIMARY KEY, digest BLOB NOT NULL UNIQUE, payload BLOB NOT NULL,
        raw_size INTEGER NOT NULL, image INTEGER NOT NULL)""")


def segments(data):
    if data.startswith(b"{"):
        try:
            obj = json.loads(data)
        except (ValueError, RecursionError):
            obj = None
        if isinstance(obj, dict) and content_text(obj).encode() == data:
            yield b"{"
            for index, (key, value) in enumerate(obj.items()):
                yield (
                    (b"," if index else b"")
                    + json.dumps(key, ensure_ascii=False).encode()
                    + b":"
                )
                if isinstance(value, list):
                    yield b"["
                    for offset, item in enumerate(value):
                        if offset:
                            yield b","
                        yield content_text([item]).encode()[1:-1]
                    yield b"]"
                else:
                    yield content_text([value]).encode()[1:-1]
            yield b"}"
            return
    yield data


def pack(conn, data, compressor, *, whole=False):
    recipe = []
    pending = bytearray()

    def append(raw, image=False):
        if not image and len(raw) < 128:
            pending.extend(raw)
            return
        if pending:
            recipe.append(pending.decode())
            pending.clear()
        digest = hashlib.sha256(bytes([image]) + raw).digest()
        row = conn.execute(
            "SELECT id FROM storage_parts WHERE digest=?", (digest,)
        ).fetchone()
        if not row:
            part = conn.execute(
                "INSERT INTO storage_parts(digest,payload,raw_size,image) VALUES(?,?,?,?)",
                (digest, compressor.compress(raw), len(raw), image),
            ).lastrowid
        else:
            part = row[0]
        recipe.append(-part if image else part)

    for segment in (data,) if whole else segments(data):
        start = 0
        for match in IMAGE.finditer(segment):
            try:
                binary = base64.b64decode(match[1], validate=True)
            except ValueError:
                continue
            if base64.b64encode(binary) != match[1]:
                continue
            if (
                match[0].startswith(b'"data"')
                and b"image/" not in segment
                and b'"image"' not in segment
            ):
                continue
            append(segment[start : match.start(1)])
            append(binary, True)
            start = match.end(1)
        append(segment[start:])
    if pending:
        recipe.append(pending.decode())
    return MAGIC + compressor.compress(content_text(recipe).encode())


def manifest(payload):
    return json.loads(zstandard.ZstdDecompressor().decompress(payload[len(MAGIC) :]))


def unpack(conn, payload, expected):
    decoder = zstandard.ZstdDecompressor()
    recipe = manifest(payload)
    ids = {abs(item) for item in recipe if isinstance(item, int)}
    parts = {
        key: decoder.decompress(value)
        for key, value in conn.execute(
            "SELECT id,payload FROM storage_parts WHERE id IN (SELECT value FROM json_each(?))",
            (json.dumps(list(ids)),),
        )
    }
    data = b"".join(
        item.encode()
        if isinstance(item, str)
        else base64.b64encode(parts[-item])
        if item < 0
        else parts[item]
        for item in recipe
    )
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError("Invalid request checksum")
    return data
