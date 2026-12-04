"""Local transcript import, HTTP capture and reports."""

import json
import sqlite3
from contextlib import closing
from dataclasses import asdict
from itertools import groupby
from math import isfinite
from pathlib import Path, PurePosixPath
from typing import Annotated

import typer
from click.core import ParameterSource
from rich import box
from rich.console import Console
from rich.table import Column, Table
from rich.text import Text
from rich.tree import Tree

from . import __version__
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
DEFAULT_WATCH_STATE = Path("~/.burndiff/watch-state.json")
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


def _show_version(value: bool) -> None:
    if value:
        typer.echo(__version__)
        raise typer.Exit()


@app.callback()
def options(
    ctx: typer.Context,
    db: GlobalDatabaseOption = None,
    version: Annotated[
        bool, typer.Option("--version", "-V", is_eager=True, callback=_show_version)
    ] = False,
) -> None:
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
    flow: Annotated[str | None, typer.Option("--flow")] = None,
    ver: Annotated[str | None, typer.Option("--ver")] = None,
    stage: Annotated[str | None, typer.Option("--stage")] = None,
    run: Annotated[str | None, typer.Option("--run")] = None,
) -> None:
    """Import one JSONL transcript."""
    try:
        tags = {
            key: value
            for key, value in (
                ("flow", flow),
                ("ver", ver),
                ("stage", stage),
                ("run", run),
            )
            if value is not None
        }
        for key, value in tags.items():
            if not value.strip():
                raise ImportError(f"--{key} must not be empty.")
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
                Repository(conn), path, source, prefer_full=prefer_full, tags=tags
            )
    except ImportError as exc:
        _fail(str(exc))
    except OSError:
        _fail("Could not read the transcript or open the database path.")
    except sqlite3.Error:
        _fail("Could not write the SQLite database.")
    action = "Already imported" if result.already_imported else "Imported"
    console.print(Text(f"{action} run {result.run_id} ({result.source.value})."))
    if result.tags_updated:
        console.print("Updated run tags.")
    if result.warnings:
        error_console.print(Text(f"Skipped {result.warnings} malformed JSONL line(s)."))


