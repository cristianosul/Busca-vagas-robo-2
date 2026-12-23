import importlib.util
import json
from pathlib import Path

SCRIPT = Path(__file__).parents[1] / "scripts" / "inspecionar_consultas_visuais_sine_mg.py"
spec = importlib.util.spec_from_file_location("sine_query_audit", SCRIPT)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def test_exact_endpoint_allowlist():
    target = {"allowed_host": "example.com", "models_path": "/public/models"}
    assert mod.allowed_url("https://example.com/public/models?preferReadOnlySession=true", target)
    assert not mod.allowed_url("https://example.com.evil/public/models?preferReadOnlySession=true", target)
    assert not mod.allowed_url("https://example.com/public/models?x=1", target)
    assert not mod.allowed_url("http://example.com/public/models?preferReadOnlySession=true", target)


def test_query_extraction_from_json_encoded_config():
    config = {
        "singleVisual": {
            "visualType": "tableEx",
            "projections": {"Values": [{"queryRef": "vagas_drive.municipio"}]},
            "prototypeQuery": {
                "Version": 2,
                "From": [{"Name": "v", "Entity": "vagas_drive", "Type": 0}],
                "Select": [{
                    "Column": {
                        "Expression": {"SourceRef": {"Source": "v"}},
                        "Property": "município",
                    },
                    "Name": "v.município",
                }],
            },
        }
    }
    visual = {"config": json.dumps(config)}
    result = mod.summarize_visual(0, visual)
    assert result["visual_type"] == ["tableEx"]
    assert result["query_definition_count"] == 1
    query = result["query_definitions"][0]
    assert query["sources"] == [{"alias": "v", "entity": "vagas_drive"}]
    assert query["selected_fields"] == [{"field": "município", "kind": "column", "alias": "v.município"}]


def test_filter_literals_are_never_emitted():
    query = {
        "From": [{"Name": "v", "Entity": "vagas_drive"}],
        "Select": [{"Column": {"Expression": {"SourceRef": {"Source": "v"}}, "Property": "ocupação"}, "Name": "v.ocupação"}],
        "Where": [{"Condition": {"Comparison": {"Left": {"Column": {"Expression": {"SourceRef": {"Source": "v"}}, "Property": "município"}}, "Right": {"Literal": {"Value": "MUNICIPIO-SEGREDO-123"}}}}}],
    }
    result = mod.summarize_visual(0, {"query": query})
    rendered = json.dumps(result, ensure_ascii=False)
    assert "município" in rendered
    assert "MUNICIPIO-SEGREDO-123" not in rendered
    assert result["query_definitions"][0]["filters"]["fields"] == ["município"]


def test_summarize_page_visuals_and_never_emit_scalars():
    payload = {"exploration": {"sections": [{"visualContainers": [
        {"config": json.dumps({"singleVisual": {"visualType": "card"}})},
        {"config": json.dumps({"singleVisual": {"visualType": "tableEx"}})},
    ]}]}}
    result = mod.summarize(payload)
    assert result["visual_count_inspected"] == 2
    assert result["scalar_values_emitted"] is False
    assert result["filter_literal_values_emitted"] is False


def test_no_querydata_post_or_database_access():
    source = SCRIPT.read_text(encoding="utf-8").lower()
    assert "/querydata" not in source
    assert "client.post(" not in source
    assert "DATABASE_URL" in SCRIPT.read_text(encoding="utf-8")
    assert "records_read\": 0" in SCRIPT.read_text(encoding="utf-8")
