import importlib.util
import json
from pathlib import Path

SCRIPT = Path(__file__).parents[1] / "scripts" / "inspecionar_query_state_sine_mg.py"
spec = importlib.util.spec_from_file_location("sine_query_state_shape", SCRIPT)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def test_exact_endpoint_allowlist():
    target = {"allowed_host": "example.com", "models_path": "/public/models"}
    assert mod.allowed_url("https://example.com/public/models?preferReadOnlySession=true", target)
    assert not mod.allowed_url("https://example.com.evil/public/models?preferReadOnlySession=true", target)
    assert not mod.allowed_url("https://example.com/public/models?x=1", target)
    assert not mod.allowed_url("http://example.com/public/models?preferReadOnlySession=true", target)


def test_query_state_projection_reports_field_identifiers_and_shape_only():
    visual = {
        "content": {
            "visual": {
                "visualType": "tableEx",
                "query": {
                    "queryState": {
                        "Values": {
                            "projections": [{
                                "field": {
                                    "Column": {
                                        "Expression": {"SourceRef": {"Entity": "vagas drive", "Source": "v"}},
                                        "Property": "Município",
                                    }
                                },
                                "queryRef": "vagas drive.Município",
                            }]
                        }
                    }
                },
            }
        }
    }
    result = mod.summarize({"exploration": {"sections": [{"visualContainers": [visual]}]}})
    assert result["visual_count_inspected"] == 1
    assert result["visuals_with_query_state"] == 1
    item = result["visuals"][0]
    assert item["visual_type"] == "tableEx"
    assert item["roles"][0]["projections"][0]["field"]["field"] == "Município"
    assert item["source_entities"] == ["vagas drive"]
    assert result["records_read"] == 0
    assert result["querydata_called"] is False


def test_filter_and_row_literals_never_appear_in_summary():
    visual = {
        "content": {
            "visual": {
                "visualType": "tableEx",
                "query": {
                    "queryState": {"Values": {"projections": []}},
                    "filters": [{"Condition": {"Literal": {"Value": "VALOR-PRIVADO-NAO-EMITIR"}}}],
                    "sampleRows": ["LINHA-NAO-EMITIR"],
                },
            }
        }
    }
    rendered = json.dumps(mod.summarize({"exploration": {"sections": [{"visualContainers": [visual]}]}}), ensure_ascii=False)
    assert "VALOR-PRIVADO-NAO-EMITIR" not in rendered
    assert "LINHA-NAO-EMITIR" not in rendered
    assert '"scalar_values_emitted": false' in rendered
    assert '"filter_literal_values_emitted": false' in rendered


def test_shape_only_never_returns_scalar_values():
    data = {"filter": {"value": "NAO-EMITIR"}, "rows": ["NAO-EMITIR-ROW"]}
    rendered = json.dumps(mod.shape_only(data), ensure_ascii=False)
    assert "NAO-EMITIR" not in rendered
    assert "NAO-EMITIR-ROW" not in rendered


def test_no_querydata_post_or_database_access():
    source = SCRIPT.read_text(encoding="utf-8").lower()
    assert "/querydata" not in source
    assert "client.post(" not in source
    assert '"records_read": 0' in source
    assert '"neon_access": false' in source
