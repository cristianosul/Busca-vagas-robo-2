import json
from pathlib import Path

from scripts.auditar_powerbi_metadados_publicos import (
    is_allowed_request,
    is_metadata_route,
    load_target,
    safe_url_summary,
)

TARGET_ID = "sine_mg_public_powerbi"
TARGET = load_target(TARGET_ID)
API_HOST = "wabi-brazil-south-b-primary-api.analysis.windows.net"
API_PATH = "/public/reports/87c59407-9ce3-46a1-b354-11284dbb3dab/modelsAndExploration"


def test_allows_exact_public_view_get():
    assert is_allowed_request("GET", "https://app.powerbi.com/view?r=public", TARGET)


def test_allows_exact_regional_metadata_get():
    assert is_allowed_request("GET", f"https://{API_HOST}{API_PATH}", TARGET)


def test_allows_head_on_exact_metadata_route():
    assert is_allowed_request("HEAD", f"https://{API_HOST}{API_PATH}", TARGET)


def test_blocks_post_even_on_metadata_route():
    assert not is_allowed_request("POST", f"https://{API_HOST}{API_PATH}", TARGET)


def test_blocks_querydata_path():
    assert not is_allowed_request("GET", f"https://{API_HOST}/public/reports/querydata", TARGET)


def test_blocks_other_api_path_on_same_host():
    assert not is_allowed_request("GET", f"https://{API_HOST}/public/reports/other", TARGET)


def test_blocks_other_host():
    assert not is_allowed_request("GET", "https://api.powerbi.com/public/reports/x", TARGET)


def test_blocks_http_and_lookalike_hosts():
    assert not is_allowed_request("GET", f"http://{API_HOST}{API_PATH}", TARGET)
    assert not is_allowed_request("GET", f"https://{API_HOST}.evil.example{API_PATH}", TARGET)


def test_blocks_credentials_and_nonstandard_port():
    assert not is_allowed_request("GET", f"https://user:pass@{API_HOST}{API_PATH}", TARGET)
    assert not is_allowed_request("GET", f"https://{API_HOST}:8443{API_PATH}", TARGET)


def test_blocks_mutating_and_unlisted_methods():
    for method in ("PUT", "PATCH", "DELETE", "OPTIONS", "CONNECT"):
        assert not is_allowed_request(method, f"https://{API_HOST}{API_PATH}", TARGET)


def test_metadata_route_detects_only_exact_regional_route():
    assert is_metadata_route(f"https://{API_HOST}{API_PATH}?x=1", TARGET)
    assert not is_metadata_route(f"https://{API_HOST}/public/reports/querydata", TARGET)


def test_url_summary_does_not_expose_query_or_fragment():
    result = safe_url_summary(f"https://{API_HOST}{API_PATH}?token=secret#page=2")
    assert result == {"scheme": "https", "host": API_HOST, "path": API_PATH}
    assert "secret" not in str(result)


def test_manifest_has_only_two_explicit_routes():
    assert len(TARGET["allowed_routes"]) == 2
    assert all(route["methods"] == ["GET", "HEAD"] for route in TARGET["allowed_routes"])
    assert TARGET["max_metadata_requests"] <= 3
