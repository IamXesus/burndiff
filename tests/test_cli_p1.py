import sqlite3
from contextlib import closing
from importlib.metadata import version
from pathlib import Path

import pytest
from typer.testing import CliRunner

from burndiff import __version__
from burndiff.cli import app
from burndiff.ir.db import connect
from burndiff.ir.models import Block, Session, Turn, Usage
from burndiff.ir.repo import Repository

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


@pytest.mark.parametrize("flag", ["--version", "-V"])
def test_cli_version_comes_from_package(flag):
    result = runner.invoke(app, [flag])
    assert result.exit_code == 0
    assert result.stdout.strip() == __version__ == version("burndiff") == "0.3.2"


@pytest.mark.parametrize("flag", ["--flow", "--ver", "--stage", "--run"])
@pytest.mark.parametrize("value", ["", " \t"])
def test_cli_empty_import_tags_fail_before_creating_database(tmp_path, flag, value):
    db = tmp_path / "test.db"
    result = runner.invoke(
        app,
        ["--db", str(db), "import", str(FIXTURES / "codex_sample.jsonl"), flag, value],
    )
    assert result.exit_code == 1
    assert f"{flag} must not be empty." in result.stderr
    assert not db.exists()


def _report_db(tmp_path, paths):
    db = tmp_path / "report.db"
    with closing(connect(db)) as conn:
        repo = Repository(conn)
        run_id = repo.upsert_run("claude", "rank", "Report")["id"]
        for stage, group in (("plan", paths[::2]), ("dev", paths[1::2])):
            blocks = [
                Block("file_read", "a" * (paths.index(path) + 1), target_path=path)
                for path in group
            ]
            repo.write_turns(
                run_id,
                [
                    Turn(
                        Session(stage),
                        0,
                        "anthropic",
                        model="claude-sonnet-4",
                        usage=Usage(1000),
                        blocks=blocks,
                        meta={"tags": {"stage": stage}},
                    )
                ],
            )
        repo.complete_run(run_id, 0)
    return db


def test_report_global_top_and_all(tmp_path, monkeypatch):
    monkeypatch.setattr("burndiff.analysis.quadratic.count_tokens", len)
    monkeypatch.setattr("burndiff.ir.repo.count_tokens", len)
    paths = [f"/data/tasks/app/src/file-{i:02d}.py" for i in range(18)]
    db = _report_db(tmp_path, paths)

    def report(*flags):
        result = runner.invoke(
            app, ["--db", str(db), "report", "1", *flags], env={"COLUMNS": "160"}
        )
        assert result.exit_code == 0, result.output
        return result.stdout

    default = report()
    assert "… +3 more" in default and "file-02.py" not in default
    assert "file-03.py" in default
    top = report("--top", "2")
    assert "… +16 more" in top and "dev → file_read → file-15.py" not in top
    assert top.index("dev → file_read → file-17.py") < top.index(
        "plan → file_read → file-16.py"
    )
    everything = report("--top", "2", "--all")
    assert " more" not in everything
    assert all(f"file-{i:02d}.py" in everything for i in range(18))
    invalid = runner.invoke(app, ["--db", str(db), "report", "1", "--top", "0"])
    assert invalid.exit_code == 2


@pytest.mark.parametrize(
    ("paths", "prefix", "display"),
    [
        (
            ["/data/tasks/app/src/a.py", "/data/tasks/app/tests/b.py"],
            "/data/tasks/app",
            ["src/a.py", "tests/b.py"],
        ),
        (
            ["config/example.toml", "src/app.py"],
            None,
            ["config/example.toml", "src/app.py"],
        ),
        (["/a/b.py", "/c/d.py"], None, ["/a/b.py", "/c/d.py"]),
        ([r"C:\repo\sub\a.py", r"C:\repo\sub\b.py"], "C:/repo/sub", ["a.py", "b.py"]),
    ],
)
def test_report_shortens_only_shared_path_prefix(tmp_path, paths, prefix, display):
    db = _report_db(tmp_path, paths)
    result = runner.invoke(
        app, ["--db", str(db), "report", "1"], env={"COLUMNS": "160"}
    )
    assert result.exit_code == 0, result.output
    if prefix:
        assert f"Path prefix: {prefix}" in result.stdout
    else:
        assert "Path prefix:" not in result.stdout
    for path in display:
        assert f"→ file_read → {path} ·" in result.stdout
