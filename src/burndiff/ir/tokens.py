"""Estimate tokens without network access when the tokenizer cache is absent."""

import hashlib
import os
import tempfile
from functools import lru_cache
from pathlib import Path

import tiktoken

_ENCODING = "cl100k_base"
_ENCODING_URL = (
    "https://openaipublic.blob.core.windows.net/encodings/cl100k_base.tiktoken"
)
_ENCODING_SHA256 = "223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7"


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
    encoding = _encoding()
    if encoding is None:
        return max(1, len(text) // 4)
    return len(encoding.encode_ordinary(text))
