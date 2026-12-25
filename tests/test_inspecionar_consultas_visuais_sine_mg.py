from scripts.inspecionar_consultas_visuais_sine_mg import (
    allowed_url,
    decode_json_string,
    summarize,
)

TARGET = {
    "allowed_host": "wabi-brazil-south-b-primary-api.analysis.windows.net",
    "models_path": "/public/reports/87c59407-9ce3-46a1-b354-11284dbb3dab/modelsAndExploration",
}


def test_exact_readonly_url_only():
    good = (
        "https://wabi-brazil-south-b-primary-api.analysis.windows.net"
        "/public/reports/87c59407-9ce3-46a1-b354-11284dbb3dab"
        "/modelsAndExploration?preferReadOnlySession=true"
    )
    assert allowed_url(good, TARGET)
    assert not allowed_url(
        good.replace("preferReadOnlySession=true", "preferReadOnlySession=false"),
        TARGET,
    )
    assert not allowed_url(good.replace("/modelsAndExploration", "/querydata"), TARGET)
    assert not allowed_url(good.replace("https://", "http://"), TARGET)
    assert not allowed_url(good + "&extra=1", TARGET)


def test_decode_serialized_visual_metadata():
    assert decode_json_string('{"a":1}') == {"a": 1}
    assert decode_json_string("not-json") == "not-json"


def test_extracts_query_references_without_filter_literals_or_rows():
    payload = {
        "exploration": {
            "sections": [{
                "displayName": "Vagas Sine MG",
                "visualContainers": [{
                    "config": (
                        '{"singleVisual":{"visualType":"table",'
                        '"vcObjects":{"title":[{"properties":{"text":'
                        '{"expr":{"Literal":{"Value":"\\\\u0027Vagas por município\\\\u0027"}}}}}]}}}'
                    ),
                    "query": (
                        '{"Commands":[{"SemanticQueryDataShapeCommand":{"Query":'
                        '{"From":[{"Name":"v","Entity":"vagas drive","Type":0}], '
                        '"Select":[{"Column":{"Expression":{"SourceRef":{"Source":"v"}},'
                        '"Property":"municipio"},"Name":"vagas drive.municipio",'
                        '"NativeReferenceName":"Município"}], '
                        '"Where":[{"Condition":{"Comparison":{"Right":'
                        '{"Literal":{"Value":"\\\\u0027Amostra privada\\\\u0027"}}}}}]'
                        '}}}]}'
                    ),
                    "dataTransforms": '{"Rows":[{"sensitive":"must-not-appear"}]}',
                }]
            }]
        }
    }
    result = summarize(payload)
    visual = result["visuals"][0]
    assert "table" in visual["visual_type"]
    assert visual["query_definition_count"] == 1
    definition = visual["query_definitions"][0]

    # O inspetor organiza consultas antigas dentro de legacy_query_shapes.
    # Validamos apenas identificadores de fonte/campo, nunca filtros ou linhas.
    legacy_shape = definition["legacy_query_shapes"][0]
    assert legacy_shape["sources"] == [{"alias": "v", "entity": "vagas drive"}]
    assert legacy_shape["selected_fields"][0]["field"] == "municipio"
    assert "Amostra privada" not in str(result)
    assert "must-not-appear" not in str(result)
    assert result["metadata_only"] is True
    assert result["scalar_values_emitted"] is False
    assert result["filter_literal_values_emitted"] is False


def test_no_visuals_returns_empty_safe_summary():
    result = summarize({"exploration": {"sections": []}})
    assert result["visual_count_inspected"] == 0
    assert result["visuals_with_query_definitions"] == 0
    assert result["metadata_only"] is True
