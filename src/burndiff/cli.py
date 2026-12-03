"""Local transcript import, HTTP capture and reports."""

import json
import sqlite3
from contextlib import closing
from dataclasses import asdict
from itertools import groupby
from pathlib import Path
from typing import Annotated

import typer
from rich import box
from rich.console import Console
from rich.table import Column, Table
from rich.text import Text
from rich.tree import Tree

from .analysis.compare import Metrics, summarize
from .analysis.compare import compare as compare_runs
from .analysis.detectors import (
    file_reread,
    schema_tax,
    thrashing_loop,
    tool_output_explosion,
)
from .analysis.quadratic import FlameNode, RunBurn, analyze_run, workflow_runs
from .demo import FLOW, seed_demo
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
UIHostOption = Annotated[str, typer.Option(help="UI listen address.")]
UIPortOption = Annotated[int, typer.Option(min=1, max=65535)]
NoOpenOption = Annotated[
    bool, typer.Option("--no-open", help="Do not launch a browser.")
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
        str | None,
        typer.Option(
            envvar="BURNDIFF_UPSTREAM", help="Override the upstream base URL."
        ),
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


def _value(value: float | dict | None) -> str:
    if isinstance(value, dict):
        return " / ".join(_value(value[key]) for key in ("median", "p90"))
    if value is None:
        return "—"
    return (
        f"{value:,.6f}".rstrip("0").rstrip(".")
        if isinstance(value, float)
        else f"{value:,}"
    )


def _metric_table(title: str, *columns: tuple[str, dict]) -> Table:
    table = Table(
        "Metric",
        *(Column(Text(label), justify="right") for label, _ in columns),
        title=Text(title),
        box=box.SIMPLE,
    )
    for metric in asdict(Metrics()):
        table.add_row(metric, *(_value(values[metric]) for _, values in columns))
    return table


def _flame_tree(node: FlameNode) -> Tree:
    tree = Tree(
        Text(
            f"{node.name} · {node.direct_tokens:,} direct · "
            f"{node.quadratic_tokens:,} quadratic · ${_value(node.quadratic_cost_usd)}"
        )
    )
    for child in node.children.values():
        tree.add(_flame_tree(child))
    return tree


def _findings(run: RunBurn) -> None:
    table = Table("Detector", "Finding", box=box.SIMPLE)
    for finding in tool_output_explosion(run):
        block = finding.block
        location = block.target_path or block.tool_name or block.kind
        table.add_row(
            "tool_output_explosion",
            Text(
                f"{location} · {block.quadratic_tokens:,} tok · ${_value(block.quadratic_cost_usd)}"
                f" · {block.session_percent:.1f}% of session / {block.run_percent:.1f}% of run"
                f" · save {finding.saved_tokens:,} tok / ${_value(finding.saved_cost_usd)}\n{block.preview}"
            ),
        )
    for finding in file_reread(run):
        flags = []
        if finding.post_compaction:
            flags.append("post_compaction")
        if finding.cross_subagent:
            flags.append("cross_subagent")
        table.add_row(
            "file_reread",
            Text(
                " · ".join(
                    [
                        finding.target_path,
                        f"{finding.count} reads",
                        *flags,
                    ]
                )
            ),
        )
    for finding in thrashing_loop(run):
        reason = "repeated arguments" if finding.repeated_args else "consecutive errors"
        table.add_row(
            "thrashing_loop",
            Text(f"{finding.tool_name} · {len(finding.calls)} · {reason}"),
        )
    for finding in schema_tax(run):
        unused = ", ".join(finding.unused_tools) or "—"
        table.add_row(
            "schema_tax",
            Text(
                f"session {finding.session_id} · {finding.input_percent:.2f}% · unused {unused}"
            ),
        )
    if table.row_count:
        console.print(table)


@app.command()
def report(
    ctx: typer.Context,
    run_id: Annotated[int, typer.Argument(min=1)],
    db: DatabaseOption = None,
) -> None:
    """Show quadratic attribution, waste findings and confirmed cache busts."""
    try:
        with closing(connect(db or ctx.obj)) as conn:
            conn.execute("BEGIN")
            run = next(
                (run for run in workflow_runs(conn) if run_id in run.run_ids), None
            )
            if run is None:
                _fail(f"Run {run_id} was not found.")
            burn = analyze_run(conn, run)
    except (OSError, sqlite3.Error):
        _fail("Could not read the SQLite database.")
    metrics, _ = summarize(burn)
    console.print(
        _metric_table(f"Run {run.id} · {run.label}", ("Total", asdict(metrics)))
    )
    console.print(_flame_tree(burn.flamegraph))
    _findings(burn)
    if metrics.cache_busts_count:
        table = Table(
            "Session", "Turn", "Cache bust", "Path", "Wasted tok", "USD", box=box.SIMPLE
        )
        for session in burn.sessions:
            for turn in session.turns:
                if turn["cache_bust_confirmed"] == 1:
                    table.add_row(
                        str(session.id),
                        str(turn["turn_index"]),
                        Text(turn["cache_bust_reason"] or "—"),
                        Text(turn["cache_bust_jsonpath"] or "префикс недоступен"),
                        _value(turn["cache_bust_wasted_tokens"]),
                        _value(turn["cache_bust_cost_usd"]),
                    )
        console.print(table)


@app.command()
def compare(
    ctx: typer.Context,
    a_ref: Annotated[str, typer.Argument(help="Baseline run ID or version.")],
    b_ref: Annotated[str, typer.Argument(help="Candidate run ID or version.")],
    flow: Annotated[
        str | None, typer.Option(help="Workflow for version lookup.")
    ] = None,
    json_output: Annotated[
        bool, typer.Option("--json", help="Emit JSON instead of tables.")
    ] = False,
    db: DatabaseOption = None,
) -> None:
    """Compare two runs or benchmark two groups of workflow runs."""
    try:
        with closing(connect(db or ctx.obj)) as conn:
            conn.execute("BEGIN")
            result = compare_runs(conn, a_ref, b_ref, flow)
    except (OSError, sqlite3.Error):
        _fail("Could not read the SQLite database.")
    except ValueError as exc:
        _fail(str(exc))
    if json_output:
        typer.echo(json.dumps(result, ensure_ascii=False))
        return

    label = result["flow"] or "Compare"
    if result["mode"] == "group":
        label += " · median / p90"
    for title, metrics in [(label, result), *result["stages"].items()]:
        console.print(
            _metric_table(
                title,
                (a_ref, metrics["a"]),
                (b_ref, metrics["b"]),
                ("Δ B−A", metrics["delta"]),
            )
        )
    if result["flamegraph_deltas"]:
        table = Table(
            "Flamegraph path", "Δ Direct", "Δ Quadratic", "Δ USD", box=box.SIMPLE
        )
        for node in result["flamegraph_deltas"]:
            table.add_row(
                Text(" → ".join(node["path"])),
                _value(node["direct_tokens"]),
                _value(node["quadratic_tokens"]),
                _value(node["quadratic_cost_usd"]),
            )
        console.print(table)


@app.command()
def ui(
    ctx: typer.Context,
    host: UIHostOption = "127.0.0.1",
    port: UIPortOption = 8788,
    db: DatabaseOption = None,
    no_open: NoOpenOption = False,
) -> None:
    """Serve the local read-only profiler and comparison UI."""
    from .web.app import serve

    serve(db or ctx.obj, host, port, open_browser=not no_open)


@app.command()
def demo(
    ctx: typer.Context,
    no_ui: Annotated[
        bool, typer.Option("--no-ui", help="Run the demo in the terminal.")
    ] = False,
    db: DatabaseOption = None,
    host: UIHostOption = "127.0.0.1",
    port: UIPortOption = 8788,
    no_open: NoOpenOption = False,
) -> None:
    """Seed the local database with two synthetic workflow versions."""
    try:
        with closing(connect(db or ctx.obj)) as conn:
            ids = seed_demo(Repository(conn))
    except (OSError, sqlite3.Error):
        _fail("Could not write the SQLite database.")
    console.print(Text(f"Demo {FLOW} · v1 run {ids['v1']} · v2 run {ids['v2']}"))
    console.print("burndiff compare v1 v2 --flow kandev-mvp")
    if not no_ui:
        ui(ctx, host=host, port=port, db=db, no_open=no_open)


def _fail(message: str) -> typer.Exit:
    error_console.print(Text(message))
    raise typer.Exit(1)
