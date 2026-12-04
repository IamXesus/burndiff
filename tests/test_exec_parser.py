import json

import pytest

from burndiff.analysis import exec_parser
from burndiff.analysis.exec_parser import (
    is_exec_output_error,
    parse_exec_js,
    parse_shell_cmd,
)
from burndiff.analysis.prompt import prompt_blocks
from burndiff.ir import tokens


def test_exec_parser_recovers_literal_tools_and_ignores_code_examples():
    patch = json.dumps("*** Begin Patch\n*** Update File: src/a.py\n*** End Patch")
    script = f"""
        // tools.ignored({{}});
        const note = "tools.ignored({{}})";
        const results = await Promise.all([
          tools.mcp__kandev__get_task_plan_kandev({{task_id: "task-1"}}),
          tools.mcp__serena__read_file({{relative_path: "src/a.py", options: {{}}}}),
          tools.apply_patch({patch}),
          tools.view_image({{path: "/tmp/s.png"}}),
        ]);
        ALL_TOOLS.filter(x => x.name.includes("serena"));
    """
    assert [
        (op.tool_name, op.target_path, op.is_file_read) for op in parse_exec_js(script)
    ] == [
        ("kandev:get_task_plan", None, False),
        ("serena:read_file", "src/a.py", True),
        ("apply_patch", "src/a.py", False),
        ("view_image", "/tmp/s.png", False),
        ("exec:ALL_TOOLS", None, False),
    ]


def test_exec_parser_preserves_dynamic_operations_and_rejects_shell_writes():
    script = r"""
        tools.exec_command({cmd: 'sed -i s/a/b/ a.py'});
        tools.exec_command({cmd: command + ' suffix'});
        tools.exec_command({cmd: "cat a.py > a.txt"});
        tools.exec_command({cmd: "nl -ba ./src/a.py | sed -n '1,80p'"});
    """
    ops = parse_exec_js(script)
    assert [(op.target_path, op.is_file_read) for op in ops] == [
        (None, False),
        (None, False),
        (None, False),
        ("./src/a.py", True),
    ]
    assert parse_exec_js('const text = "tools.foo()";')[0].tool_name == "exec"


def test_shell_lexer_skips_large_scripts_and_preserves_literal_reads(monkeypatch):
    lexed = []
    shlex = exec_parser.shlex.shlex

    def bounded_lexer(text, **kwargs):
        lexed.append(text)
        assert len(text) <= 4096
        return shlex(text, **kwargs)

    monkeypatch.setattr(exec_parser.shlex, "shlex", bounded_lexer)
    body = "print('details')" * 700
    heredoc = f"python - <<EOF\n{body}\nEOF"
    inline = f'python -c "{body}"'
    assert parse_shell_cmd(heredoc).args_key == heredoc
    assert parse_shell_cmd(inline).target_path is None
    assert lexed == []
    assert parse_shell_cmd(f'cat "src/a b.py" | {inline}').target_path == "src/a b.py"
    assert parse_shell_cmd(f"cat src/a.py | {inline}; echo done").target_path is None
    assert parse_shell_cmd("rg -n 'def test_' tests/test_exec_parser.py").is_file_read
    assert parse_shell_cmd("rg 'def test_'").target_path is None
    code = 'tools.exec_command({cmd:"head -n 3 src/file.py"})'
    ops = parse_exec_js(code)
    assert isinstance(ops, tuple) and ops[0].target_path == "src/file.py"
    assert parse_exec_js(code) is ops


@pytest.mark.parametrize(
    ("output", "error"),
    [
        ({"exit_code": 0, "output": '{"exit_code":1,"error_class":"example"}'}, False),
        ('Script completed in 1s\nOutput:\n{"exit_code":0,"error_class":"x"}', False),
        ('Script completed in 1s\nOutput:\n{"exit_code":1}', True),
        ("Script failed in 1s\nOutput:\nTypeError", True),
        ("Chunk ID: x\nProcess exited with code 0\nOutput:\nScript failed", False),
        ("Chunk ID: x\nProcess exited with code 1\nOutput:\ncheck", True),
    ],
)
def test_exec_status_uses_envelope_and_ignores_stdout(output, error):
    assert is_exec_output_error(output) is error


def test_image_payloads_use_vision_budget_and_short_code_stays_text(monkeypatch):
    class Encoding:
        def encode_ordinary(self, text):
            assert uri not in text and data not in text
            return text.split()

    data = "QmFz" * 56_250
    uri = f"data:image/jpeg;base64,{data}"
    code = 'f"data:image/jpeg;base64,{b64}"'
    monkeypatch.setattr(tokens, "_encoding", lambda: Encoding())
    vision = tokens.estimate_image_tokens(168_750)
    assert vision == pytest.approx(928, abs=5)
    assert tokens.count_tokens(uri) == vision
    assert tokens.count_tokens(f"one two {uri}") == 2 + vision
    assert tokens.count_tokens(code) == 1
    request = {
        "input": [
            {
                "role": "user",
                "content": [
                    {"type": "input_image", "image_url": uri},
                    {"type": "image_url", "image_url": {"url": uri}},
                    {"inlineData": {"mimeType": "image/jpeg", "data": data}},
                    {"type": "input_text", "text": uri},
                    {"type": "input_text", "text": code},
                ],
            },
        ],
    }
    blocks = [block for _, block in prompt_blocks("openai_responses", request)]
    assert [(block.kind, block.token_count) for block in blocks] == [
        ("image", vision),
        ("image", vision),
        ("image", vision),
        ("image", vision),
        ("msg", None),
    ]
    assert blocks[-1].content == code
    assert all(len(block.content) < 120 for block in blocks)
