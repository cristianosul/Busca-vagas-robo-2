import importlib.util
import json
from pathlib import Path

SCRIPT = Path(__file__).parents[1] / "scripts" / "inspecionar_configuracao_visual_sine_mg.py"
spec = importlib.util.spec_from_file_location("sine_visual_config_audit", SCRIPT)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def test_exact_endpoint_allowlist():
    target = {"allowed_host": "example.com", "models_path": "/public/models"}
    assert mod.allowed_url("https://example.com/public/models?preferReadOnlySession=true", target)
    assert not mod.allowed_url("https://example.com.evil/public/models?preferReadOnlySession=true", target)
    assert not mod.allowed_url("https://example.com/public/models?x=1", target)
    assert not mod.allowed_url("http://example.com/public/models?preferReadOnlySession=true", target)


def test_reads_full_pbir_page_visuals_nested_in_json_string():
    visual = {
        "content": {
            "visual": {
                "visualType": "tableEx",
                "query": {
                    "queryState": {
                        "Values": {
                            "projections": [{
                                "field": {"Column": {"Expression": {"SourceRef": {"Entity": "vagas drive"}}, "Property": "ocupação"}},
                                "queryRef": "vagas drive.ocupação",
                                "nativeQueryRef": "ocupação",
                            }]
                        }
                    }
                },
            }
        },
        "filePath": "visuals/one.json",
    }
    document = {"pages": [{"visualContainers": [visual]}]}
    payload = {"exploration": {"sections": [], "explorationContent": {"explorationDocument": json.dumps(document)}}}
    result = mod.summarize(payload)
    assert result["visual_count_inspected"] == 1
    assert result["visuals_with_query_definitions"] == 1
    item = result["visuals"][0]
    assert item["visual_type"] == ["tableEx"]
    assert item["query_structure"]["source_entities"] == ["vagas drive"]
    assert item["query_structure"]["selected_fields"][0]["field"] == "ocupação"


def test_nested_visuals_are_prioritized_over_summary_section():
    full = {"content": {"visual": {"visualType": "matrix", "query": {"queryState": {"Rows": {"projections": []}}}}}}
    compact = {"id": "summary-only"}
    payload = {
        "exploration": {
            "sections": [{"visualContainers": [compact]}],
            "explorationContent": {"explorationDocument": json.dumps({"pages": [{"visualContainers": [full]}]})},
        }
    }
    result = mod.summarize(payload)
    assert result["visual_count_inspected"] == 2
    assert result["visuals"][0]["visual_type"] == ["matrix"]


def test_filter_literals_and_row_values_are_never_emitted():
    visual = {"content": {"visual": {"visualType": "tableEx", "query": {
        "queryState": {"Rows": {"projections": [{"field": {"Column": {"Property": "município"}}, "queryRef": "vagas_drive.município"}]}}
    }}}}
    visual["content"]["visual"]["query"]["filter"] = {"literal": "MUNICIPIO-SEGREDO-123"}
    rendered = json.dumps(mod.summarize({"exploration": {"explorationContent": {"explorationDocument": json.dumps({"pages": [{"visualContainers": [visual]}]})}}}), ensure_ascii=False)
    assert "município" in rendered
    assert "MUNICIPIO-SEGREDO-123" not in rendered
    assert "filter_literal_values_emitted" in rendered


def test_no_querydata_post_or_database_access():
    source = SCRIPT.read_text(encoding="utf-8").lower()
    assert "/querydata" not in source
    assert "client.post(" not in source
    assert "database_url" in source
    assert '"records_read": 0' in source
