from scripts.auditar_powerbi_metadados_direto import is_allowed_url, load_target

TARGET = load_target("sine_mg_public_powerbi")


def test_allows_only_exact_https_endpoint():
    assert is_allowed_url(TARGET["endpoint"], TARGET)


def test_blocks_other_host():
    assert not is_allowed_url("https://app.powerbi.com/view", TARGET)


def test_blocks_lookalike_host():
    assert not is_allowed_url("https://wabi-brazil-south-b-primary-api.analysis.windows.net.attacker.example/public/reports/87c59407-9ce3-46a1-b354-11284dbb3dab/modelsAndExploration", TARGET)


def test_blocks_other_path():
    assert not is_allowed_url(TARGET["endpoint"] + "/querydata", TARGET)


def test_blocks_http():
    assert not is_allowed_url(TARGET["endpoint"].replace("https://", "http://"), TARGET)


def test_blocks_query_and_fragment():
    assert not is_allowed_url(TARGET["endpoint"] + "?token=secret", TARGET)
    assert not is_allowed_url(TARGET["endpoint"] + "#fragment", TARGET)


def test_blocks_credentials_and_unexpected_port():
    assert not is_allowed_url(TARGET["endpoint"].replace("https://", "https://user:pass@"), TARGET)
    assert not is_allowed_url(TARGET["endpoint"].replace(".net/", ".net:8443/"), TARGET)


def test_manifest_caps_requests_at_two():
    assert TARGET["max_requests"] == 2
