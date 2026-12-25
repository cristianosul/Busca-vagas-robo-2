import base64
import gzip
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "sine_date", ROOT / "scripts" / "consultar_data_atualizacao_sine_mg.py"
)
M = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(M)


def response(dm0, value_dicts=None, selected_name=None, selected_value="G0"):
    dataset = {"PH": [{"DM0": dm0}]}
    if value_dicts is not None:
        dataset["ValueDicts"] = value_dicts
    label = selected_name or M.QUERY_NAME
    return {"results": [{"result": {"data": {
        "descriptor": {"Select": [{"Name": label, "Value": selected_value}]},
        "dsr": {"DS": [dataset]},
    }}}]}


def header():
    return {"S": [{"N": "G0", "T": 2}]}


def make_target_card(cache=None, query_ref=None, entity=None, property_name=None, aggregation=3, visual_type="card"):
    column = {
        "Expression": {"SourceRef": {"Entity": entity or M.ENTITY}},
        "Property": property_name or M.PROPERTY,
    }
    field = {"Aggregation": {"Expression": {"Column": column}, "Function": aggregation}}
    container = {
        "content": json.dumps({"visual": {
            "visualType": visual_type,
            "query": {"queryState": {"Values": {"projections": [{
                "field": field,
                "queryRef": query_ref or M.QUERY_NAME,
            }]}}},
        }}),
    }
    if cache is not None:
        container["dataBinaryBase64Encoded"] = base64.b64encode(
            gzip.compress(json.dumps(cache).encode())
        ).decode()
    return container


def metadata_with_pages(*pages):
    return {"exploration": {"explorationContent": {"explorationDocument": {
        "pages": [{"visualContainers": page} for page in pages]
    }}}}


def test_query_reproduces_exact_card_min_aggregation_and_one_data_row():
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


def test_schema_only_header_is_not_counted_as_data_row():
    result = M.inspect_single_value(response([header()]))
    assert result["response_state"] == "somente_cabecalho_sem_linha_de_valor"
    assert result["response_structure"]["data_row_count"] == 0


def test_reads_value_when_header_and_data_are_separate_rows():
    result = M.inspect_single_value(response([header(), {"C": ["23 de dezembro de 2026"]}]))
    assert result["response_state"] == "valor_encontrado"
    assert result["last_update_value"] == "23 de dezembro de 2026"
    assert result["response_structure"]["data_row_count"] == 1


def test_reads_value_when_header_and_cell_share_first_row():
    result = M.inspect_single_value(response([{
        "S": [{"N": "G0", "T": 2}], "C": ["23 de dezembro de 2026"]
    }]))
    assert result["response_state"] == "valor_encontrado"
    assert result["last_update_value"] == "23 de dezembro de 2026"


def test_identifies_explicit_null_mask_on_data_row():
    result = M.inspect_single_value(response([header(), {"Ø": 1}]))
    assert result["response_state"] == "uma_linha_com_valor_em_branco"


def test_resolves_only_the_selected_field_dictionary():
    result = M.inspect_single_value(response([
        {"S": [{"N": "G0", "T": 1, "DN": "D0"}]}, {"C": [0]}
    ], {"D0": ["23 de dezembro de 2026"]}))
    assert result["last_update_value"] == "23 de dezembro de 2026"


def test_rejects_unrequested_field_or_aggregation():
    result = M.inspect_single_value(response([header(), {"C": ["não deve aparecer"]}], selected_name="Ocupação"))
    assert result["response_state"] == "estrutura_inesperada"
    assert result["last_update_value"] is None


def test_rejects_multiple_data_rows_even_when_header_is_separate():
    result = M.inspect_single_value(response([
        header(), {"C": ["23 de dezembro de 2026"]}, {"C": ["24 de dezembro de 2026"]}
    ]))
    assert result["response_state"] == "estrutura_inesperada"


def test_exact_url_allowlist():
    assert M.allowed_url("https://" + M.HOST + M.MODELS_PATH + "?preferReadOnlySession=true", "GET")
    assert M.allowed_url("https://" + M.HOST + M.QUERYDATA_PATH + "?synchronous=true", "POST")
    assert not M.allowed_url("https://" + M.HOST + M.QUERYDATA_PATH + "?synchronous=true&extra=1", "POST")
    assert not M.allowed_url("https://example.com" + M.QUERYDATA_PATH + "?synchronous=true", "POST")


def test_finds_exact_card_without_using_visual_position():
    cache = response([header(), {"C": ["23 de dezembro de 2026"]}])
    metadata = metadata_with_pages([{}, {}, make_target_card(cache)])
    diagnosis, info = M.inspect_visual_cache(metadata, M.MAX_BYTES)
    assert diagnosis["last_update_value"] == "23 de dezembro de 2026"
    assert info["target_visual_confirmed"] is True
    assert info["visual_cache_used"] is True
    assert info["matching_visual_count"] == 1


def test_finds_exact_card_across_pages():
    cache = response([header(), {"C": ["23 de dezembro de 2026"]}])
    metadata = metadata_with_pages([{}, {}], [make_target_card(cache)])
    diagnosis, info = M.inspect_visual_cache(metadata, M.MAX_BYTES)
    assert diagnosis["last_update_value"] == "23 de dezembro de 2026"
    assert info["target_visual_confirmed"] is True


