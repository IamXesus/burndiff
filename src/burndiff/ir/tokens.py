"""Estimate tokens without network access when the tokenizer cache is absent."""

import hashlib
import os
import re
import tempfile
from functools import lru_cache
from pathlib import Path

import tiktoken

_ENCODING = "cl100k_base"
_ENCODING_URL = (
    "https://openaipublic.blob.core.windows.net/encodings/cl100k_base.tiktoken"
)
_ENCODING_SHA256 = "223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7"
IMAGE_DATA_URI = re.compile(
    r"data:image/[\w.+-]+;base64,(?P<data>[A-Za-z0-9+/]{256,}={0,2})",
    re.IGNORECASE | re.ASCII,
)


def base64_bytes(data: str) -> int:
    return len(data.rstrip("=")) * 3 // 4


def estimate_image_tokens(byte_len: int) -> int:
    return min(1600, 256 + max(0, byte_len) // 250)


@lru_cache(maxsize=1)
def _encoding() -> tiktoken.Encoding | None:
    cache = os.getenv("TIKTOKEN_CACHE_DIR", os.getenv("DATA_GYM_CACHE_DIR"))
    if cache == "":
        return None
    cache_dir = Path(cache) if cache else Path(tempfile.gettempdir()) / "data-gym-cache"
    cache_key = hashlib.sha1(_ENCODING_URL.encode(), usedforsecurity=False).hexdigest()
    try:
        # tiktoken downloads this file on a cache miss or checksum mismatch.
        if (
            hashlib.sha256((cache_dir / cache_key).read_bytes()).hexdigest()
            == _ENCODING_SHA256
        ):
            return tiktoken.get_encoding(_ENCODING)
    except (OSError, ValueError):
        return None
    return None


def count_tokens(text: str) -> int:
    image_tokens = 0

    def remove_image(match: re.Match[str]) -> str:
        nonlocal image_tokens
        image_tokens += estimate_image_tokens(base64_bytes(match["data"]))
        return ""

    text = IMAGE_DATA_URI.sub(remove_image, text)
    if not text and image_tokens:
        return image_tokens
    encoding = _encoding()
    if encoding is None:
        return image_tokens + max(1, len(text) // 4)
    return image_tokens + len(encoding.encode_ordinary(text))
