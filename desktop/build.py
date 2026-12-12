"""Run from the repository root on the target OS and architecture."""

import hashlib
import platform
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

from burndiff.ir.tokens import _ENCODING_SHA256, _ENCODING_URL


def build():
    machine = platform.machine().lower()
    arch = {"x86_64": "x64", "amd64": "x64", "arm64": "arm64", "aarch64": "arm64"}[
        machine
    ]
    system = {"win32": "windows", "darwin": "macos", "linux": "linux"}[sys.platform]
    if system == "windows" and arch != "x64":
        sys.exit("Only Windows x64 is targeted")
    out = Path("dist").resolve()
    cache = out / "tokenizer"
    cache.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha1(_ENCODING_URL.encode(), usedforsecurity=False).hexdigest()
    resource = cache / key
    if not resource.exists():
        with urllib.request.urlopen(_ENCODING_URL, timeout=60) as response:
            data = response.read()
        if hashlib.sha256(data).hexdigest() != _ENCODING_SHA256:
            sys.exit("Unexpected tokenizer checksum")
        resource.write_bytes(data)
    if hashlib.sha256(resource.read_bytes()).hexdigest() != _ENCODING_SHA256:
        sys.exit("Invalid cached tokenizer")
    static = Path("src/burndiff/web/static").resolve()
    subprocess.run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--onedir",
            "--name",
            "burndiff",
            "--specpath",
            str(out),
            "--workpath",
            str(out / "work"),
            "--distpath",
            str(out),
            "--add-data",
            f"{static}:burndiff/web/static",
            "--add-data",
            f"{resource}:tokenizer",
            "--hidden-import",
            "tiktoken_ext.openai_public",
            "--hidden-import",
            "ijson.backends.yajl2_c",
            "--hidden-import",
            "ijson.backends.python",
            "desktop/entry.py",
        ],
        check=True,
    )
    name = f"burndiff-{system}-{arch}"
    archive = Path(
        shutil.make_archive(
            str(out / name),
            "zip" if system == "windows" else "gztar",
            root_dir=out,
            base_dir="burndiff",
        )
    )
    checksum = hashlib.sha256(archive.read_bytes()).hexdigest()
    archive.with_name(archive.name + ".sha256").write_text(
        f"{checksum}  {archive.name}\n", encoding="ascii"
    )
    subprocess.run([sys.executable, "desktop/smoke.py", str(archive)], check=True)


if __name__ == "__main__":
    build()
