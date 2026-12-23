import importlib.util, json
from pathlib import Path
P = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("inspect_sine", P/"scripts/inspecionar_entidades_sine_mg.py")
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
T = {"allowed_host":"wabi-brazil-south-b-primary-api.analysis.windows.net",
     "models_path":"/public/reports/87c59407-9ce3-46a1-b354-11284dbb3dab/modelsAndExploration",
     "schema_path":"/public/reports/conceptualschema"}
def test_get_allowlist():
    u="https://"+T["allowed_host"]+T["models_path"]+"?preferReadOnlySession=true"
    assert m.allowed_url(u,T,"GET")
    assert not m.allowed_url(u.replace("preferReadOnlySession=true","x=1"),T,"GET")
def test_post_allowlist():
    u="https://"+T["allowed_host"]+T["schema_path"]
    assert m.allowed_url(u,T,"POST")
    assert not m.allowed_url(u.replace("conceptualschema","querydata"),T,"POST")
def test_uppercase_entities_and_metadata():
    data={"schemas":[{"schema":{"Entities":[{"Name":"Vagas","Attributes":[{"Name":"Cargo","DataType":"String"}]}]}}]}
    out=m.inspect_entities(data)
    assert out["entity_count"] == 1
    assert out["entities"][0]["metadata"]["Name"] == "Vagas"
    assert out["entities"][0]["nested"][0]["key"] == "Attributes"
def test_never_outputs_row_values():
    data={"schemas":[{"schema":{"Entities":[{"Name":"Vagas","Rows":[{"Cargo":"Segredo"}]}]}}]}
    assert "Segredo" not in str(m.inspect_entities(data))
def test_manifest_two_requests_only():
    d=json.loads((P/"data/sine_mg_schema_targets.json").read_text())
    assert d["targets"]["sine_mg_public_powerbi"]["max_requests"] == 2
