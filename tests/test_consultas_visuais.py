import importlib.util
import json
from pathlib import Path

SCRIPT = Path(__file__).parents[1] / "scripts" / "inspecionar_consultas_visuais_sine_mg.py"
spec = importlib.util.spec_from_file_location("sine_query_audit", SCRIPT)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def _column(field: str) -> dict:
    return {
        "Column": {
            "Expression": {"SourceRef": {"Source": "v"}},
            "Property": field,
        }
    }


def test_exact_endpoint_allowlist():
    target = {"allowed_host": "example.com", "models_path": "/public/models"}
    assert mod.allowed_url("https://example.com/public/models?preferReadOnlySession=true", target)
    assert not mod.allowed_url("https://example.com.evil/public/models?preferReadOnlySession=true", target)
    assert not mod.allowed_url("https://example.com/public/models?x=1", target)
    assert not mod.allowed_url("http://example.com/public/models?preferReadOnlySession=true", target)
    assert not mod.allowed_url("https://example.com:444/public/models?preferReadOnlySession=true", target)


def test_finds_visuals_inside_json_encoded_exploration_document():
    query = {
        "queryState": {
            "Values": {
                "projections": [
                    {"queryRef": "v.Município", "field": _column("Município")},
                    {"queryRef": "v.Total de Vagas", "field": _column("Total de Vagas")},
                ]
            }
        },
        "From": [{"Name": "v", "Entity": "vagas drive", "Type": 0}],
    }
    visual = {
        "content": json.dumps({
            "visual": {
                "visualType": "tableEx",
                "query": json.dumps(query),
            }
        })
    }
    payload = {
        "exploration": {
            "explorationContent": json.dumps({
                "explorationDocument": json.dumps({
                    "pages": [{"visualContainers": [visual] }]
                })
            })
        }
    }

    result = mod.summarize(payload)
    assert result["visual_count_inspected"] == 1
    assert result["visuals_with_query_definitions"] == 1
    item = result["visuals"][0]
    assert item["visual_type"] == ["tableEx"]
    definition = item["query_definitions"][0]
    assert definition["source_entities"] == ["vagas drive"]
    assert {field["field"] for field in definition["selected_fields"]} == {
        "Município", "Total de Vagas"
    }


def test_legacy_prototype_query_is_detected_without_filter_values():
    prototype = {
        "Version": 2,
        "From": [{"Name": "v", "Entity": "vagas drive", "Type": 0}],
        "Select": [{**_column("Ocupação"), "Name": "v.Ocupação"}],
        "Where": [{"Condition": {"Comparison": {
            "Left": _column("Município"),
            "Right": {"Literal": {"Value": "MUNICIPIO-PRIVADO-XYZ"}},
        }} }],
    }
    visual = {"config": json.dumps({"singleVisual": {
        "visualType": "tableEx", "prototypeQuery": prototype
    }})}
    result = mod.summarize_visual(0, visual)
    rendered = json.dumps(result, ensure_ascii=False)
    assert result["query_definition_count"] == 1
    assert "vagas drive" in rendered
    assert "Ocupação" in rendered
    assert "MUNICIPIO-PRIVADO-XYZ" not in rendered


def test_compact_exploration_sections_remain_supported():
    payload = {"exploration": {"sections": [{"visualContainers": [
        {"config": json.dumps({"singleVisual": {"visualType": "card"}})},
        {"config": json.dumps({"singleVisual": {"visualType": "slicer"}})},
    ]}]}}
    result = mod.summarize(payload)
    assert result["visual_count_inspected"] == 2
    assert result["visuals_with_query_definitions"] == 0
    assert result["scalar_values_emitted"] is False
    assert result["filter_literal_values_emitted"] is False


def test_parser_does_not_emit_literals_or_scalar_values():
    query = {
        "queryState": {"Values": {"projections": [
            {"queryRef": "v.Ocupação", "field": _column("Ocupação")}
        ]}},
        "Where": [{"Literal": {"Value": "NAO-EMITIR-ESTE-VALOR"}}],
    }
    result = mod.summarize_visual(0, {"query": query})
    rendered = json.dumps(result, ensure_ascii=False)
    assert "Ocupação" in rendered
    assert "NAO-EMITIR-ESTE-VALOR" not in rendered


def test_script_is_metadata_only_and_never_calls_querydata_or_post():
    source = SCRIPT.read_text(encoding="utf-8").lower()
    assert "/querydata" not in source
    assert "client.post(" not in source
    assert '"database_access": false' in source
    assert '"neon_access": false' in source
    assert '"records_read": 0' in source
    assert '"querydata_called": false' in source
