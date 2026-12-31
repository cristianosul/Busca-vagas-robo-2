import importlib.util
import json
from pathlib import Path

SCRIPT = Path(__file__).parents[1] / "scripts" / "ligar_filtros_modelo_sine_mg.py"
spec = importlib.util.spec_from_file_location("sine_mg_filter_model_link", SCRIPT)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

TARGET = {
    "allowed_host": "wabi-brazil-south-b-primary-api.analysis.windows.net",
    "models_path": "/public/reports/87c59407-9ce3-46a1-b354-11284dbb3dab/modelsAndExploration",
}


def sample():
    return {
        "models": [{
            "tables": [{
                "columns": [
                    {"Expression": {"SourceRef": {"Entity": "vagas_posto", "Source": "v"}}, "Property": "Município"},
                    {"Expression": {"SourceRef": {"Entity": "CBO", "Source": "c"}}, "Property": "Ocupação"},
                ]
            }]
        }],
        "exploration": {
            "report": {
                "model": {
                    "columns": [
                        {"Expression": {"SourceRef": {"Entity": "vagas_posto", "Source": "v"}}, "Property": "Município"},
                        {"Expression": {"SourceRef": {"Entity": "CBO", "Source": "c"}}, "Property": "Ocupação"},
                    ]
                },
                "filters": [{"Condition": {"In": {
                    "Expressions": [{"Column": {
                        "Expression": {"SourceRef": {"Entity": "vagas_posto", "Source": "v"}},
                        "Property": "Município",
                    }}],
                    "Values": [{"Literal": {"Value": "MUNICIPIO-PRIVADO"}}],
                }}}],
            },
            "sections": [{
                "filters": [{"Condition": {"Not": {"Column": {
                    "Expression": {"SourceRef": {"Entity": "CBO", "Source": "c"}},
                    "Property": "Ocupação",
                }}}}],
                "visualContainers": [{"query": json.dumps({"Where": [{"Condition": {"Comparison": {
                    "Left": {"Column": {
                        "Expression": {"SourceRef": {"Entity": "vagas_posto", "Source": "v"}},
                        "Property": "PCD",
                    }},
                    "Right": {"Literal": {"Value": "PCD-PRIVADO"}},
                }}}]})}],
            }],
        },
        "secret_dynamic_key": "NAO-EMITIR-VALOR",
    }


def test_exact_metadata_endpoint_only():
    good = (
        "https://wabi-brazil-south-b-primary-api.analysis.windows.net"
        "/public/reports/87c59407-9ce3-46a1-b354-11284dbb3dab/modelsAndExploration"
        "?preferReadOnlySession=true"
    )
    assert mod.allowed_url(good, TARGET)
    assert not mod.allowed_url(good.replace("modelsAndExploration", "querydata"), TARGET)
    assert not mod.allowed_url(good.replace("preferReadOnlySession=true", "preferReadOnlySession=false"), TARGET)
    assert not mod.allowed_url(good.replace("https://", "http://"), TARGET)
    assert not mod.allowed_url(good.replace("?preferReadOnlySession=true", "?x=1"), TARGET)


def test_crosswalk_matches_only_allowlisted_field_and_entity_names():
    output = mod.summarize(sample())
    rows = output["filter_to_model_crosswalk"]
    assert any(row["field"] == "Município" and row["match_status"] == "exact_entity_and_field_match" for row in rows)
    assert any(row["field"] == "Ocupação" and row["match_status"] == "exact_entity_and_field_match" for row in rows)
    assert "PCD" in {row["field"] for row in rows}
    assert output["model_reference_count"] >= 2
    assert "vagas_posto" in output["model_reference_entities"]
    assert output["known_operators_found"]


def test_unknown_keys_and_all_literal_values_are_suppressed():
    output = mod.summarize(sample())
    rendered = json.dumps(output, ensure_ascii=False)
    for hidden in ["MUNICIPIO-PRIVADO", "PCD-PRIVADO", "secret_dynamic_key", "NAO-EMITIR-VALOR", "vagas_posto"]:
        if hidden == "vagas_posto":
            continue
        assert hidden not in rendered
    assert "arbitrary_dictionary_keys_emitted" in rendered
    assert output["unknown_identifiers_emitted"] is False
    assert output["literal_or_filter_values_emitted"] is False
    assert output["arbitrary_scalar_values_emitted"] is False


def test_unapproved_field_and_entity_names_are_not_emitted():
    payload = {
        "models": [{"Property": "Campo Secreto", "Expression": {"SourceRef": {"Entity": "Tabela Secreta", "Source": "zz"}}}],
        "filters": [{"Column": {"Property": "Campo Secreto", "Expression": {"SourceRef": {"Entity": "Tabela Secreta", "Source": "zz"}}}}],
    }
    rendered = json.dumps(mod.summarize(payload), ensure_ascii=False)
    for hidden in ["Campo Secreto", "Tabela Secreta", "zz"]:
        assert hidden not in rendered


def test_sensitive_branches_are_not_traversed():
    payload = {"filters": [{
        "Column": {"Property": "Município", "Expression": {"SourceRef": {"Entity": "vagas_posto"}}},
        "rows": [{"Property": "Ocupação"}],
        "data": {"Property": "PCD"},
        "Literal": {"Value": "NUNCA-EMITIR"},
    }]}
    output = mod.summarize(payload)
    rendered = json.dumps(output, ensure_ascii=False)
    assert "NUNCA-EMITIR" not in rendered
    assert output["filter_reference_count"] == 1
    assert "Ocupação" not in rendered
    assert "PCD" not in rendered


def test_safety_flags_and_bounded_traversal():
    output = mod.summarize(sample())
    assert output["querydata_called"] is False
    assert output["records_read"] == 0
    assert output["row_data_read"] is False
    assert output["database_access"] is False
    assert output["neon_access"] is False
    assert output["writes_performed"] is False
    assert output["candidates_created"] is False
    assert output["publishing_enabled"] is False
    assert mod.MAX_RESPONSE_BYTES == 1_048_576
    assert mod.MAX_NODES == 20_000
    assert mod.MAX_DEPTH == 24
