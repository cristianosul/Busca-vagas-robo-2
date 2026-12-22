from scripts.auditar_powerbi_metadados_direto import (
    is_allowed_url,
    load_target,
)

TARGET = load_target("sine_mg_public_powerbi")
EFFECTIVE_URL = TARGET["endpoint"] + "?preferReadOnlySession=true"


def test_allows_exact_public_get_url_with_read_only_query():
    assert is_allowed_url(EFFECTIVE_URL, TARGET)


def test_allows_exact_base_endpoint_for_manifest_validation():
    assert is_allowed_url(TARGET["endpoint"], TARGET, include_query=False)


def test_blocks_other_host():
    assert not is_allowed_url(EFFECTIVE_URL.replace(
        "wabi-brazil-south-b-primary-api.analysis.windows.net",
        "app.powerbi.com",
    ), TARGET)


def test_blocks_lookalike_host():
    assert not is_allowed_url(
        "https://wabi-brazil-south-b-primary-api.analysis.windows.net.attacker.example"
        + TARGET["allowed_path"] + "?preferReadOnlySession=true",
        TARGET,
    )


def test_blocks_other_path_and_querydata():
    assert not is_allowed_url(TARGET["endpoint"] + "/querydata?preferReadOnlySession=true", TARGET)


def test_blocks_http_and_unexpected_port():
    assert not is_allowed_url(EFFECTIVE_URL.replace("https://", "http://"), TARGET)
    assert not is_allowed_url(EFFECTIVE_URL.replace(".net/", ".net:8443/"), TARGET)


def test_blocks_additional_or_changed_query_parameters():
    assert not is_allowed_url(TARGET["endpoint"] + "?preferReadOnlySession=false", TARGET)
    assert not is_allowed_url(TARGET["endpoint"] + "?preferReadOnlySession=true&x=1", TARGET)
    assert not is_allowed_url(TARGET["endpoint"] + "?token=secret", TARGET)


def test_blocks_credentials_and_fragment():
    assert not is_allowed_url(
        EFFECTIVE_URL.replace("https://", "https://user:pass@"),
        TARGET,
    )
    assert not is_allowed_url(EFFECTIVE_URL + "#fragment", TARGET)


def test_manifest_limits_run_to_one_request():
    assert TARGET["max_requests"] == 1
    assert TARGET["query"] == {"preferReadOnlySession": "true"}
