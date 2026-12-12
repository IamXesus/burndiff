"""One-shot, aggregate-only diagnostics in an isolated scratch database."""

from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from .analysis.compare import summarize
from .analysis.quadratic import analyze_run, workflow_runs
from .importers.base import Format
from .importers.watch import Watcher
from .ir.db import connect
from .ir.repo import Repository


def diagnose(sources: list[Format], days: int) -> str:
    end = datetime.now(UTC)
    if Format.AUTO in sources:
        sources = [kind for kind in Format if kind != Format.AUTO]
    selected = list(dict.fromkeys(sources))
    lines = [f"Last {days} days · {', '.join(selected)}"]
    with (
        TemporaryDirectory() as directory,
        closing(connect(Path(directory) / "doctor.db")) as conn,
    ):
        watcher = Watcher(
            Path(directory) / "cursor.json",
            "doctor",
            Repository(conn).upsert_watch_batch,
            since=end - timedelta(days=days),
            until=end,
        )
        for kind in selected:
            try:
                watcher.scan([], kind)
            except (OSError, ValueError, OverflowError):
                lines.append(
                    f"{kind}: incomplete scan; check permissions and JSONL format."
                )
        count, priced, cost, estimated, tokens = conn.execute(
            "SELECT count(*), count(cost_usd), sum(cost_usd), "
            "sum(usage_source != 'provider'), sum(input_tokens + output_tokens) FROM turns"
        ).fetchone()
        lines.append(
            f"{count} turns · {tokens or 0} tokens · {estimated or 0} estimated/truncated"
        )
        amount = f"${cost:.6f}" if priced else "unknown"
        lines.append(
            f"Pricing: {priced}/{count} turns · known estimate: {amount} (not a bill)"
        )
        if watcher.undated:
            lines.append(
                f"Skipped {watcher.undated} turns without an unambiguous timestamp."
            )
        if not count:
            lines.append(
                "No dated turns. Check source access, finish a session or increase --days."
            )
        else:
            reads = busts = waste = 0
            for run in workflow_runs(conn):
                metrics, _ = summarize(analyze_run(conn, run))
                reads += metrics.re_reads
                busts += metrics.cache_busts_count
                waste += metrics.quadratic_tool_waste_tokens
            lines.append(
                f"Findings: {reads} file re-reads · {busts} cache busts · {waste} replayed tool tokens (estimated)"
            )
            if reads or waste:
                lines.append("Next: narrow tool output and reuse previous reads.")
            if busts:
                lines.append("Next: keep the prompt prefix stable between requests.")
            if priced < count:
                lines.append(
                    "Next: check local model prices; missing costs are not zero."
                )
            if not (reads or waste or busts):
                lines.append(
                    "Next: compare a longer period before drawing conclusions."
                )
    return "\n".join(lines)
