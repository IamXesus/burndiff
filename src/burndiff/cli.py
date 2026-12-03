"""Local transcript import, HTTP capture and reports."""

import sqlite3
from contextlib import closing
from itertools import groupby
from pathlib import Path
from typing import Annotated

import typer
from rich import box
from rich.console import Console
from rich.table import Column, Table
from rich.text import Text

from .importers.base import Format, ImportError, import_file
from .ir.db import connect
from .ir.repo import Repository

app = typer.Typer(no_args_is_help=True, pretty_exceptions_show_locals=False)
console = Console()
error_console = Console(stderr=True)
DEFAULT_DB = Path("~/.burndiff/burndiff.db")
DatabaseOption = Annotated[
    Path | None,
    typer.Option("--db", help="Path to the local SQLite database."),
]
GlobalDatabaseOption = Annotated[
    Path | None,
    typer.Option(
        "--db", envvar="BURNDIFF_DB_PATH", help="Path to the local SQLite database."
    ),
]


@app.callback()
def options(ctx: typer.Context, db: GlobalDatabaseOption = None) -> None:
    """Capture, import and inspect local agent traces."""
    ctx.obj = db or DEFAULT_DB


@app.command("import")
def import_command(
    ctx: typer.Context,
    path: Annotated[Path, typer.Argument(help="Path to a JSONL transcript.")],
    source: Annotated[Format, typer.Option("--format")] = Format.AUTO,
    prefer_full: Annotated[
        bool,
        typer.Option(
            "--prefer-full", help="Use a sibling Antigravity transcript_full.jsonl."
        ),
    ] = False,
    db: DatabaseOption = None,
) -> None:
    """Import one JSONL transcript."""
    try:
        # Open the input before creating a database for an invalid path.
        if not path.is_file() and not (
            prefer_full
            and source in (Format.AUTO, Format.ANTIGRAVITY)
            and path.name == "transcript.jsonl"
            and path.with_name("transcript_full.jsonl").is_file()
        ):
            raise ImportError(
                "Transcript file does not exist or is not a regular file."
            )
        with closing(connect(db or ctx.obj)) as conn:
            result = import_file(
                Repository(conn), path, source, prefer_full=prefer_full
            )
    except ImportError as exc:
        _fail(str(exc))
    except OSError:
        _fail("Could not read the transcript or open the database path.")
    except sqlite3.Error:
        _fail("Could not write the SQLite database.")
    action = "Already imported" if result.already_imported else "Imported"
    console.print(Text(f"{action} run {result.run_id} ({result.source.value})."))
    if result.warnings:
        error_console.print(Text(f"Skipped {result.warnings} malformed JSONL line(s)."))


@app.command()
def proxy(
    ctx: typer.Context,
    host: Annotated[str, typer.Option(help="Proxy listen address.")] = "127.0.0.1",
    port: Annotated[int, typer.Option(min=1, max=65535)] = 8787,
    db: DatabaseOption = None,
    upstream: Annotated[
        str | None, typer.Option(envvar="BURNDIFF_UPSTREAM", help="Override the upstream base URL.")
    ] = None,
) -> None:
    """Forward model requests and capture local traces."""
    from .proxy.server import serve

    try:
        serve(db or ctx.obj, host, port, upstream)
    except ValueError as exc:
        _fail(str(exc))


@app.command()
def runs(ctx: typer.Context, db: DatabaseOption = None) -> None:
    """List captured runs and their token totals."""
    try:
        with closing(connect(db or ctx.obj)) as conn:
            rows = conn.execute(
                """
                SELECT r.id, r.source, r.label, COUNT(DISTINCT s.id) AS sessions,
                       COUNT(t.id) AS calls, COALESCE(SUM(t.input_tokens), 0) AS input,
                       COALESCE(SUM(t.output_tokens), 0) AS output, r.warning_count
                FROM runs AS r
                LEFT JOIN sessions AS s ON s.run_id = r.id
                LEFT JOIN turns AS t ON t.session_id = s.id
                WHERE r.completed_at IS NOT NULL OR r.source = 'proxy'
                GROUP BY r.id ORDER BY r.id
                """
            ).fetchall()
    except (OSError, sqlite3.Error):
        _fail("Could not read the SQLite database.")
    if not rows:
        console.print("No imported runs.")
        return
    table = Table(
        "Run",
        Column("Format", no_wrap=True),
        "Transcript",
        "Sessions",
        "Calls",
        "Input",
        "Output",
        "Warnings",
        box=box.SIMPLE,
        collapse_padding=True,
    )
    for row in rows:
        table.add_row(*(Text(str(value)) for value in row))
    console.print(table)


@app.command()
def inspect(
    ctx: typer.Context,
    run_id: Annotated[int, typer.Argument(min=1)],
    db: DatabaseOption = None,
) -> None:
    """Show model calls and normalized usage for a run."""
    try:
        with closing(connect(db or ctx.obj)) as conn:
            run = conn.execute(
                "SELECT source, label, warning_count FROM runs WHERE id = ? "
                "AND (completed_at IS NOT NULL OR source = 'proxy')",
                (run_id,),
            ).fetchone()
            rows = conn.execute(
                """
                SELECT s.source_session_id, s.is_sidechain, t.turn_index, t.model, t.input_tokens,
                       t.cached_read_tokens, t.cache_write_tokens, t.output_tokens, t.usage_source,
                       t.is_compaction, (SELECT COUNT(*) FROM blocks AS b WHERE b.turn_id = t.id)
                FROM turns AS t
                JOIN sessions AS s ON s.id = t.session_id
                WHERE s.run_id = ? ORDER BY s.id, t.turn_index
                """,
                (run_id,),
            ).fetchall()
    except (OSError, sqlite3.Error):
        _fail("Could not read the SQLite database.")
    if run is None:
        _fail(f"Run {run_id} was not found.")
    console.print(Text(f"Run {run_id} · {run['source']} · {run['label']}"))
    console.print(
        Text(f"Model calls: {len(rows)} · JSONL warnings: {run['warning_count']}")
    )
    for (session, sidechain), calls in groupby(rows, key=lambda row: (row[0], row[1])):
        suffix = " (sidechain)" if sidechain else ""
        console.print(Text(f"Session {session}{suffix}"))
        table = Table(
            "Call",
            "Model",
            "Input",
            "Read",
            "Write",
            "Output",
            Column("Usage", no_wrap=True),
            "Compact",
            "Blocks",
            box=box.SIMPLE,
            collapse_padding=True,
        )
        for (
            _,
            _,
            index,
            model,
            input_,
            cached,
            written,
            output,
            usage,
            compacted,
            n,
        ) in calls:
            values = (
                index,
                model or "",
                input_,
                cached,
                written,
                output,
                usage,
                "yes" if compacted else "",
                n,
            )
            table.add_row(*(Text(str(value)) for value in values))
        console.print(table)


def _fail(message: str) -> typer.Exit:
    error_console.print(Text(message))
    raise typer.Exit(1)
