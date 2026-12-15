from app.pilot_pdf_panel import extract_panel_vacancy_records


def test_caxias_pdf_real_records_classify_only_ibge_municipalities():
    """Regressão baseada nos códigos e descrições do PDF real de 14/12/2026."""
    text = (
        "14/12/2026 (Segunda-feira)\n"
        "A FGTAS/SINE de Caxias do Sul - RS oferece 166 vagas para o dia 14/12/2026.\n"
        "9323865 - AUXILIAR DE LINHA DE PRODUÇÃO - TRABALHAR EM GARIBALDI. "
        "AUXILIAR NA PRODUÇÃO EM DIVERSOS SETORES DA EMPRESA.\n"
        "9266144 - AUXILIAR DE LOGÍSTICA - OBRIGATÓRIO: ENSINO FUNDAMENTAL. "
        "TRABALHAR EM FLORES DA CUNHA.\n"
        "9349451 - MOTORISTA ENTREGADOR - TRABALHAR EM FARROUPILHA. "
        "OBRIGATÓRIO: CNH CATEGORIA C.\n"
        "9243862 - MOTORISTA DE CAMINHÃO - OBRIGATÓRIO: EXPERIÊNCIA. "
        "ATUAR EM ROTAS DE MÉDIA E LONGA DISTÂNCIA. TRABALHAR NO BAIRRO MONTE BÉRICO.\n"
        "9337258 - OPERADOR DE PROCESSO DE PRODUÇÃO - TRABALHAR EM FRIGORÍFICO. "
        "TRABALHAR NO BAIRRO ANA RECH.\n"
        "9346531 - OPERADOR DE PROCESSO DE PRODUÇÃO - VAGA EXCLUSIVA PCD: "
        "TRABALHAR EM FRIGORÍFICO. TRABALHAR NO BAIRRO ANA RECH.\n"
        "9374653 - VENDEDOR DE COMÉRCIO VAREJISTA - OBRIGATÓRIO: EXPERIÊNCIA. "
        "FACILIDADE PARA TRABALHAR EM EQUIPE E DISPOSIÇÃO PARA ATENDIMENTO AO PÚBLICO. "
        "TRABALHAR NO BAIRRO CENTRO.\n"
        # Simula uma repetição no texto extraído; o código deve gerar apenas um registro.
        "9349451 - MOTORISTA ENTREGADOR - TRABALHAR EM FARROUPILHA.\n"
    )

    records = extract_panel_vacancy_records(
        text,
        "Caxias do Sul",
        "RS",
        "https://gcpstorage.caxias.rs.gov.br/documents/2026/12/painel.pdf",
        source_publication_date="2026-12-14",
    )
    by_code = {record["code"]: record for record in records}

    assert set(by_code) == {
        "9323865",
        "9266144",
        "9349451",
        "9243862",
        "9337258",
        "9346531",
        "9374653",
    }
    assert len(records) == 7

    expected_other_cities = {
        "9323865": "GARIBALDI",
        "9266144": "FLORES DA CUNHA",
        "9349451": "FARROUPILHA",
    }
    for code, city in expected_other_cities.items():
        record = by_code[code]
        assert record["municipality_status"] == "other_location_named"
        assert record["other_municipality_named"] == city
        assert record["decision"] == "review"

    # Expressões profissionais e bairros não podem virar outros municípios.
    for code in ("9243862", "9337258", "9346531", "9374653"):
        record = by_code[code]
        assert record["municipality_status"] == "confirmed_for_municipality"
        assert record["other_municipality_named"] is None
        assert record["location_inherited_from_panel_header"] is True
        assert record["decision"] == "review"
        assert record["application_url"] is None
