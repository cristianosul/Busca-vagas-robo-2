import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "inspect_sine_entities", ROOT / "scripts" / "inspecionar_entidades_sine_mg.py"
)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def _target():
    manifest = json.loads((ROOT / "data" / "sine_mg_schema_targets.json").read_text(encoding="utf-8"))
    return MODULE.normalize_target(manifest["targets"]["sine_mg_public_powerbi"])


def test_get_allowlist():
    target = _target()
    url = target["models_endpoint"] + "?preferReadOnlySession=true"
    assert MODULE.allowed_url(url, target, "GET")
    assert not MODULE.allowed_url(url.replace("preferReadOnlySession=true", "x=1"), target, "GET")
    assert not MODULE.allowed_url(url.replace(target["allowed_host"], "example.com"), target, "GET")


def test_post_allowlist():
    target = _target()
    url = target["schema_endpoint"]
    assert MODULE.allowed_url(url, target, "POST")
    assert not MODULE.allowed_url(url.replace("conceptualschema", "querydata"), target, "POST")
    assert not MODULE.allowed_url(url + "?x=1", target, "POST")


def test_uppercase_entities_and_metadata():
    data = {"schemas": [{"schema": {"Entities": [{"Name": "Vagas", "Attributes": [
        {"Name": "Cargo", "DataType": "String"}]}]}}]}
    output = MODULE.inspect_entities(data)
    assert output["entity_count"] == 1
    assert output["entities"][0]["metadata"]["Name"] == "Vagas"
    assert output["entities"][0]["nested"][0]["key"] == "Attributes"


def test_never_outputs_row_values():
    data = {"schemas": [{"schema": {"Entities": [{"Name": "Vagas", "Rows": [
        {"Cargo": "Segredo"}]}]}}]}
    assert "Segredo" not in str(MODULE.inspect_entities(data))


def test_manifest_uses_two_fixed_routes_only():
    target = _target()
    assert MODULE.MAX_REQUESTS == 2
    assert target["max_requests"] == 2
    assert target["schema_path"] == "/public/reports/conceptualschema"
    assert "querydata" not in json.dumps(target).lower()
