import importlib.util
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("sine_date", ROOT / "scripts" / "consultar_data_atualizacao_sine_mg.py")
M = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(M)

def test_query_is_single_field_and_one_row():
    payload = M.build_payload("model", "dataset", "report")
    cmd = payload["queries"][0]["Query"]["Commands"][0]["SemanticQueryDataShapeCommand"]
    assert cmd["Query"]["From"] == [{"Name": "u", "Entity": M.ENTITY, "Type": 0}]
    assert len(cmd["Query"]["Select"]) == 1
    assert cmd["Query"]["Select"][0]["Name"] == M.PROPERTY
    assert cmd["Binding"]["DataReduction"]["Primary"]["Window"]["Count"] == 1

def test_extracts_only_date_scalar():
    payload = {"results": [{"result": {"data": {
        "descriptor": {"Select": [{"Name": M.PROPERTY, "Value": "v"}]},
        "dsr": {"DS": [{"PH": [{"DM0": [{"S": [{"N": "v"}], "C": ["24 de dezembro de 2026"]}]}]}]}
    }}}]}
    assert M.extract_single_value(payload) == "24 de dezembro de 2026"

def test_rejects_unrequested_field():
    payload = {"results": [{"result": {"data": {
        "descriptor": {"Select": [{"Name": "Ocupação", "Value": "v"}]},
        "dsr": {"DS": [{"PH": [{"DM0": [{"S": [{"N": "v"}], "C": ["Operador"]}]}]}]}
    }}}]}
    try:
        M.extract_single_value(payload)
    except ValueError as exc:
        assert "não autorizada" in str(exc)
    else:
        raise AssertionError("Campo não autorizado foi aceito")

def test_exact_url_allowlist():
    assert M.allowed_url("https://" + M.HOST + M.MODELS_PATH + "?preferReadOnlySession=true", "GET")
    assert M.allowed_url("https://" + M.HOST + M.QUERYDATA_PATH + "?synchronous=true", "POST")
    assert not M.allowed_url("https://" + M.HOST + M.QUERYDATA_PATH + "?synchronous=true&extra=1", "POST")
    assert not M.allowed_url("https://example.com" + M.QUERYDATA_PATH + "?synchronous=true", "POST")
