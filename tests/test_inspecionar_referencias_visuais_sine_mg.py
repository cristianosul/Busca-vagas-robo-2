import importlib.util
import json
from pathlib import Path

SCRIPT = Path(__file__).parents[1] / "scripts" / "inspecionar_referencias_visuais_sine_mg.py"
spec = importlib.util.spec_from_file_location("sine_mg_visual_reference_audit", SCRIPT)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

TARGET = {
    "allowed_host": "wabi-brazil-south-b-primary-api.analysis.windows.net",
    "models_path": "/public/reports/87c59407-9ce3-46a1-b354-11284dbb3dab/modelsAndExploration",
}


def _source(entity="vagas_posto", alias="v"):
    return {"Expression": {"SourceRef": {"Entity": entity, "Source": alias}}}


def test_exact_metadata_endpoint_only():
    url = (
        "https://wabi-brazil-south-b-primary-api.analysis.windows.net"
        "/public/reports/87c59407-9ce3-46a1-b354-11284dbb3dab"
        "/modelsAndExploration?preferReadOnlySession=true"
    )
    assert mod.allowed_url(url, TARGET)
    assert not mod.allowed_url(url.replace("modelsAndExploration", "querydata"), TARGET)
    assert not mod.allowed_url(url.replace("preferReadOnlySession=true", "preferReadOnlySession=false"), TARGET)
    assert not mod.allowed_url(url.replace("https://", "http://"), TARGET)
    assert not mod.allowed_url(url + "&extra=1", TARGET)


def test_new_visual_query_projection_and_filter_reference():
    payload = {
        "models": [{
            "columns": [{
                **_source(),
                "Property": "Município",
            }]
        }],
        "exploration": {
            "sections": [{
                "visualContainers": [{
                    "content": json.dumps({
                        "visual": {
                            "visualType": "tableEx",
                            "query": {
                                "queryState": {
                                    "Values": {
                                        "projections": [{
                                            "field": {
                                                "Column": {
                                                    "Expression": {
                                                        "SourceRef": {"Entity": "vagas_posto", "Source": "v"}
                                                    },
                                                    "Property": "Município",
                                                },
                                            },
                                            "queryRef": "vagas_posto.Município",
                                            "nativeQueryRef": "Município",
                                        }]
                                    }
                                }
                            }
                        }
                    }),
                    "filters": json.dumps([{
                        "expression": {
                            "Column": {
                                "Expression": {
                                    "SourceRef": {"Entity": "vagas_posto", "Source": "v"}
                                },
                                "Property": "Município",
                            }
                        },
                        "filter": {
                            "Where": [{
                                "Condition": {
                                    "In": {"Values": [{"Literal": {"Value": "MUNICIPIO PRIVADO"}}]}
                                }
                            }]
                        }
                    }]),
                }]
            }]
        },
    }
    result = mod.summarize(payload)
    visual = result["visuals"][0]
    assert visual["projection_references"] == [{"field": "Município", "entity": "vagas_posto"}]
    assert visual["filter_references"] == [{"field": "Município", "entity": "vagas_posto"}]
    assert visual["filter_to_projection_overlap"] == [{"field": "Município", "entity": "vagas_posto"}]
    assert visual["filter_model_matches"][0]["match_status"] == "exact_field_and_entity_match"
    assert "MUNICIPIO PRIVADO" not in json.dumps(result, ensure_ascii=False)


