import importlib.util
import json
from pathlib import Path

SCRIPT = Path(__file__).parents[1] / "scripts" / "inspecionar_tipo_externo_visuais_sine_mg.py"
spec = importlib.util.spec_from_file_location("sine_mg_outer_type_audit", SCRIPT)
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
    assert not mod.allowed_url(url + "&extra=1", TARGET)
    assert not mod.allowed_url(url.replace("https://", "http://"), TARGET)
    assert not mod.allowed_url(url.replace("analysis.windows.net", "untrusted.example"), TARGET)


def test_root_string_reports_only_bucket_and_superficial_signature():
    secret = "SEGREDO_NAO_PODE_APARECER" + ("A" * 70)
    result = mod.inspect_root(secret, 0)
    rendered = json.dumps(result)
    assert result["root_type"] == "string"
    assert result["string_length_bucket"] == "33-256"
    assert "mostly_printable_text" in result["superficial_signatures"]
    assert secret not in rendered
    assert "SEGREDO" not in rendered


def test_base64_candidate_is_classified_without_decoding():
    candidate = "QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVo="
    result = mod.inspect_root(candidate, 0)
    assert "base64_standard_candidate" in result["superficial_signatures"]
    assert candidate not in json.dumps(result)


def test_object_and_array_report_only_shallow_child_types():
    hidden_key = "NOME_DE_CAMPO_PRIVADO"
    hidden_value = "VALOR_PRIVADO"
    payload = {
        "exploration": {
            "sections": [{
                "visualContainers": [
                    {hidden_key: hidden_value, "nested": {"secret": "DO_NOT_DESCEND"}, "flag": True},
                    ["OPAQUE_STRING", 7, None, {"x": 1}],
                ]
            }]
        }
    }
    result = mod.summarize(payload)
    rendered = json.dumps(result, ensure_ascii=False)
    for hidden in (hidden_key, hidden_value, "DO_NOT_DESCEND", "OPAQUE_STRING", '"secret"'):
        assert hidden not in rendered
    assert result["visual_count_inspected"] == 2
    assert result["visuals"][0]["root_type"] == "object"
    assert result["visuals"][0]["child_type_counts_capped"] == {"boolean": 1, "object": 1, "string": 1}
    assert result["visuals"][1]["root_type"] == "array"
    assert result["visuals"][1]["child_type_counts_capped"] == {"null": 1, "number": 1, "object": 1, "string": 1}


def test_structural_envelope_json_is_supported_but_visual_container_is_opaque():
    hidden = "CONTEUDO_INTERNO_NAO_EMITIR"
    payload = {
        "exploration": json.dumps({
            "sections": [{
                "visualContainers": [json.dumps({"unknown": hidden})]
            }]
        })
    }
    result = mod.summarize(payload)
    assert result["visual_count_inspected"] == 1
    assert result["visuals"][0]["root_type"] == "string"
    assert hidden not in json.dumps(result)


def test_visual_limit_and_safety_flags():
    payload = {"exploration": {"sections": [{"visualContainers": ["x"] * 45}]}}
    result = mod.summarize(payload)
    assert result["visual_count_inspected"] == mod.MAX_VISUALS
    assert result["inspection_limits"]["max_response_bytes"] == 1_048_576
    assert result["raw_strings_emitted"] is False
    assert result["raw_property_names_emitted"] is False
    assert result["scalar_values_emitted"] is False
    assert result["container_contents_decoded"] is False
    assert result["recursive_container_traversal"] is False
    assert result["querydata_called"] is False
    assert result["records_read"] == 0
    assert result["database_access"] is False
    assert result["neon_access"] is False
    assert result["writes_performed"] is False
    assert result["candidates_created"] is False
    assert result["publishing_enabled"] is False


def test_string_sampling_is_bounded():
    result = mod.inspect_root("A" * (mod.MAX_STRING_SAMPLE_CHARS + 100), 0)
    assert result["string_length_bucket"] == "4097-65536"
    assert result["string_sample_truncated"] is True


def test_empty_payload_has_safe_consistent_summary():
    result = mod.summarize({"exploration": {"sections": []}})
    assert result["visual_count_inspected"] == 0
    assert result["querydata_called"] is False
    assert result["records_read"] == 0
    assert result["publishing_enabled"] is False
