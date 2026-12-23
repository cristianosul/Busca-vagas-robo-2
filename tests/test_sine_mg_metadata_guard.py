import importlib.util
from pathlib import Path

P = Path(__file__).resolve().parents[1] / "scripts" / "inspecionar_metadados_sine_mg.py"
spec = importlib.util.spec_from_file_location("audit", P)
audit = importlib.util.module_from_spec(spec); spec.loader.exec_module(audit)
T = {"allowed_host":"wabi-brazil-south-b-primary-api.analysis.windows.net", "allowed_path":"/public/reports/87c59407-9ce3-46a1-b354-11284dbb3dab/modelsAndExploration"}

def test_exact_endpoint_allowed():
    assert audit.allowed("https://"+T["allowed_host"]+T["allowed_path"]+"?preferReadOnlySession=true", T)
def test_other_host_blocked():
    assert not audit.allowed("https://evil.example"+T["allowed_path"]+"?preferReadOnlySession=true", T)
def test_other_path_blocked():
    assert not audit.allowed("https://"+T["allowed_host"]+"/querydata?preferReadOnlySession=true", T)
def test_extra_query_blocked():
    assert not audit.allowed("https://"+T["allowed_host"]+T["allowed_path"]+"?preferReadOnlySession=true&x=1", T)
def test_http_blocked():
    assert not audit.allowed("http://"+T["allowed_host"]+T["allowed_path"]+"?preferReadOnlySession=true", T)
def test_metadata_summary_extracts_schema_only():
    x = audit.summarize({"tables":[{"type":"Table","name":"Vagas","columns":[{"type":"Column","name":"Município","dataType":"String"}]}]})
    assert any(i["name"] == "Vagas" for i in x["tables"])
    assert any(i["name"] == "Município" for i in x["columns"])
