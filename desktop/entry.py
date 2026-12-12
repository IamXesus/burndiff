"""Frozen console entry point; all data files are adjacent to the runtime."""

import os
import re
import sys
from pathlib import Path

from burndiff.cli import app
from burndiff.web.app import STATIC


def main():
    os.environ["TIKTOKEN_CACHE_DIR"] = str(Path(sys._MEIPASS) / "tokenizer")
    try:
        html = (STATIC / "index.html").read_text(encoding="utf-8")
        assets = re.findall(r'"/(assets/[^"?]+)"', html)
        if not assets or not all((STATIC / name).stat().st_size for name in assets):
            raise ValueError
    except (OSError, ValueError):
        sys.exit("Missing UI assets. Extract the entire burndiff archive again.")
    app()


if __name__ == "__main__":
    main()
