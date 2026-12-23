from scripts.inspecionar_consultas_visuais_sine_mg import (
    allowed_url,
    parse_json_value,
    summarize_visuals,
)

TARGET = {
    "allowed_host": "wabi-brazil-south-b-primary-api.analysis.windows.net",
    "models_path": "/public/reports/87c59407-9ce3-46a1-b354-11284dbb3dab/modelsAndExploration",
}


def test_exact_readonly_url_only():
    good = "https://wabi-brazil-south-b-primary-api.analysis.windows.net/public/reports/87c59407-9ce3-46a1-b354-11284dbb3dab/modelsAndExploration?preferReadOnlySession=true"
    assert allowed_url(good, TARGET)
    assert not allowed_url(good.replace("preferReadOnlySession=true", "preferReadOnlySession=false"), TARGET)
    assert not allowed_url(good.replace("/modelsAndExploration", "/querydata"), TARGET)
    assert not allowed_url(good.replace("https://", "http://"), TARGET)
    assert not allowed_url(good + "&extra=1", TARGET)


def test_parse_serialized_visual_metadata():
    assert parse_json_value('{"a":1}') == {"a": 1}
    assert parse_json_value("not-json") is None


def test_extracts_only_visual_query_references_and_not_filter_literals():
    payload = {
        "exploration": {
            "sections": [{
                "displayName": "Vagas Sine MG",
                "visualContainers": [{
                    "config": '{"singleVisual":{"visualType":"table","vcObjects":{"title":[{"properties":{"text":{"expr":{"Literal":{"Value":"\\u0027Vagas por município\\u0027"}}}}}]}}}',
                    "query": '{"Commands":[{"SemanticQueryDataShapeCommand":{"Query":{"From":[{"Name":"v","Entity":"vagas drive","Type":0}],"Select":[{"Column":{"Expression":{"SourceRef":{"Source":"v"}},"Property":"municipio"},"Name":"vagas drive.municipio","NativeReferenceName":"Município"}],"Where":[{"Condition":{"Comparison":{"Right":{"Literal":{"Value":"\\u0027Amostra privada\\u0027"}}}}}]}}}]}',
                    "dataTransforms": '{"Rows":[{"sensitive":"must-not-appear"}]}',
                }]
            }]
        }
    }
    result = summarize_visuals(payload)
    visual = result["visuals"][0]
    assert visual["visual_type"] == "table"
    assert visual["tables"] == ["vagas drive"]
    assert visual["fields"] == ["municipio"]
    assert visual["projection_labels"] == ["Município"]
    rendered = str(result)
    assert "Amostra privada" not in rendered
    assert "must-not-appear" not in rendered
    assert result["querydata_called"] is False
    assert result["table_rows_read"] is False


def test_no_visuals_returns_empty_safe_summary():
    result = summarize_visuals({"exploration": {"sections": []}})
    assert result["visual_count_inspected"] == 0
    assert result["metadata_only"] is True
