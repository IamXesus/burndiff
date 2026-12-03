import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from typer.testing import CliRunner

from burndiff.cli import app

FIXTURES = Path(__file__).parent / "fixtures"
runner = CliRunner()


@pytest.mark.parametrize(
    ("filename", "source", "calls", "sessions"),
    [
        ("antigravity_sample.jsonl", "antigravity", 1, 1),
        ("codex_sample.jsonl", "codex", 2, 1),
        ("claude_sample.jsonl", "claude", 2, 2),
    ],
)
def test_cli_import_runs_inspect_and_repeat(
    tmp_path, filename, source, calls, sessions
):
    db = tmp_path / "test.db"
    env = {"BURNDIFF_DB_PATH": str(db)}
    first = runner.invoke(app, ["import", str(FIXTURES / filename)], env=env)
    repeat = runner.invoke(
        app, ["import", str(FIXTURES / filename), "--format", source], env=env
    )
    assert first.exit_code == repeat.exit_code == 0, (first.output, repeat.output)
    assert f"Imported run 1 ({source})" in first.stdout
    assert f"Already imported run 1 ({source})" in repeat.stdout
    if source == "antigravity":
        assert "Skipped 1 malformed JSONL line(s)." in first.stderr
    listing = runner.invoke(app, ["runs"], env=env)
    assert listing.exit_code == 0 and source in listing.stdout
    inspection = runner.invoke(app, ["inspect", "1"], env=env)
    assert inspection.exit_code == 0 and f"Model calls: {calls}" in inspection.stdout
    assert "provider" in inspection.stdout
    if source == "claude":
        assert "Session claude-demo (sidechain)" in inspection.stdout
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == sessions
        assert conn.execute("SELECT COUNT(*) FROM turns").fetchone()[0] == calls


def test_cli_explicit_db_overrides_env_and_reports_unknown_run(tmp_path):
    file = str(FIXTURES / "codex_sample.jsonl")
    env_db = tmp_path / "env.db"
    explicit = str(tmp_path / "explicit.db")
    env = {"BURNDIFF_DB_PATH": str(env_db)}
    result = runner.invoke(app, ["--db", explicit, "import", file], env=env)
    assert result.exit_code == 0, result.output
    listing = runner.invoke(app, ["runs", "--db", explicit], env=env)
    assert listing.exit_code == 0 and "codex" in listing.stdout
    missing = runner.invoke(app, ["inspect", "99", "--db", explicit], env=env)
    assert missing.exit_code == 1 and "Run 99 was not found." in missing.stderr
    assert not env_db.exists()


def test_cli_bad_input_does_not_log_transcript_content(tmp_path):
    transcript = tmp_path / "unknown.jsonl"
    transcript.write_text('{"ignored":"sk-synthetic-marker"}\n', encoding="utf-8")
    result = runner.invoke(
        app, ["import", str(transcript), "--db", str(tmp_path / "test.db")]
    )
    assert result.exit_code == 1
    assert "Could not detect the transcript format" in result.stderr
    assert "sk-synthetic-marker" not in result.output
