import pytest

from burndiff.proxy.tagger import tag_request


def test_url_tags_override_headers_and_keep_raw_routing():
    path, headers, tags = tag_request(
        b"/t/flow=kandev,ver=v12,stage=plan,run=task-42/v1/chat/completions",
        [
            (b"X-BurnDiff-Stage", b"dev"),
            (b"x-burndiff-other", b"internal"),
            (b"X-BurnDiff-Session", b"session-a"),
            (b"authorization", b"synthetic"),
        ],
    )
    assert path == b"/v1/chat/completions"
    assert headers == [(b"authorization", b"synthetic")]
    assert tags == {
        "flow": "kandev",
        "ver": "v12",
        "stage": "plan",
        "run": "task-42",
        "session": "session-a",
    }


def test_defaults_and_encoded_tag_values():
    assert tag_request(b"/v1/messages", [(b"X-Burndiff-Ver", b"v2")])[2] == {
        "flow": "default",
        "ver": "v2",
        "stage": "default",
        "run": "default",
    }
    path, _, tags = tag_request(
        b"/t/run=task%2C2,session=one%2Ftwo/v1beta/models/gemini%2D2.5-flash%3AgenerateContent",
        [(b"x-burndiff-session", b"ignored")],
    )
    assert path == b"/v1beta/models/gemini%2D2.5-flash%3AgenerateContent"
    assert tags["run"] == "task,2"
    assert tags["session"] == "one/two"


@pytest.mark.parametrize(
    "path", [b"/t/run", b"/t/bad=x/v1/messages", b"/t/run=%FF/v1/messages"]
)
def test_invalid_tag_route_is_rejected(path):
    with pytest.raises(ValueError):
        tag_request(path, [])
