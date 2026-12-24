import importlib.util
import json
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "consultar_esquema_sine_mg.py"
spec = importlib.util.spec_from_file_location("consultar_esquema_sine_mg", SCRIPT)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def _target():
    manifest_path = Path(__file__).resolve().parents[1] / "data" / "sine_mg_schema_targets.json"
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    return mod.normalize_target(data["targets"]["sine_mg_public_powerbi"])


def test_get_only_exact_host_path_and_query():
    target = _target()
    good = target["models_endpoint"] + "?preferReadOnlySession=true"
    assert mod.allowed_url(good, target, "GET")
    assert not mod.allowed_url(good.replace("preferReadOnlySession=true", "x=1"), target, "GET")
    assert not mod.allowed_url(good.replace("/public/reports/", "/wrong/"), target, "GET")
    assert not mod.allowed_url(good.replace(target["allowed_host"], "example.com"), target, "GET")
    assert not mod.allowed_url(good + "&extra=1", target, "GET")


def test_post_only_exact_schema_path_and_no_query():
    target = _target()
    good = target["schema_endpoint"]
    assert mod.allowed_url(good, target, "POST")
    assert not mod.allowed_url(good + "?x=1", target, "POST")
    assert not mod.allowed_url(good.replace("conceptualschema", "querydata"), target, "POST")
    assert not mod.allowed_url(good, target, "DELETE")


def test_schema_summary_extracts_table_and_column_names():
    sample = {"models": [{"tables": [{"name": "Vagas", "columns": [
        {"name": "Município", "dataType": "String"},
        {"name": "Cargo", "dataType": "String"},
        {"name": "Empresa", "dataType": "String"},
    ]}]}]}
    summary = mod.summarize_schema(sample)
    assert summary["tables"][0]["name"] == "Vagas"
    assert [x["name"] for x in summary["tables"][0]["columns"]] == ["Município", "Cargo", "Empresa"]
    assert summary["row_values_included"] is False


def test_schema_summary_does_not_include_record_values():
    sample = {"models": [{"tables": [{"name": "Vagas", "columns": [
        {"name": "Cargo", "dataType": "String"}],
        "rows": [{"Cargo": "Operador de produção - exemplo"}]}]}]}
    rendered = json.dumps(mod.summarize_schema(sample), ensure_ascii=False)
    assert "Operador de produção - exemplo" not in rendered
    assert "Cargo" in rendered


def test_manifest_uses_two_fixed_readonly_routes_without_manifest_edits():
    target = _target()
    assert mod.MAX_REQUESTS == 2
    assert target["max_requests"] == 2
    assert target["models_path"].endswith("/modelsAndExploration")
    assert target["schema_path"] == "/public/reports/conceptualschema"
    assert target["schema_endpoint"].endswith("/public/reports/conceptualschema")
    assert "querydata" not in json.dumps(target).lower()
