import importlib.util
import json
from pathlib import Path

SCRIPT = Path(__file__).parents[1] / "scripts" / "mapear_estrutura_metadados_sine_mg.py"
spec = importlib.util.spec_from_file_location("sine_mg_structural_metadata", SCRIPT)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

TARGET = {
    "allowed_host": "wabi-brazil-south-b-primary-api.analysis.windows.net",
    "models_path": "/public/reports/87c59407-9ce3-46a1-b354-11284dbb3dab/modelsAndExploration",
}


def sample_payload():
    return {
        "model": {
            "semanticModel": {
                "tables": {
                    "SECRET_DYNAMIC_TABLE_KEY": {
                        "name": "private-table-display-value",
                        "columns": [
                            {"name": "Municipio", "dataType": "string"},
                            {"name": "PCD", "dataType": "boolean"},
                        ],
                    }
                },
                "relationships": [{
                    "fromTable": "table-a", "fromColumn": "Municipio",
                    "toTable": "table-b", "toColumn": "Municipio",
                }],
            }
        },
        "exploration": {
            "sections": [{
                "visualContainers": [{
                    "content": {
                        "visual": {
                            "query": {
                                "From": [{"Name": "v", "Entity": "vagas_posto"}],
                                "Select": [{"Column": {"Property": "Municipio"}}],
                                "Where": [{"Literal": {"Value": "PRIVATE_FILTER_VALUE"}}],
                            },
                            "filterConfig": {
                                "filters": [{"Field": {"Property": "PCD"}, "Values": ["PRIVATE_FILTER_VALUE"]}]
                            },
                        },
                        "dataTransforms": {"Rows": [{"private_row": "PRIVATE_RECORD_DATA"}]},
                    }
                }]
            }]
        },
        "untrusted_dynamic_root_key": {"name": "DO_NOT_EMIT_DYNAMIC_VALUE"},
    }


def test_exact_readonly_endpoint_only():
    good = (
        "https://wabi-brazil-south-b-primary-api.analysis.windows.net"
        "/public/reports/87c59407-9ce3-46a1-b354-11284dbb3dab"
        "/modelsAndExploration?preferReadOnlySession=true"
    )
    assert mod.allowed_url(good, TARGET)
    assert not mod.allowed_url(good.replace("preferReadOnlySession=true", "preferReadOnlySession=false"), TARGET)
    assert not mod.allowed_url(good.replace("modelsAndExploration", "querydata"), TARGET)
    assert not mod.allowed_url(good.replace("https://", "http://"), TARGET)
    assert not mod.allowed_url(good + "&extra=1", TARGET)


def test_maps_structural_containers_without_values():
    result = mod.summarize_structure(sample_payload())
    properties = {entry["property"] for entry in result["semantic_collections"]}
    assert "tables" in properties
    assert "columns" in properties
    assert "relationships" in properties
    assert result["scalar_values_emitted"] is False
    rendered = json.dumps(result, ensure_ascii=False)
    for forbidden in (
        "private-table-display-value", "PRIVATE_FILTER_VALUE",
        "PRIVATE_RECORD_DATA", "SECRET_DYNAMIC_TABLE_KEY",
        "DO_NOT_EMIT_DYNAMIC_VALUE",
    ):
        assert forbidden not in rendered


def test_dynamic_dictionary_keys_are_not_emitted_in_paths_or_profiles():
    result = mod.summarize_structure(sample_payload())
    rendered = json.dumps(result, ensure_ascii=False)
    assert "SECRET_DYNAMIC_TABLE_KEY" not in rendered
    assert "untrusted_dynamic_root_key" not in rendered
    assert "<dynamic-key>" in rendered
    assert result["dynamic_dictionary_keys_emitted"] is False


def test_sensitive_branches_are_not_traversed():
    result = mod.summarize_structure(sample_payload())
    rendered = json.dumps(result, ensure_ascii=False)
    assert "dataTransforms" not in rendered
    assert "Rows" not in rendered
    assert "Literal" not in rendered
    assert "Values" not in rendered


def test_embedded_json_shape_is_decoded_without_emitting_scalar_values():
    payload = {"model": json.dumps({
        "tables": [{"name": "SECRET_TABLE", "columns": [{"name": "SECRET_COLUMN"}]}],
        "rows": [{"secret": "SECRET_ROW"}],
    })}
    result = mod.summarize_structure(payload)
    rendered = json.dumps(result, ensure_ascii=False)
    assert "tables" in {item["property"] for item in result["semantic_collections"]}
    assert "SECRET_TABLE" not in rendered
    assert "SECRET_COLUMN" not in rendered
    assert "SECRET_ROW" not in rendered


def test_no_database_post_or_querydata_capabilities():
    source = SCRIPT.read_text(encoding="utf-8").lower()
    assert 'client.stream("get"' in source
    assert "client.post(" not in source
    assert '"querydata_called": false' in source
    assert '"database_access": false' in source
    assert '"neon_access": false' in source
    assert '"writes_performed": false' in source
    assert '"publishing_enabled": false' in source


def test_limits_are_bounded():
    assert mod.MAX_RESPONSE_BYTES == 1_048_576
    assert 0 < mod.MAX_NODES <= 10_000
    assert 0 < mod.MAX_PROFILE_ENTRIES <= 200
    assert 0 < mod.MAX_ARRAY_ITEMS <= 20
