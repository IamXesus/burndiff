import pytest

from burndiff.ir.scrub import scrub, scrub_text


@pytest.mark.parametrize(
    "header",
    [
        "Authorization",
        "x-api-key",
        "X-Goog-Api-Key",
        "api-key",
        "Cookie",
        "Proxy-Authorization",
    ],
)
def test_redacts_sensitive_headers_from_structures_and_text(header):
    assert scrub({"headers": {header: "synthetic value", "type": "json"}}) == {
        "headers": {header: "[REDACTED]", "type": "json"},
    }
    assert scrub({"headers": [[header, "synthetic value"]]}) == {
        "headers": [[header, "[REDACTED]"]],
    }
    assert scrub_text(f"{header}: synthetic value\nOther: visible") == (
        f"{header}: [REDACTED]\nOther: visible"
    )
    assert scrub_text(f'{{"{header}":"synthetic value","other":"visible"}}') == (
        f'{{"{header}":"[REDACTED]","other":"visible"}}'
    )


def test_redacts_query_credentials_and_known_token_prefixes():
    url = "https://example.invalid/?key=demo&api_key=demo&token=demo&Access_Token=demo&mode=read#x"
    assert scrub_text(url) == (
        "https://example.invalid/?key=[REDACTED]&api_key=[REDACTED]&token=[REDACTED]"
        "&Access_Token=[REDACTED]&mode=read#x"
    )
    samples = [
        "Bearer demo-token",
        "sk-synthetic",
        "sk-ant-synthetic",
        "AIzaSynthetic",
        "ghp_synthetic",
        "gho_synthetic",
        "ghu_synthetic",
        "ghs_synthetic",
        "ghr_synthetic",
        "glpat-synthetic",
    ]
    assert scrub_text(", ".join(samples)) == ", ".join(["[REDACTED]"] * len(samples))
