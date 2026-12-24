import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "inspect_sine_fields", ROOT / "scripts" / "inspecionar_campos_sine_mg.py"
)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def _target():
    manifest = json.loads((ROOT / "data" / "sine_mg_schema_targets.json").read_text(encoding="utf-8"))
    return MODULE.normalize_target(manifest["targets"]["sine_mg_public_powerbi"])


def test_get_allowlist_is_exact():
    target = _target()
    url = target["models_endpoint"] + "?preferReadOnlySession=true"
    assert MODULE.allowed_url(url, target, "GET")
    assert not MODULE.allowed_url(url.replace("preferReadOnlySession=true", "x=1"), target, "GET")
    assert not MODULE.allowed_url(url.replace(target["allowed_host"], "example.com"), target, "GET")
    assert not MODULE.allowed_url(url + "&extra=1", target, "GET")


def test_post_allowlist_is_conceptualschema_only():
    target = _target()
    url = target["schema_endpoint"]
    assert MODULE.allowed_url(url, target, "POST")
    assert not MODULE.allowed_url(url.replace("conceptualschema", "querydata"), target, "POST")
    assert not MODULE.allowed_url(url + "?x=1", target, "POST")


def test_extracts_property_names_and_types():
    payload = {"schemas": [{"schema": {"Entities": [{"Name": "vagas_posto", "Properties": [
        {"Name": "Cargo", "DataType": "String", "EdmName": "Cargo", "Hidden": False},
        {"Name": "Municipio", "DataType": "String"},
        {"Name": "Quantidade", "DataType": "Int64"},
    ]}]}}]}
    report = MODULE.inspect_schema(payload)
    entity = report["entities"][0]
    assert report["entity_count"] == 1
    assert entity["entity"] == "vagas_posto"
    assert [(field["Name"], field["DataType"]) for field in entity["fields"]] == [
        ("Cargo", "String"), ("Municipio", "String"), ("Quantidade", "Int64")
    ]


def test_never_emits_row_values_or_unapproved_nested_values():
    payload = {"schemas": [{"schema": {"Entities": [{"Name": "vagas_posto", "Properties": [
        {"Name": "Cargo", "DataType": "String", "Column": {"Secret": "NAO_EXIBIR"}}],
        "Rows": [{"Cargo": "VAGA_EXEMPLO_CONFIDENCIAL"}],
        "Data": [{"Description": "TEXTO_DE_REGISTRO"}]}]}}]}
    rendered = json.dumps(MODULE.inspect_schema(payload), ensure_ascii=False)
    assert "VAGA_EXEMPLO_CONFIDENCIAL" not in rendered
    assert "TEXTO_DE_REGISTRO" not in rendered
    assert "NAO_EXIBIR" not in rendered
    assert '"Cargo"' in rendered


def test_only_scalar_metadata_is_returned():
    assert MODULE.safe_scalar({"Name": "not allowed"}) is None
    assert MODULE.safe_scalar("x" * 300) == "x" * MODULE.MAX_SCALAR_LENGTH


def test_manifest_uses_two_fixed_routes_and_never_querydata():
    target = _target()
    assert MODULE.MAX_REQUESTS == 2
    assert target["max_requests"] == 2
    assert target["schema_path"] == "/public/reports/conceptualschema"
    assert target["schema_endpoint"].endswith("/public/reports/conceptualschema")
    assert "querydata" not in json.dumps(target).lower()
