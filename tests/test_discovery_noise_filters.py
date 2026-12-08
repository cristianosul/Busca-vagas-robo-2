from app.discovery_quality import assess_discovery


def test_indeed_query_page_is_aggregator_not_individual_vacancy():
    result = assess_discovery(
        {
            "title": "Vagas de emprego em Recife - Indeed",
            "url": "https://br.indeed.com/q-sine-l-recife,-pe-vagas.html",
            "snippet": "Encontre vagas em Recife e região.",
        },
        municipality_name="Recife",
        state="PE",
    )
    assert result["result_type"] == "job_listing"
    assert result["decision"] == "review"


def test_generic_sine_registration_guide_is_not_a_vacancy():
    result = assess_discovery(
        {
            "title": "SINE-AC: como se cadastrar e conseguir emprego no Acre",
            "url": "https://example.com/sine-ac-como-se-cadastrar",
            "snippet": "Resumo rápido. O que é o Sine? Veja endereços e telefones.",
        },
        municipality_name="Rio Branco",
        state="AC",
    )
    assert result["result_type"] == "generic_page"
    assert result["decision"] == "review"


def test_statewide_sine_news_recognizes_decimal_thousand_volume():
    result = assess_discovery(
        {
            "title": "Agências do Sine oferecem 8,7 mil oportunidades no Rio Grande do Sul",
            "url": "https://example.com/noticia/vagas-sine-rs",
            "snippet": "As oportunidades estão disponíveis nas agências do Sine.",
        },
        municipality_name="Caxias do Sul",
        state="RS",
    )
    assert result["result_type"] == "news"
    assert result["geographic_scope"] == "state"
    assert result["location_status"] == "state_scope_only"
    assert result["decision"] == "review"
