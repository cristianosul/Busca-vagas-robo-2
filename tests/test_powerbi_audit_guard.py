from scripts.auditar_powerbi_publico import (
    is_allowed_request,
    is_powerbi_data_query,
    safe_url_summary,
)

ALLOWED = {"app.powerbi.com"}


def test_allows_get_to_exact_powerbi_host():
    assert is_allowed_request("GET", "https://app.powerbi.com/view?r=token", ALLOWED)


def test_allows_head_to_exact_powerbi_host():
    assert is_allowed_request("HEAD", "https://app.powerbi.com/", ALLOWED)


def test_blocks_post_even_to_allowed_host():
    assert not is_allowed_request("POST", "https://app.powerbi.com/view", ALLOWED)


def test_blocks_external_api_host():
    assert not is_allowed_request(
        "GET", "https://wabi-brazil-south-api.analysis.windows.net/public/reports/querydata", ALLOWED
    )


def test_blocks_http():
    assert not is_allowed_request("GET", "http://app.powerbi.com/view", ALLOWED)


def test_blocks_lookalike_hostname():
    assert not is_allowed_request("GET", "https://app.powerbi.com.attacker.example/view", ALLOWED)


def test_blocks_non_read_methods():
    for method in ("PUT", "PATCH", "DELETE", "OPTIONS", "CONNECT"):
        assert not is_allowed_request(method, "https://app.powerbi.com/view", ALLOWED)


def test_rejects_credentials_and_unexpected_port():
    assert not is_allowed_request("GET", "https://user:pass@app.powerbi.com/view", ALLOWED)
    assert not is_allowed_request("GET", "https://app.powerbi.com:8443/view", ALLOWED)


def test_detects_blocked_powerbi_querydata_post():
    assert is_powerbi_data_query(
        "POST", "https://wabi-brazil-south-api.analysis.windows.net/public/reports/querydata"
    )


def test_does_not_label_get_as_data_query():
    assert not is_powerbi_data_query(
        "GET", "https://app.powerbi.com/view?r=token"
    )


def test_url_summary_removes_query_and_fragment():
    summary = safe_url_summary("https://app.powerbi.com/view?r=secret-token#page=2")
    assert summary == {"scheme": "https", "host": "app.powerbi.com", "path": "/view"}
    assert "secret-token" not in str(summary)
