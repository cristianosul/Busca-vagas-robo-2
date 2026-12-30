import importlib.util
import json
from pathlib import Path

SCRIPT = Path(__file__).parents[1] / "scripts" / "inspecionar_modelo_semantico_sine_mg.py"
spec = importlib.util.spec_from_file_location("sine_mg_semantic_model_metadata", SCRIPT)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

TARGET = {
    "allowed_host": "wabi-brazil-south-b-primary-api.analysis.windows.net",
    "models_path": "/public/reports/87c59407-9ce3-46a1-b354-11284dbb3dab/modelsAndExploration",
}


def sample_payload():
    return {
        "model": {
            "tables": [
                {
                    "name": "vagas_posto",
                    "columns": [
                        {"name": "Municipio", "dataType": "string", "isHidden": False},
                        {"name": "PCD", "dataType": "boolean"},
                    ],
                    "measures": [
                        {"name": "Total de Vagas", "expression": "SECRET_FORMULA_DO_NOT_EMIT"}
                    ],
                },
                {
                    "name": "municipios_mg",
                    "columns": [{"name": "Municipio", "dataType": "string"}],
                },
            ],
            "relationships": [
                {
                    "fromTable": "vagas_posto",
                    "fromColumn": "Municipio",
                    "toTable": "municipios_mg",
                    "toColumn": "Municipio",
                    "cardinality": "ManyToOne",
                    "isActive": True,
                }
            ],
        },
        "exploration": {
            "sections": [{
                "visualContainers": [{
                    "content": {
                        "visual": {
                            "query": {
                                "From": [
                                    {"Name": "v", "Entity": "vagas_posto"},
                                    {"Name": "m", "Entity": "municipios_mg"},
                                ],
                                "Select": [
                                    {"Column": {
                                        "Expression": {"SourceRef": {"Source": "v"}},
                                        "Property": "Municipio",
                                    }},
                                    {"Column": {
                                        "Expression": {"SourceRef": {"Source": "v"}},
                                        "Property": "PCD",
                                    }},
                                ],
                                "Where": [{"Literal": {"Value": "PRIVATE_FILTER_VALUE"}}],
                            }
                        },
                        "filterConfig": {
                            "filters": [{
                                "filter": {
                                    "Condition": {
                                        "In": {
                                            "Expressions": [{"Column": {
                                                "Expression": {"SourceRef": {"Entity": "vagas_posto", "Source": "v"}},
                                                "Property": "Municipio",
                                            }}],
                                            "Values": [{"Literal": {"Value": "PRIVATE_FILTER_VALUE"}}],
                                        }
                                    }
                                }
                            }]
                        },
                        "dataTransforms": {"Rows": [{"private_row": "PRIVATE_RECORD_DATA"}]},
                    }
                }]
            }]
        },
    }


def test_exact_readonly_endpoint_only():
    good = (
        "https://wabi-brazil-south-b-primary-api.analysis.windows.net"
        "/public/reports/87c59407-9ce3-46a1-b354-11284dbb3dab"
        "/modelsAndExploration?preferReadOnlySession=true"
    )
    assert mod.allowed_url(good, TARGET)
    assert not mod.allowed_url(good.replace("preferReadOnlySession=true", "preferReadOnlySession=false"), TARGET)
    assert not mod.allowed_url(good.replace("/modelsAndExploration", "/querydata"), TARGET)
    assert not mod.allowed_url(good.replace("https://", "http://"), TARGET)
    assert not mod.allowed_url(good + "&extra=1", TARGET)


def test_extracts_tables_columns_measures_and_relationships_only():
    result = mod.summarize(sample_payload())
    assert result["semantic_table_count"] == 2
    by_name = {table["table_name"]: table for table in result["tables"]}
    assert "Municipio" in [c["column_name"] for c in by_name["vagas_posto"]["columns"]]
    assert by_name["vagas_posto"]["measure_names"] == ["Total de Vagas"]
    assert result["relationship_count"] == 1
    relation = result["relationships"][0]
    assert relation["from_table"] == "vagas_posto"
    assert relation["to_table"] == "municipios_mg"
    assert relation["is_active"] is True


def test_crosswalks_query_and_filter_fields_to_model_metadata():
    result = mod.summarize(sample_payload())
    assert result["query_shape_count"] >= 1
    assert {s["entity"] for s in result["query_sources"]} == {"vagas_posto", "municipios_mg"}
    assert any(x["schema_match"] == "exact_table_name_match" for x in result["query_source_table_matches"])
    assert any(x["schema_column_match"] == "exact_column_name_match" for x in result["query_field_schema_matches"])
    assert any(x["field_name"] == "Municipio" for x in result["filter_fields"])


def test_never_emits_literals_rows_or_expressions():
    result = mod.summarize(sample_payload())
    rendered = json.dumps(result, ensure_ascii=False)
    for secret in (
        "SECRET_FORMULA_DO_NOT_EMIT",
        "PRIVATE_FILTER_VALUE",
        "PRIVATE_RECORD_DATA",
    ):
        assert secret not in rendered
    assert result["literal_values_emitted"] is False
    assert result["expressions_or_formulas_emitted"] is False
    assert result["row_data_read"] is False
    assert result["records_read"] == 0


def test_decodes_embedded_model_metadata_json_without_emitting_values():
    payload = {"model": json.dumps({
        "tables": [{"name": "CBO", "columns": [{"name": "Ocupação", "dataType": "string"}]}],
        "relationships": [],
        "rows": [{"secret": "DO_NOT_EMIT_ROW"}],
    }, ensure_ascii=False)}
    result = mod.summarize(payload)
    assert result["semantic_table_count"] == 1
    assert result["tables"][0]["table_name"] == "CBO"
    assert "DO_NOT_EMIT_ROW" not in json.dumps(result, ensure_ascii=False)


def test_no_database_post_or_querydata_capabilities():
    source = SCRIPT.read_text(encoding="utf-8").lower()
    assert 'client.stream("get"' in source
    assert "client.post(" not in source
    assert '"querydata_called": false' in source
    assert '"database_access": false' in source
    assert '"neon_access": false' in source
    assert '"writes_performed": false' in source
    assert '"publishing_enabled": false' in source


def test_caps_are_bounded():
    assert mod.MAX_RESPONSE_BYTES == 1_048_576
    assert 0 < mod.MAX_TABLES <= 100
    assert 0 < mod.MAX_COLUMNS_PER_TABLE <= 300
    assert 0 < mod.MAX_RELATIONSHIPS <= 200
    assert 0 < mod.MAX_QUERY_SHAPES <= 100
