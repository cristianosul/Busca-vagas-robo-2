import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "sine_date", ROOT / "scripts" / "consultar_data_atualizacao_sine_mg.py"
)
M = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(M)


def response(dm0, value_dicts=None, selected_name=None):
    dataset = {"PH": [{"DM0": dm0}]}
    if value_dicts is not None:
        dataset["ValueDicts"] = value_dicts
    label = selected_name or M.QUERY_NAME
    return {"results": [{"result": {"data": {
        "descriptor": {"Select": [{"Name": label, "Value": label}]},
        "dsr": {"DS": [dataset]},
    }}}]}


def test_query_reproduces_exact_card_min_aggregation_and_one_row():
    payload = M.build_payload("model", "dataset", "report")
    command = payload["queries"][0]["Query"]["Commands"][0]["SemanticQueryDataShapeCommand"]
    query = command["Query"]
    assert query["From"] == [{"Name": "u", "Entity": M.ENTITY, "Type": 0}]
    assert len(query["Select"]) == 1
    selected = query["Select"][0]
    assert selected["Name"] == M.QUERY_NAME
    assert selected["Aggregation"] == {
        "Expression": {"Column": {
            "Expression": {"SourceRef": {"Source": "u"}},
            "Property": M.PROPERTY,
        }},
        "Function": 3,
    }
    assert command["Binding"]["DataReduction"]["Primary"]["Window"]["Count"] == 1


def test_identifies_no_rows():
    result = M.inspect_single_value(response([]))
    assert result["response_state"] == "nenhuma_linha"
    assert result["response_structure"]["dm0_record_count"] == 0


def test_identifies_explicit_null_mask():
    row = {"S": [{"N": M.QUERY_NAME}], "Ø": 1}
    result = M.inspect_single_value(response([row]))
    assert result["response_state"] == "uma_linha_com_valor_em_branco"
    assert result["response_structure"]["null_mask_marks_field"] is True


def test_identifies_omitted_cell_in_compact_row():
    row = {"S": [{"N": M.QUERY_NAME}]}
    result = M.inspect_single_value(response([row]))
    assert result["response_state"] == "uma_linha_com_celula_omitida"
    assert result["last_update_value"] is None


def test_extracts_only_requested_scalar():
    row = {"S": [{"N": M.QUERY_NAME}], "C": ["23 de dezembro de 2026"]}
    result = M.inspect_single_value(response([row]))
    assert result["response_state"] == "valor_encontrado"
    assert result["last_update_value"] == "23 de dezembro de 2026"


def test_resolves_only_selected_field_dictionary():
    row = {"S": [{"N": M.QUERY_NAME, "DN": "D0"}], "C": [0]}
    result = M.inspect_single_value(response([row], {"D0": ["23 de dezembro de 2026"]}))
    assert result["last_update_value"] == "23 de dezembro de 2026"


def test_rejects_unrequested_field_or_aggregation():
    row = {"S": [{"N": M.QUERY_NAME}], "C": ["não deve aparecer"]}
    result = M.inspect_single_value(response([row], selected_name="Ocupação"))
    assert result["response_state"] == "estrutura_inesperada"
    assert result["last_update_value"] is None


def test_exact_url_allowlist():
    assert M.allowed_url("https://" + M.HOST + M.MODELS_PATH + "?preferReadOnlySession=true", "GET")
    assert M.allowed_url("https://" + M.HOST + M.QUERYDATA_PATH + "?synchronous=true", "POST")
    assert not M.allowed_url("https://" + M.HOST + M.QUERYDATA_PATH + "?synchronous=true&extra=1", "POST")
    assert not M.allowed_url("https://example.com" + M.QUERYDATA_PATH + "?synchronous=true", "POST")
