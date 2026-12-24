from __future__ import annotations

import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).parents[1] / "scripts" / "ler_ate_5_registros_sine_mg.py"
spec = importlib.util.spec_from_file_location("sine_mg_reader", SCRIPT)
reader = importlib.util.module_from_spec(spec)
assert spec and spec.loader
spec.loader.exec_module(reader)


def test_query_payload_has_hard_limit_of_five():
    payload = reader.build_query_payload("model-1", "dataset-1", "report-1")
    command = payload["queries"][0]["Query"]["Commands"][0]["SemanticQueryDataShapeCommand"]
    assert command["Binding"]["DataReduction"]["Primary"]["Window"]["Count"] == 5
    assert payload["modelId"] == "model-1"
    assert len(command["Query"]["Select"]) == 8


def test_parser_decodes_dictionary_and_compressed_rows():
    sample = {
        "results": [{"result": {"data": {
            "descriptor": {"Select": [
                {"Value": "G0", "Name": "Município"},
                {"Value": "G1", "Name": "Total de Vagas"},
            ]},
            "dsr": {"DS": [{
                "ValueDicts": {"D0": ["Belo Horizonte", "Contagem"]},
                "PH": [{"DM0": [
                    {"S": [{"N": "G0", "T": 1, "DN": "D0"}, {"N": "G1", "T": 3}], "C": [0, 12]},
                    {"C": [1, 7], "R": 0},
                ]}],
            }]},
        }}}]
    }
    rows = reader.parse_querydata_rows(sample)
    assert rows == [
        {"Município": "Belo Horizonte", "Total de Vagas": 12},
        {"Município": "Contagem", "Total de Vagas": 7},
    ]


def test_parser_never_returns_a_sixth_record():
    rows = [{"S": [{"N": "G0", "T": 1}], "C": [f"Cidade {i}"]} for i in range(8)]
    sample = {"results": [{"result": {"data": {
        "descriptor": {"Select": [{"Value": "G0", "Name": "Município"}]},
        "dsr": {"DS": [{"PH": [{"DM0": rows}]}]},
    }}}]}
    parsed = reader.parse_querydata_rows(sample)
    assert len(parsed) == 5


def test_allowlist_blocks_unapproved_paths_and_hosts():
    target = {
        "allowed_host": reader.EXPECTED_HOST,
        "models_path": reader.EXPECTED_MODELS_PATH,
    }
    assert reader._allowed_url(
        f"https://{reader.EXPECTED_HOST}{reader.QUERYDATA_PATH}?synchronous=true",
        method="POST", target=target,
    )
    assert not reader._allowed_url(
        f"https://{reader.EXPECTED_HOST}/public/reports/other?synchronous=true",
        method="POST", target=target,
    )
    assert not reader._allowed_url(
        f"https://example.com{reader.QUERYDATA_PATH}?synchronous=true",
        method="POST", target=target,
    )


def test_target_manifest_cannot_change_endpoint():
    target = {
        "allowed_host": reader.EXPECTED_HOST,
        "models_path": reader.EXPECTED_MODELS_PATH,
        "models_endpoint": f"https://{reader.EXPECTED_HOST}{reader.EXPECTED_MODELS_PATH}",
        "resource_key": "not-empty",
        "max_response_bytes": 1024,
    }
    assert reader._validate_target(target)["allowed_host"] == reader.EXPECTED_HOST
    target["models_path"] = "/public/reports/another/modelsAndExploration"
    try:
        reader._validate_target(target)
    except ValueError:
        pass
    else:
        raise AssertionError("Endpoint adulterado foi aceito")
