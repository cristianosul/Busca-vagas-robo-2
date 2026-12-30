import importlib.util
import json
from pathlib import Path

SCRIPT = Path(__file__).parents[1] / "scripts" / "inspecionar_filtros_sine_mg.py"
spec = importlib.util.spec_from_file_location("sine_mg_filter_metadata", SCRIPT)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def test_exact_endpoint_allowlist():
    target = {"allowed_host": "example.com", "models_path": "/public/models"}
    allowed = "https://example.com/public/models?preferReadOnlySession=true"
    assert mod.allowed_url(allowed, target)
    assert not mod.allowed_url("https://example.com.evil/public/models?preferReadOnlySession=true", target)
    assert not mod.allowed_url("https://example.com/public/other?preferReadOnlySession=true", target)
    assert not mod.allowed_url("https://example.com/public/models?x=1", target)
    assert not mod.allowed_url("http://example.com/public/models?preferReadOnlySession=true", target)
    assert not mod.allowed_url("https://user@example.com/public/models?preferReadOnlySession=true", target)


def test_detects_filter_scope_fields_and_operator_markers():
    payload = {
        "exploration": {
            "sections": [{
                "filters": [{
                    "Condition": {
                        "In": {
                            "Expressions": [{
                                "Column": {
                                    "Expression": {"SourceRef": {"Entity": "FatoVagas", "Source": "v"}},
                                    "Property": "Município",
                                }
                            }],
                            "Values": [{"Literal": {"Value": "VALOR-PRIVADO"}}],
                        }
                    }
                }],
                "visualContainers": [{
                    "content": {"visual": {"query": {
                        "Where": [{"Condition": {"Comparison": {
                            "ComparisonKind": 0,
                            "Left": {"Column": {
                                "Expression": {"SourceRef": {"Entity": "FatoVagas", "Source": "v"}},
                                "Property": "Ocupação",
                            }},
                            "Right": {"Literal": {"Value": "OUTRO-VALOR-PRIVADO"}},
                        }}}]
                    }}}
                }],
            }]
        },
        "reportFilters": [{"filter": {"Condition": {"Not": {"Literal": {"Value": True}}}}}],
    }
    result = mod.summarize(payload)
    assert result["filter_container_count"] >= 3
    assert "Município" in result["distinct_field_identifiers"]
    assert "Ocupação" in result["distinct_field_identifiers"]
    assert "FatoVagas" in json.dumps(result, ensure_ascii=False) or any(
        "FatoVagas" in item["source_entities"] for item in result["filters"]
    )
    assert "In" in result["operator_markers_found"]
    assert "Comparison" in result["operator_markers_found"]
    assert "ComparisonKind" in result["operator_markers_found"]
    assert {"page", "visual", "report"}.issubset(set(result["filter_scopes_found"]))


def test_decodes_embedded_json_but_never_emits_literal_values():
    embedded = json.dumps({
        "Where": [{"Condition": {"Comparison": {
            "Left": {"Column": {"Property": "Unidade SINE"}},
            "Right": {"Literal": {"Value": "SEGREDO-NAO-EMITIR"}},
        }}}],
        "sampleRows": ["LINHA-NAO-EMITIR"],
    }, ensure_ascii=False)
    result = mod.summarize({
        "exploration": {
            "sections": [{
                "visualContainers": [{"query": embedded}]
            }]
        }
    })
    rendered = json.dumps(result, ensure_ascii=False)
    assert "Unidade SINE" in rendered
    assert "SEGREDO-NAO-EMITIR" not in rendered
    assert "LINHA-NAO-EMITIR" not in rendered
    assert '"literal_values_emitted": false' in rendered
    assert '"arbitrary_scalar_values_emitted": false' in rendered


def test_only_literal_value_types_are_reported():
    result = mod.summarize({"filters": [
        {"Literal": {"Value": "NAO-EMITIR-STRING"}},
        {"Literal": {"Value": 123456}},
        {"Literal": {"Value": True}},
    ]})
    rendered = json.dumps(result, ensure_ascii=False)
    assert "NAO-EMITIR-STRING" not in rendered
    assert "123456" not in rendered
    assert '"string": 1' in rendered
    assert '"number": 1' in rendered
    assert '"boolean": 1' in rendered


def test_no_querydata_post_database_or_write_capabilities():
    source = SCRIPT.read_text(encoding="utf-8").lower()
    assert "/querydata" not in source
    assert "client.post(" not in source
    assert 'client.stream("get"' in source
    assert '"records_read": 0' in source
    assert '"database_access": false' in source
    assert '"neon_access": false' in source
    assert '"writes_performed": false' in source
    assert '"publishing_enabled": false' in source


def test_limits_are_bounded():
    assert mod.MAX_RESPONSE_BYTES == 1_048_576
    assert mod.MAX_NODES > 0
    assert mod.MAX_FILTERS <= 100
    assert mod.MAX_NODES_PER_FILTER > 0