@app.command()
def watch(
    ctx: typer.Context,
    path: Annotated[
        list[Path] | None,
        typer.Option(help="JSONL file or directory. Repeat for more paths."),
    ] = None,
    source: Annotated[Format, typer.Option()] = Format.AUTO,
    state: Annotated[Path, typer.Option()] = DEFAULT_WATCH_STATE,
    interval: Annotated[float, typer.Option(help="Seconds between scans.")] = 2,
    once: Annotated[bool, typer.Option(help="Scan once and exit.")] = False,
    db: DatabaseOption = None,
    target: Annotated[str | None, typer.Option(help="Remote ingest URL.")] = None,
    token: Annotated[
        str | None, typer.Option(envvar="BURNDIFF_INGEST_TOKEN", show_default=False)
    ] = None,
) -> None:
    """Follow local agent transcripts and synchronize committed turns."""
    import httpx

    from .importers.watch import (
        Watcher,
        WatchError,
        send_remote,
        target_url,
        watch_loop,
    )

    def report_error(exc: Exception) -> None:
        message = (
            str(exc)
            if isinstance(exc, WatchError)
            else "Could not read or write watch data."
        )
        error_console.print(Text(message))

    if not isfinite(interval) or interval <= 0:
        _fail("--interval must be a positive number.")
    global_db = (
        ctx.find_root().get_parameter_source("db") == ParameterSource.COMMANDLINE
    )
    if target is not None and (db is not None or global_db or not token):
        _fail("--target requires --token or BURNDIFF_INGEST_TOKEN and excludes --db.")
    if (
        target is None
        and ctx.get_parameter_source("token") == ParameterSource.COMMANDLINE
    ):
        _fail("--token requires --target.")

    try:
        if target is not None:
            url = target_url(target)
            if not all("!" <= char <= "~" for char in token):
                raise WatchError("Use a printable ASCII ingest token without spaces.")
            with httpx.Client(
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                },
                trust_env=False,
                timeout=15,
            ) as client:
                updated = watch_loop(
                    Watcher(
                        state, str(url), lambda batch: send_remote(client, url, batch),
                        follow=not once,
                    ),
                    path or [],
                    source,
                    interval,
                    once,
                    report_error,
                )
        else:
            database = (db or ctx.obj).expanduser().resolve()
            if state.expanduser().resolve() == database:
                raise WatchError(
                    "Watch state and SQLite database paths must be different."
                )
            with closing(connect(database)) as conn:
                stat = database.stat()
                repo = Repository(conn)
                updated = watch_loop(
                    Watcher(
                        state,
                        f"{database}:{stat.st_dev}:{stat.st_ino}",
                        repo.upsert_watch_batch,
                        follow=not once,
                    ),
                    path or [],
                    source,
                    interval,
                    once,
                    report_error,
                )
    except (OSError, sqlite3.Error, WatchError) as exc:
        report_error(exc)
        raise typer.Exit(1) from None
    except KeyboardInterrupt:
        return
    console.print(f"Updated {updated} transcript(s).")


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
def reindex(
    ctx: typer.Context,
    db: DatabaseOption = None,
    dry_run: Annotated[
        bool, typer.Option(help="Preview without changing the database.")
    ] = False,
) -> None:
    """Reclassify archived proxy captures and recalculate cache diagnostics."""
    from .ir.reindex import reindex as reindex_db

    try:
        summary = reindex_db(db or ctx.obj, dry_run=dry_run)
    except (OSError, sqlite3.Error):
        _fail("Could not reindex the SQLite database.")
    action = "would change" if dry_run else "changed"
    console.print(
        f"Proxy turns: {summary.scanned} scanned, {summary.changed} {action}, "
        f"{summary.without_requests} without archived requests, {summary.tail} from live capture."
    )
    if not dry_run:
        console.print(
            f"Removed {summary.removed_sessions} empty sessions and {summary.removed_runs} empty runs."
        )


@app.command()
def materialize(ctx: typer.Context, db: DatabaseOption = None) -> None:
    """Backfill historical token counts and refresh the dashboard read model."""
    from .analysis.pricing import load_pricing
    from .analysis.read_model import backfill_block_tokens, sync_read_model

    try:
        with closing(connect(db or ctx.obj, must_exist=True)) as conn:
            blocks = backfill_block_tokens(conn)
            runs = sync_read_model(conn, load_pricing(), use_cache=False)
    except (OSError, sqlite3.Error):
        _fail("Could not materialize the SQLite database.")
    console.print(f"Backfilled {blocks} blocks. Materialized {runs} workflows.")


@app.command()
def runs(ctx: typer.Context, db: DatabaseOption = None) -> None:
    """List captured runs and their token totals."""
    try:
        with closing(connect(db or ctx.obj)) as conn:
            conn.execute("BEGIN")
            workflows = {
                run_id: run for run in workflow_runs(conn) for run_id in run.run_ids
            }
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
        "Flow",
        "Ver",
        "Sessions",
        "Calls",
        "Input",
        "Output",
        "Warnings",
        box=box.SIMPLE,
        collapse_padding=True,
    )
    for row in rows:
        workflow = workflows[row["id"]]
        values = (*row[:3], workflow.flow or "—", workflow.version or "—", *row[3:])
        table.add_row(*(Text(str(value)) for value in values))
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


def _usd(value: float | None) -> str:
    if value is None:
        return "—"
    return "$0.00" if value == 0 else "$" + _value(value)


def _flame_label(name: str, node: FlameNode) -> Text:
    cost = node.quadratic_cost_usd if node.cost_known else None
    return Text(
        f"{name} · {node.direct_tokens:,} direct · "
        f"{node.quadratic_tokens:,} quadratic · {_usd(cost)}"
    )