def test_legacy_prototype_query_maps_known_source_alias():
    payload = {
        "exploration": {
            "sections": [{
                "visualContainers": [{
                    "config": json.dumps({
                        "singleVisual": {
                            "visualType": "table",
                            "prototypeQuery": {
                                "From": [{"Name": "v", "Entity": "vagas_posto", "Type": 0}],
                                "Select": [{
                                    "Column": {
                                        "Expression": {"SourceRef": {"Source": "v"}},
                                        "Property": "Ocupação",
                                    },
                                    "Name": "IDENTIFICADOR_PRIVADO",
                                    "NativeReferenceName": "OUTRO_IDENTIFICADOR_PRIVADO",
                                }],
                            },
                        }
                    }),
                    "filters": json.dumps([{
                        "expression": {
                            "Column": {
                                "Expression": {"SourceRef": {"Source": "v"}},
                                "Property": "Ocupação",
                            }
                        },
                        "filter": {"Where": [{"Condition": {"In": {
                            "Values": [{"Literal": {"Value": "VALOR_PRIVADO"}}]
                        }}}]},
                    }]),
                }]
            }]
        }
    }
    result = mod.summarize(payload)
    visual = result["visuals"][0]
    assert visual["projection_references"] == [{"field": "Ocupação", "entity": "vagas_posto"}]
    assert visual["filter_references"] == [{"field": "Ocupação", "entity": "vagas_posto"}]
    rendered = json.dumps(result, ensure_ascii=False)
    for hidden in ("IDENTIFICADOR_PRIVADO", "OUTRO_IDENTIFICADOR_PRIVADO", "VALOR_PRIVADO"):
        assert hidden not in rendered


def test_unknown_field_entity_role_and_visual_type_are_not_emitted():
    payload = {
        "exploration": {
            "sections": [{
                "visualContainers": [{
                    "content": {
                        "visual": {
                            "visualType": "NOME_VISUAL_PRIVADO",
                            "query": {
                                "queryState": {
                                    "NOME_FUNCAO_PRIVADO": {
                                        "projections": [{
                                            "field": {
                                                "Column": {
                                                    "Expression": {"SourceRef": {"Entity": "TABELA_PRIVADA"}},
                                                    "Property": "CAMPO_PRIVADO",
                                                }
                                            }
                                        }]
                                    }
                                }
                            }
                        }
                    }
                }]
            }]
        }
    }
    rendered = json.dumps(mod.summarize(payload), ensure_ascii=False)
    for hidden in ("NOME_VISUAL_PRIVADO", "NOME_FUNCAO_PRIVADO", "TABELA_PRIVADA", "CAMPO_PRIVADO"):
        assert hidden not in rendered
    assert '"unknown_identifiers_emitted": false' in rendered


def test_sensitive_branches_are_not_traversed():
    payload = {
        "exploration": {
            "sections": [{
                "visualContainers": [{
                    "content": {
                        "visual": {
                            "query": {
                                "queryState": {
                                    "Values": {
                                        "projections": [{
                                            "field": {
                                                "Column": {
                                                    "Expression": {"SourceRef": {"Entity": "vagas_posto"}},
                                                    "Property": "PCD",
                                                }
                                            }
                                        }]
                                    }
                                }
                            }
                        }
                    },
                    "dataTransforms": {"Rows": [{"employee": "NAO_EMITIR"}]},
                    "data": {"records": [{"x": "NAO_EMITIR_2"}]},
                }]
            }]
        }
    }
    result = mod.summarize(payload)
    rendered = json.dumps(result, ensure_ascii=False)
    assert "NAO_EMITIR" not in rendered
    assert "NAO_EMITIR_2" not in rendered
    assert result["visuals"][0]["projection_references"] == [
        {"field": "PCD", "entity": "vagas_posto"}
    ]


def test_embedded_page_visual_list_is_supported():
    payload = {
        "exploration": {
            "explorationContent": json.dumps({
                "explorationDocument": {
                    "pages": [{
                        "visualContainers": [{
                            "config": json.dumps({"singleVisual": {"visualType": "card"}})
                        }]
                    }]
                }
            })
        }
    }
    result = mod.summarize(payload)
    assert result["visual_count_inspected"] == 1
    assert result["visuals"][0]["visual_type_present"] is True


def test_bounded_read_and_safety_flags():
    result = mod.summarize({"exploration": {"sections": []}})
    assert result["visual_count_inspected"] == 0
    assert result["unknown_identifiers_emitted"] is False
    assert result["arbitrary_dictionary_keys_emitted"] is False
    assert result["literal_or_filter_values_emitted"] is False
    assert result["row_data_read"] is False
    assert result["querydata_called"] is False
    assert result["records_read"] == 0
    assert result["database_access"] is False
    assert result["neon_access"] is False
    assert result["writes_performed"] is False
    assert result["candidates_created"] is False
    assert result["publishing_enabled"] is False
    assert mod.MAX_RESPONSE_BYTES == 1_048_576
    assert mod.MAX_VISUALS == 30
