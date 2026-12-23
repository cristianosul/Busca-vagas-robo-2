import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "consultar_esquema_sine_mg.py"
spec = importlib.util.spec_from_file_location("consultar_esquema_sine_mg", SCRIPT)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

TARGET = {
    "allowed_host": "wabi-brazil-south-b-primary-api.analysis.windows.net",
    "models_path": "/public/reports/87c59407-9ce3-46a1-b354-11284dbb3dab/modelsAndExploration",
    "schema_path": "/public/reports/conceptualschema",
}

def test_get_only_exact_host_path_and_query():
    good = "https://wabi-brazil-south-b-primary-api.analysis.windows.net" + TARGET["models_path"] + "?preferReadOnlySession=true"
    assert mod.allowed_url(good, TARGET, "GET")
    assert not mod.allowed_url(good.replace("preferReadOnlySession=true", "x=1"), TARGET, "GET")
    assert not mod.allowed_url(good.replace("/public/reports/", "/wrong/"), TARGET, "GET")
    assert not mod.allowed_url(good.replace("wabi-brazil-south-b-primary-api", "other"), TARGET, "GET")

def test_post_only_exact_schema_path_and_no_query():
    good = "https://wabi-brazil-south-b-primary-api.analysis.windows.net" + TARGET["schema_path"]
    assert mod.allowed_url(good, TARGET, "POST")
    assert not mod.allowed_url(good + "?x=1", TARGET, "POST")
    assert not mod.allowed_url(good.replace("conceptualschema", "querydata"), TARGET, "POST")
    assert not mod.allowed_url(good, TARGET, "DELETE")

def test_schema_summary_extracts_table_and_column_names():
    sample = {
        "models": [{
            "tables": [{
                "name": "Vagas",
                "columns": [
                    {"name": "Município", "dataType": "String"},
                    {"name": "Cargo", "dataType": "String"},
                    {"name": "Empresa", "dataType": "String"}
                ]
            }]
        }]
    }
    summary = mod.summarize_schema(sample)
    assert summary["tables"][0]["name"] == "Vagas"
    assert [x["name"] for x in summary["tables"][0]["columns"]] == ["Município", "Cargo", "Empresa"]
    assert summary["row_values_included"] is False

def test_schema_summary_does_not_include_record_values():
    sample = {
        "models": [{
            "tables": [{
                "name": "Vagas",
                "columns": [{"name": "Cargo", "dataType": "String"}],
                "rows": [{"Cargo": "Operador de produção - exemplo"}]
            }]
        }]
    }
    rendered = str(mod.summarize_schema(sample))
    assert "Operador de produção - exemplo" not in rendered
    assert "Cargo" in rendered

def test_manifest_limits_to_two_requests_and_exact_endpoints():
    import json
    manifest = json.loads((Path(__file__).resolve().parents[1] / "data/sine_mg_schema_targets.json").read_text())
    target = manifest["targets"]["sine_mg_public_powerbi"]
    assert target["max_requests"] == 2
    assert target["models_path"].endswith("/modelsAndExploration")
    assert target["schema_path"] == "/public/reports/conceptualschema"