def _path_prefix(paths: set[str]) -> tuple[str | None, dict[str, str]]:
    normalized = {
        path: PurePosixPath(path.replace("\\", "/"))
        for path in paths
        if "/" in path or "\\" in path
    }
    qualified = {
        path: value
        for path, value in normalized.items()
        if len(value.parts) - bool(value.anchor) >= 2
    }
    if len(set(qualified.values())) < 2:
        return None, {}
    first = next(iter(qualified.values()))
    prefix = next(
        (
            parent
            for parent in first.parents
            if all(path.is_relative_to(parent) for path in qualified.values())
        ),
        None,
    )
    if prefix is None:
        return None, {}
    depth = len(prefix.parts) - bool(prefix.anchor)
    if prefix.parts and prefix.parts[0].endswith(":"):
        depth -= 1
    if depth < 2:
        return None, {}
    return str(prefix), {
        path: str(value.relative_to(prefix)) for path, value in qualified.items()
    }


def _flame_tree(run: RunBurn, top: int | None) -> Tree:
    root = run.flamegraph
    leaves = sorted(
        (
            (stage.name, category.name, leaf)
            for stage in root.children.values()
            for category in stage.children.values()
            for leaf in category.children.values()
        ),
        key=lambda leaf: (-leaf[2].quadratic_tokens, leaf[0], leaf[1], leaf[2].name),
    )
    targets = {
        block.target_path
        for session in run.sessions
        for block in session.blocks
        if block.target_path
    }
    prefix, short = _path_prefix(targets)
    if prefix is not None:
        console.print(Text(f"Path prefix: {prefix}"))
    tree = Tree(_flame_label(root.name, root))
    for stage, category, leaf in leaves[:top]:
        name = " → ".join((stage, category, short.get(leaf.name, leaf.name)))
        tree.add(_flame_label(name, leaf))
    if top is not None and len(leaves) > top:
        tree.add(Text(f"… +{len(leaves) - top} more"))
    return tree


def _findings(run: RunBurn) -> None:
    table = Table("Detector", "Finding", box=box.SIMPLE)
    for finding in tool_output_explosion(run):
        block = finding.block
        location = block.target_path or block.tool_name or block.kind
        table.add_row(
            "tool_output_explosion",
            Text(
                f"{location} · {block.quadratic_tokens:,} tok · "
                f"{_usd(block.quadratic_cost_usd if block.cost_known else None)}"
                f" · {block.session_percent:.1f}% of session / {block.run_percent:.1f}% of run"
                f" · save {finding.saved_tokens:,} tok / {_usd(finding.saved_cost_usd)}\n{block.preview}"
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
                        f"save {finding.saved_tokens:,} tok / {_usd(finding.saved_cost_usd)}",
                    ]
                )
            ),
        )
    for finding in thrashing_loop(run):
        reason = "repeated arguments" if finding.repeated_args else "consecutive errors"
        table.add_row(
            "thrashing_loop",
            Text(
                f"{finding.tool_name} · {len(finding.calls)} · {reason}"
                f" · save {finding.saved_tokens:,} tok / {_usd(finding.saved_cost_usd)}"
            ),
        )
    for finding in schema_tax(run):
        unused = ", ".join(finding.unused_tools) or "—"
        table.add_row(
            "schema_tax",
            Text(
                f"session {finding.session_id} · {finding.input_percent:.2f}% · unused {unused}"
                f" · save {finding.saved_tokens:,} tok / {_usd(finding.saved_cost_usd)}"
            ),
        )
    if table.row_count:
        console.print(table)


@app.command()
def report(
    ctx: typer.Context,
    run_id: Annotated[int, typer.Argument(min=1)],
    db: DatabaseOption = None,
    top: Annotated[int, typer.Option("--top", min=1)] = 15,
    all_blocks: Annotated[bool, typer.Option("--all")] = False,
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
    console.print(_flame_tree(burn, None if all_blocks else top))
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
                        _usd(turn["cache_bust_cost_usd"]),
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
    ingest_token: Annotated[
        str | None, typer.Option(envvar="BURNDIFF_INGEST_TOKEN", show_default=False)
    ] = None,
) -> None:
    """Serve the local profiler and comparison UI with optional batch ingest."""
    from .web.app import serve

    serve(
        db or ctx.obj, host, port, open_browser=not no_open, ingest_token=ingest_token
    )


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
