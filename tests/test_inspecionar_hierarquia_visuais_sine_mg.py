import importlib.util
import json
from pathlib import Path

SCRIPT = Path(__file__).parents[1] / "scripts" / "inspecionar_hierarquia_visuais_sine_mg.py"
spec = importlib.util.spec_from_file_location("sine_mg_hierarchy_audit", SCRIPT)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

TARGET = {
    "allowed_host": "wabi-brazil-south-b-primary-api.analysis.windows.net",
    "models_path": "/public/reports/87c59407-9ce3-46a1-b354-11284dbb3dab/modelsAndExploration",
}


def test_exact_read_only_metadata_endpoint_only():
    url = (
        "https://wabi-brazil-south-b-primary-api.analysis.windows.net"
        "/public/reports/87c59407-9ce3-46a1-b354-11284dbb3dab"
        "/modelsAndExploration?preferReadOnlySession=true"
    )
    assert mod.allowed_url(url, TARGET)
    assert not mod.allowed_url(url.replace("modelsAndExploration", "querydata"), TARGET)
    assert not mod.allowed_url(url.replace("preferReadOnlySession=true", "preferReadOnlySession=false"), TARGET)
    assert not mod.allowed_url(url.replace("https://", "http://"), TARGET)
    assert not mod.allowed_url(url + "&extra=1", TARGET)
    assert not mod.allowed_url(url.replace("analysis.windows.net", "evil.example"), TARGET)


def test_hierarchy_of_encoded_content_and_config_is_profiled_without_values():
    secret = "VALOR_DE_FILTRO_NAO_EMITIR"
    payload = {
        "exploration": {
            "sections": [{
                "visualContainers": [{
                    "content": json.dumps({
                        "visual": {
                            "visualType": "TIPO_PRIVADO_NAO_EMITIR",
                            "query": json.dumps({"queryState": {"Values": {"projections": [{"property": "Município"}]}}}),
                        }
                    }),
                    "config": json.dumps({"singleVisual": {"prototypeQuery": {"Select": [{"Name": "IDENTIFICADOR_PRIVADO"}]}}}),
                    "mysteryProperty": {"nested": [1, 2, {"leaf": "STRING_PRIVADA"}]},
                    "filters": [{"filter": {"literal": {"value": secret}}}],
                }]
            }]
        }
    }
    result = mod.summarize(payload)
    assert result["visual_count_inspected"] == 1
    visual = result["visuals"][0]
    assert visual["json_strings_parsed_count"] >= 3
    assert visual["object_count"] >= 4
    assert visual["safe_structural_family_counts"]["visual"] >= 1
    rendered = json.dumps(result, ensure_ascii=False)
    for hidden in (secret, "TIPO_PRIVADO_NAO_EMITIR", "IDENTIFICADOR_PRIVADO", "STRING_PRIVADA", "mysteryProperty"):
        assert hidden not in rendered
    assert "unrecognized_properties_count" in rendered


def test_sensitive_branches_are_not_traversed_even_when_json_encoded():
    hidden = "REGISTRO_PRIVADO_NAO_EMITIR"
    payload = {
        "exploration": {
            "sections": [{
                "visualContainers": [{
                    "content": json.dumps({"visual": {"query": {"queryState": {"Columns": []}}}}),
                    "dataTransforms": json.dumps({"Rows": [{"employee": hidden}]}),
                    "queryData": json.dumps({"records": [{"value": hidden}]}),
                    "values": [{"literal": hidden}],
                    "data": [{"record": hidden}],
                }]
            }]
        }
    }
    result = mod.summarize(payload)
    rendered = json.dumps(result, ensure_ascii=False)
    assert hidden not in rendered
    assert result["visuals"][0]["sensitive_branches_skipped"] >= 4
    assert result["visuals"][0]["opaque_string_count"] == 0


def test_page_path_with_embedded_json_is_supported():
    payload = {
        "exploration": json.dumps({
            "explorationContent": json.dumps({
                "explorationDocument": {
                    "pages": [{
                        "visualContainers": json.dumps([{"config": json.dumps({"singleVisual": {"visualType": "bar"}})}])
                    }]
                }
            })
        })
    }
    result = mod.summarize(payload)
    assert result["visual_count_inspected"] == 1
    assert result["visuals"][0]["json_strings_parsed_count"] >= 1


def test_individual_visual_container_can_itself_be_json_encoded():
    payload = {
        "exploration": {
            "sections": [{
                "visualContainers": [json.dumps({"config": json.dumps({"singleVisual": {"visualType": "column"}})})]
            }]
        }
    }
    result = mod.summarize(payload)
    assert result["visual_count_inspected"] == 1
    assert result["visuals"][0]["json_strings_parsed_count"] >= 2
    assert "column" not in json.dumps(result)


def test_unknown_keys_and_all_scalar_values_are_never_emitted():
    payload = {
        "exploration": {
            "sections": [{
                "visualContainers": [{
                    "unknownTopSecretKey": "DO_NOT_ECHO",
                    "name": "PRIVATE_VISUAL_NAME",
                    "id": "PRIVATE_ID",
                    "config": json.dumps({"singleVisual": {"name": "ANOTHER_PRIVATE_NAME"}}),
                }]
            }]
        }
    }
    result = mod.summarize(payload)
    rendered = json.dumps(result, ensure_ascii=False)
    for hidden in ("unknownTopSecretKey", "DO_NOT_ECHO", "PRIVATE_VISUAL_NAME", "PRIVATE_ID", "ANOTHER_PRIVATE_NAME"):
        assert hidden not in rendered
    assert result["raw_property_names_emitted"] is False
    assert result["unknown_identifiers_emitted"] is False
    assert result["scalar_values_emitted"] is False


def test_limits_are_enforced_and_output_is_metadata_only():
    huge = [{"content": {"visual": {"visualType": "x", "nested": [{"a": i} for i in range(250)]}}} for _ in range(35)]
    payload = {"exploration": {"sections": [{"visualContainers": huge}]}}
    result = mod.summarize(payload)
    assert result["visual_count_inspected"] == mod.MAX_VISUALS
    assert all(item["nodes_inspected"] <= mod.MAX_NODES_PER_VISUAL for item in result["visuals"])
    assert result["inspection_limits"]["max_response_bytes"] == 1_048_576
    assert result["querydata_called"] is False
    assert result["records_read"] == 0
    assert result["row_data_read"] is False
    assert result["database_access"] is False
    assert result["neon_access"] is False
    assert result["writes_performed"] is False
    assert result["candidates_created"] is False
    assert result["publishing_enabled"] is False


def test_depth_limit_is_enforced():
    nested = {"end": "OPAQUE"}
    for index in range(mod.MAX_DEPTH + 12):
        nested = {f"level{index}": nested}
    result = mod.inspect_container(nested, 0)
    assert result["maximum_depth_reached"] <= mod.MAX_DEPTH
    assert result["nodes_inspected"] <= mod.MAX_DEPTH + 1


def test_summarize_empty_payload_has_consistent_safety_flags():
    result = mod.summarize({"exploration": {"sections": []}})
    assert result["visual_count_inspected"] == 0
    assert result["filter_or_literal_values_emitted"] is False
    assert result["querydata_called"] is False
    assert result["records_read"] == 0
    assert result["publishing_enabled"] is False
