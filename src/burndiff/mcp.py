"""Local, single-run MCP over newline-delimited stdio."""

import json
import sqlite3
import sys
from pathlib import Path
from typing import BinaryIO

from . import __version__
from .analysis.live import WINDOW, snapshot

PROTOCOL = "2025-11-25"
MAX_REQUEST = 16384
MAX_RESPONSE = 4096
TOOLS = {
    "current_burn": ("burn", "Input and output tokens; includes estimates"),
    "hotspots": ("hotspots", "Top five turns by input plus output tokens"),
    "cache_health": (
        "cache",
        "Provider cache reads and confirmed drops; null if unavailable",
    ),
}


def serve(db: Path, run_id: int, source: BinaryIO, sink: BinaryIO) -> None:
    scope = snapshot(db, run_id, metrics_only=True)["scope"]
    ready = initialized = False
    while line := source.readline(MAX_REQUEST + 1):
        request_id = None
        try:
            if len(line) > MAX_REQUEST:
                while line and not line.endswith(b"\n"):
                    line = source.readline(MAX_REQUEST + 1)
                raise ValueError
            message = json.loads(line)
            if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
                raise ValueError
            method = message.get("method")
            if "id" not in message:
                if method == "notifications/initialized" and initialized:
                    ready = True
                continue
            identifier = message["id"]
            if type(identifier) not in (str, int) or len(str(identifier)) > 128:
                raise ValueError
            request_id = identifier
            params = message.get("params", {})
            if not isinstance(params, dict):
                raise TypeError
            if method == "initialize":
                initialized, ready = True, False
                result = {
                    "protocolVersion": PROTOCOL,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "burndiff", "version": __version__},
                }
            elif method == "ping":
                result = {}
            elif not ready:
                raise ValueError
            elif method == "tools/list":
                result = {
                    "tools": [
                        {
                            "name": name,
                            "description": f"{description}. Latest session, last {WINDOW} turns of the pinned run.",
                            "inputSchema": {
                                "type": "object",
                                "properties": {},
                                "additionalProperties": False,
                            },
                            "annotations": {
                                "readOnlyHint": True,
                                "openWorldHint": False,
                            },
                        }
                        for name, (_, description) in TOOLS.items()
                    ]
                }
            elif method == "tools/call":
                name = params.get("name")
                if (
                    not isinstance(name, str)
                    or name not in TOOLS
                    or params.get("arguments", {}) != {}
                    or params.keys() - {"name", "arguments", "_meta"}
                ):
                    raise ValueError
                report = snapshot(db, run_id, scope, metrics_only=True)
                result = {
                    "content": [
                        {"type": "text", "text": json.dumps(report[TOOLS[name][0]])}
                    ]
                }
            else:
                raise NotImplementedError
            response = {"result": result}
        except NotImplementedError:
            response = {"error": {"code": -32601, "message": "Method not found"}}
        except (json.JSONDecodeError, UnicodeError, RecursionError):
            response = {"error": {"code": -32700, "message": "Parse error"}}
        except (ValueError, TypeError):
            response = {
                "error": {"code": -32602, "message": "Invalid request parameters"}
            }
        except (LookupError, sqlite3.Error, OSError):
            response = {"error": {"code": -32000, "message": "Run unavailable"}}
        data = (
            json.dumps({"jsonrpc": "2.0", "id": request_id, **response}).encode()
            + b"\n"
        )
        if len(data) > MAX_RESPONSE:
            data = b'{"jsonrpc":"2.0","id":null,"error":{"code":-32603,"message":"Response too large"}}\n'
        sink.write(data)
        sink.flush()


def stdio(db: Path, run_id: int) -> None:
    serve(db, run_id, sys.stdin.buffer, sys.stdout.buffer)
