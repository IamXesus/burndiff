import pytest

from burndiff.ir.classify import classify_proxy_request, extract_kandev_meta
from burndiff.proxy.tagger import parse_tags

TASK = "c1ed-1234"
SESSION = "b32a-5678"


def _user(text):
    return {"role": "user", "content": [{"type": "input_text", "text": text}]}


def _workflow(heading):
    return _user(
        f"<kandev-system>\nKandev Task ID: {TASK}\nKandev Session ID: {SESSION}\n"
        "</kandev-system>\n## Workflow instructions\n"
        f"<!-- /workflow-instructions -->\n[{heading} — DO WORK]\n"
        "# Заголовок задачи\nСм. [SPEC — DEFINE...] для контекста."
    )


@pytest.mark.parametrize(
    ("heading", "stage"),
    [
        ("SPEC", "spec"),
        ("PLAN REVIEW", "plan-review"),
        ("WORK", "work"),
        ("ORCHESTRATOR", "orchestrator"),
        ("REVIEW", "review"),
        ("TEST & QA", "qa"),
        ("PRODUCTION", "production"),
        ("QUICK CHAT", "quick-chat"),
    ],
)
def test_first_workflow_user_heading_and_prompt_cache_key(heading, stage):
    request = {
        "input": [
            _user("# AGENTS.md\n[PRODUCTION — цитата]"),
            {"role": "assistant", "content": "[REVIEW — IGNORE]"},
            _workflow(heading),
            _workflow("REVIEW"),
        ],
        "prompt_cache_key": "01a2",
        "client_metadata": {"session_id": "metadata-1"},
        "previous_response_id": "resp_prior",
    }
    result = classify_proxy_request("openai_responses", request, {})
    assert (result.run_key, result.run_kind, result.stage, result.session_key) == (
        f"kandev:{TASK}",
        "kandev",
        stage,
        "pck:01a2",
    )
    assert result.label == "Заголовок задачи"
    assert result.kandev_session_id == SESSION


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"client_metadata": {"session_id": "s1", "thread_id": "thr-8"}}, "session:s1"),
        (
            {"client_metadata": {"thread_id": "thr-8"}, "thread_id": "thr-9"},
            "thread:thr-8",
        ),
        ({"thread_id": "thr-9"}, "thread:thr-9"),
        ({"session_id": "top-s1"}, "session:top-s1"),
        ({"conversation_id": "c1"}, "conversation:c1"),
        ({}, f"kandev:{SESSION}"),
    ],
)
def test_metadata_identity_precedes_previous_response(payload, expected):
    result = classify_proxy_request(
        "openai_responses",
        payload | {"input": [_workflow("SPEC")], "previous_response_id": "resp_1"},
        {},
    )
    assert result.session_key == expected


def test_explicit_tag_keys_and_path_override_automatic_identity():
    path, headers, tags, explicit_keys = parse_tags(
        b"/t/run=task-42,stage=plan/v1/responses",
        [(b"X-Burndiff-Stage", b"work"), (b"x-burndiff-session", b"manual")],
    )
    assert (path, headers, explicit_keys) == (
        b"/v1/responses",
        [],
        {"run", "stage", "session"},
    )
    result = classify_proxy_request(
        "openai_responses",
        {"input": [_workflow("SPEC")], "prompt_cache_key": "01a2"},
        {key: tags[key] for key in explicit_keys},
    )
    assert (result.run_kind, result.label, result.stage) == (
        "tagged",
        "task-42",
        "plan",
    )
    assert result.session_key.startswith("tag:")


@pytest.mark.parametrize(
    ("provider", "payload", "model"),
    [
        (
            "openai_chat",
            {"messages": [{"role": "system", "content": "Answer briefly"}, _user("x")]},
            "Qwen3.8-27B-test",
        ),
        (
            "openai_responses",
            {"input": [_user("x")], "tools": [{"type": "web_search"}]},
            "gpt-6.2-sol",
        ),
    ],
)
def test_untagged_background_calls(provider, payload, model):
    result = classify_proxy_request(provider, payload | {"model": model}, {})
    assert (result.run_key, result.run_kind, result.is_single_turn) == (
        f"bg:{provider}:{model}",
        "background",
        True,
    )


def test_kandev_titles_from_related_task_tool_and_static_title_call():
    text = (
        f"Kandev Task ID: {TASK}\n</kandev-system>\n[WORK — EXECUTE]\nTitle from prompt"
    )
    related = [
        {"name": "mcp__kandev__list_related_tasks_kandev", "call_id": "a"},
        {
            "type": "function_call_output",
            "call_id": "a",
            "output": {
                "tasks": [
                    {"id": "unrelated", "title": "wrong"},
                    {"id": TASK, "title": "Title from Kandev"},
                ]
            },
        },
    ]
    assert extract_kandev_meta(text, related)["label"] == "Title from Kandev"
    code = {
        "type": "custom_tool_call",
        "name": "exec",
        "input": 'await tools.mcp__kandev__set_task_title_kandev({task_id: "self", title: "New title"})',
    }
    assert extract_kandev_meta(text, [*related, code])["label"] == "New title"