def test_rejects_card_with_wrong_query_reference():
    metadata = metadata_with_pages([make_target_card(query_ref="another.field")])
    diagnosis, info = M.inspect_visual_cache(metadata, M.MAX_BYTES)
    assert diagnosis is None
    assert info["target_visual_confirmed"] is False


def test_rejects_card_with_wrong_entity_property_or_aggregation():
    for bad in (
        make_target_card(entity="Ocupação"),
        make_target_card(property_name="Ocupação"),
        make_target_card(aggregation=0),
    ):
        assert not M.is_exact_update_card(bad)


def test_rejects_visual_that_is_not_a_card():
    assert not M.is_exact_update_card(make_target_card(visual_type="table"))


def test_ambiguous_duplicate_cards_fail_closed():
    metadata = metadata_with_pages([make_target_card(), make_target_card()])
    diagnosis, info = M.inspect_visual_cache(metadata, M.MAX_BYTES)
    assert diagnosis is None
    assert info["target_visual_confirmed"] is False
    assert info["visual_cache_status"] == "visual_alvo_ambiguo"
    assert info["matching_visual_count"] == 2


def test_unrelated_visual_cache_is_never_used():
    unrelated = {"dataBinaryBase64Encoded": base64.b64encode(gzip.compress(b'{"private":"other visual"}')).decode()}
    unrelated["content"] = json.dumps({"visual": {"visualType": "card", "query": {"queryState": {}}}})
    diagnosis, info = M.inspect_visual_cache(metadata_with_pages([unrelated]), M.MAX_BYTES)
    assert diagnosis is None
    assert info["visual_cache_present"] is False


def metadata_with_sections(*sections):
    return {"exploration": {"sections": [
        {"visualContainers": section} for section in sections
    ]}}


def test_finds_exact_card_in_compact_exploration_sections():
    cache = response([header(), {"C": ["23 de dezembro de 2026"]}])
    metadata = metadata_with_sections([{}, make_target_card(cache)])
    diagnosis, info = M.inspect_visual_cache(metadata, M.MAX_BYTES)
    assert diagnosis["last_update_value"] == "23 de dezembro de 2026"
    assert info["target_visual_confirmed"] is True
    assert info["visual_cache_used"] is True


def test_finds_exact_card_in_nested_exploration_content_visual_containers():
    cache = response([header(), {"C": ["23 de dezembro de 2026"]}])
    metadata = {"exploration": {"explorationContent": json.dumps({
        "report": {"pages": [{"visualContainers": [make_target_card(cache)]}]}
    })}}
    diagnosis, info = M.inspect_visual_cache(metadata, M.MAX_BYTES)
    assert diagnosis["last_update_value"] == "23 de dezembro de 2026"
    assert info["target_visual_confirmed"] is True


def test_duplicate_representation_of_same_visual_list_is_counted_once():
    card = make_target_card(response([header(), {"C": ["23 de dezembro de 2026"]}]))
    same_list = [card]
    metadata = {"exploration": {
        "sections": [{"visualContainers": same_list}],
        "explorationContent": {"explorationDocument": {"pages": [
            {"visualContainers": same_list}
        ]}},
    }}
    diagnosis, info = M.inspect_visual_cache(metadata, M.MAX_BYTES)
    assert diagnosis["last_update_value"] == "23 de dezembro de 2026"
    assert info["matching_visual_count"] == 1


def test_duplicate_exact_cards_across_sections_and_pages_fail_closed():
    metadata = metadata_with_sections([make_target_card()], [make_target_card()])
    diagnosis, info = M.inspect_visual_cache(metadata, M.MAX_BYTES)
    assert diagnosis is None
    assert info["matching_visual_count"] == 2
    assert info["visual_cache_status"] == "visual_alvo_ambiguo"


def test_supports_single_visual_config_with_separate_query_metadata():
    card = {
        "config": json.dumps({"singleVisual": {"visualType": "card"}}),
        "query": json.dumps({"queryState": {"Values": {"projections": [{
            "field": {
                "Aggregation": {"Expression": {"Column": {
                    "Expression": {"SourceRef": {"Entity": M.ENTITY}},
                    "Property": M.PROPERTY,
                }}, "Function": 3},
            },
            "queryRef": M.QUERY_NAME,
        }]}}}),
        "dataBinaryBase64Encoded": base64.b64encode(gzip.compress(
            json.dumps(response([header(), {"C": ["23 de dezembro de 2026"]}])).encode()
        )).decode(),
    }
    diagnosis, info = M.inspect_visual_cache(metadata_with_sections([card]), M.MAX_BYTES)
    assert diagnosis["last_update_value"] == "23 de dezembro de 2026"
    assert info["target_visual_confirmed"] is True


def test_visual_list_limit_fails_closed_without_reading_cache():
    old = M.MAX_PAGES_TO_INSPECT
    try:
        M.MAX_PAGES_TO_INSPECT = 1
        metadata = metadata_with_sections([{}], [make_target_card()])
        diagnosis, info = M.inspect_visual_cache(metadata, M.MAX_BYTES)
        assert diagnosis is None
        assert info["target_visual_confirmed"] is False
        assert info["visual_cache_status"] == "limite_de_visuais_inspecionados"
    finally:
        M.MAX_PAGES_TO_INSPECT = old
