import importlib.util
import json
from pathlib import Path

SCRIPT = Path(__file__).parents[1] / "scripts" / "inspecionar_estrutura_detalhada_sine_mg.py"
spec = importlib.util.spec_from_file_location("sine_mg_detailed_structure", SCRIPT)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

TARGET = {
    "allowed_host": "wabi-brazil-south-b-primary-api.analysis.windows.net",
    "models_path": "/public/reports/87c59407-9ce3-46a1-b354-11284dbb3dab/modelsAndExploration",
}


def sample():
    return {
        "models": [{
            "id": "DO_NOT_PRINT_MODEL_ID",
            "name": "DO_NOT_PRINT_MODEL_NAME",
            "secret_dynamic_property": {
                "private_child": "DO_NOT_PRINT_CHILD_VALUE",
                "child_array": [1, {"row": "DO_NOT_PRINT_ROW"}],
            },
            "rows": [{"job": "DO_NOT_READ_JOB"}],
            "unknown_number": 12345,
            "unknown_date": "2026-12-30T12:34:56Z",
            "unknown_json_text": "{\"private\":\"DO_NOT_PRINT_JSON\"}",
        }],
        "exploration": {
            "report": {
                "name": "DO_NOT_PRINT_REPORT_NAME",
                "model": {
                    "modelId": "DO_NOT_PRINT_MODEL_REF",
                    "secret_dictionary_key": "DO_NOT_PRINT_SECRET_VALUE",
                    "secret_nested_object": {"arbitrary_child_name": "DO_NOT_PRINT_NESTED"},
                    "values": ["DO_NOT_READ_VALUES"],
                    "field_2": False,
                },
            },
            "sections": [{"id": "DO_NOT_PRINT_SECTION_ID"}],
        },
    }


def test_exact_readonly_metadata_endpoint_only():
    good = (
        "https://wabi-brazil-south-b-primary-api.analysis.windows.net"
        "/public/reports/87c59407-9ce3-46a1-b354-11284dbb3dab/modelsAndExploration"
        "?preferReadOnlySession=true"
    )
    assert mod.allowed_url(good, TARGET)
    assert not mod.allowed_url(good.replace("modelsAndExploration", "querydata"), TARGET)
    assert not mod.allowed_url(good.replace("preferReadOnlySession=true", "preferReadOnlySession=false"), TARGET)
    assert not mod.allowed_url(good.replace("https://", "http://"), TARGET)


def test_no_arbitrary_keys_or_values_are_emitted():
    output = mod.summarize(sample())
    rendered = json.dumps(output, ensure_ascii=False)
    forbidden = [
        "DO_NOT_PRINT_MODEL_ID", "DO_NOT_PRINT_MODEL_NAME", "secret_dynamic_property",
        "private_child", "DO_NOT_PRINT_CHILD_VALUE", "DO_NOT_PRINT_ROW",
        "DO_NOT_READ_JOB", "unknown_number", "12345", "DO_NOT_PRINT_JSON",
        "DO_NOT_PRINT_REPORT_NAME", "DO_NOT_PRINT_MODEL_REF", "secret_dictionary_key",
        "DO_NOT_PRINT_SECRET_VALUE", "arbitrary_child_name", "DO_NOT_PRINT_NESTED",
        "DO_NOT_READ_VALUES", "field_2", "DO_NOT_PRINT_SECTION_ID",
    ]
    assert all(token not in rendered for token in forbidden)
    assert output["arbitrary_dictionary_keys_emitted"] is False
    assert output["scalar_values_emitted"] is False
    assert output["string_contents_emitted"] is False
    assert output["querydata_called"] is False
    assert output["records_read"] == 0
    assert output["publishing_enabled"] is False


def test_unknown_properties_only_emit_type_and_shape_profiles():
    output = mod.summarize(sample())
    models = output["branches"]["models"]["model_profiles"][0]
    assert models["unknown_property_count"] == 4
    profiles = models["unknown_property_profiles"]
    assert profiles[0]["value_type"] == "object"
    assert profiles[1]["value_type"] == "number"
    assert profiles[2]["string_shape"] == "date_or_datetime_text"
    assert profiles[3]["string_shape"] == "json_object_text"
    assert models["suppressed_sensitive_branch_count"] == 1
    report_model = output["branches"]["exploration.report.model"]
    assert report_model["unknown_property_count"] == 3
    assert report_model["suppressed_sensitive_branch_count"] == 1


def test_shallow_nested_profile_hides_child_names_and_values():
    profile = mod.shallow_shape({"known": 1, "hidden_child": "secret", "records": [{"x": 2}]})
    rendered = json.dumps(profile)
    assert "hidden_child" not in rendered
    assert "secret" not in rendered
    assert '"records"' not in rendered
    assert profile["child_property_count"] == 2
    assert profile["suppressed_sensitive_child_count"] == 1


def test_no_post_database_or_unbounded_response_capability():
    source = SCRIPT.read_text(encoding="utf-8").lower()
    assert 'client.stream("get"' in source
    assert "client.post(" not in source
    assert "querydata_called" in source
    assert "database_url" in source and "neon_database_url" in source
    assert "publishing_enabled" in source
    assert "max_response_bytes" in source


def test_string_shapes_do_not_return_original_text():
    assert mod.string_shape("2026-12-30T12:34:56Z") == "date_or_datetime_text"
    assert mod.string_shape("a0b1c2d3-e4f5-4678-9234-123456789abc") == "guid_text"
    assert mod.string_shape("not a date") == "plain_text"


def test_limits_are_bounded():
    assert mod.MAX_RESPONSE_BYTES == 1_048_576
    assert mod.MAX_UNKNOWN_PROPERTIES == 30
    assert mod.MAX_MODEL_ITEMS == 3
