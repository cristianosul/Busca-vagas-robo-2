from scripts.inventariar_json_sine_mg import inventory, is_allowed

TARGET = {
    "allowed_host": "wabi-brazil-south-b-primary-api.analysis.windows.net",
    "allowed_path": "/public/reports/87c59407-9ce3-46a1-b354-11284dbb3dab/modelsAndExploration"
}

def test_exact_url_allowed():
    url = "https://wabi-brazil-south-b-primary-api.analysis.windows.net/public/reports/87c59407-9ce3-46a1-b354-11284dbb3dab/modelsAndExploration?preferReadOnlySession=true"
    assert is_allowed(url, TARGET)

def test_wrong_host_blocked():
    url = "https://example.com/public/reports/87c59407-9ce3-46a1-b354-11284dbb3dab/modelsAndExploration?preferReadOnlySession=true"
    assert not is_allowed(url, TARGET)

def test_wrong_path_blocked():
    url = "https://wabi-brazil-south-b-primary-api.analysis.windows.net/public/reports/other/modelsAndExploration?preferReadOnlySession=true"
    assert not is_allowed(url, TARGET)

def test_extra_query_blocked():
    url = "https://wabi-brazil-south-b-primary-api.analysis.windows.net/public/reports/87c59407-9ce3-46a1-b354-11284dbb3dab/modelsAndExploration?preferReadOnlySession=true&x=1"
    assert not is_allowed(url, TARGET)

def test_inventory_reports_structure_not_row_values():
    payload = {"models": [{"name": "Model", "tables": [{"name": "Vagas", "columns": [{"name": "Município", "dataType": "string"}], "rows": [{"Município": "Exemplo"}]}]}]}
    result = inventory(payload)
    assert result["root_keys"] == ["models"]
    assert any(x["value"] == "Vagas" for x in result["safe_metadata_values"])
    assert not any(x.get("value") == "Exemplo" for x in result["safe_metadata_values"])
