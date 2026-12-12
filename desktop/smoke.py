"""Smoke-test a locally built archive, never the operator's home or logs."""

import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from threading import Timer


def smoke(archive):
    expected = Path(str(archive) + ".sha256").read_text().split()[0]
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == expected
    with tempfile.TemporaryDirectory(dir=archive.parent) as temp:
        home = Path(temp).resolve()
        shutil.unpack_archive(archive, home)
        windows = os.name == "nt"
        exe = home / "burndiff" / ("burndiff.exe" if windows else "burndiff")
        env = dict(
            os.environ,
            HOME=str(home),
            USERPROFILE=str(home),
            PATH="",
            HTTP_PROXY="http://127.0.0.1:1",
            HTTPS_PROXY="http://127.0.0.1:1",
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        for attempt in range(2):
            start = time.monotonic()
            proc = subprocess.Popen(
                [exe, "--no-open"],
                cwd=home,
                env=env,
                stdout=subprocess.PIPE,
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if windows else 0,
            )
            try:
                timeout = Timer(30, proc.kill)
                timeout.start()
                try:
                    line = proc.stdout.readline().decode(errors="replace")
                finally:
                    timeout.cancel()
                assert line.startswith("Open http://127.0.0.1:"), line
                url = line.split()[1]
                html = opener.open(url, timeout=10).read().decode()
                print("Launch", attempt + 1, round(time.monotonic() - start, 3), "s")
                assets = re.findall(r'"/(assets/[^"?]+)"', html)
                assert assets and all(
                    opener.open(url + path, timeout=10).read() for path in assets
                )
                if not attempt:
                    request = urllib.request.Request(
                        url + "local/consent",
                        b'{"sources":["codex"],"days":1}',
                        {"Origin": url.rstrip("/"), "Content-Type": "application/json"},
                    )
                    assert opener.open(request, timeout=10).status == 200
                time.sleep(1)
                assert (
                    json.load(opener.open(url + "local/status", timeout=10))["phase"]
                    == "ready"
                )
                if sys.platform == "linux":
                    status = Path(f"/proc/{proc.pid}/status").read_text()
                    print(
                        next(
                            line
                            for line in status.splitlines()
                            if line.startswith("VmRSS:")
                        )
                    )
                proc.send_signal(signal.CTRL_BREAK_EVENT if windows else signal.SIGINT)
                assert proc.wait(timeout=15) in (0, -2, 130, 0xC000013A)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
        next(
            (exe.parent / "_internal/burndiff/web/static/assets").glob("*.js")
        ).unlink()
        missing = subprocess.run(
            [exe, "--no-open"],
            check=False,
            cwd=home,
            env=env,
            capture_output=True,
            timeout=15,
        )
        assert missing.returncode and b"Missing UI assets" in missing.stderr


if __name__ == "__main__":
    smoke(Path(sys.argv[1]).resolve())
