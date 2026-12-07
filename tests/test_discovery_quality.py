from datetime import date
from app.discovery_quality import assess_discovery

TODAY = date(2026, 12, 2)

def q(title, url, snippet, city="Recife", uf="PE"):
    return assess_discovery({"title": title, "url": url, "snippet": snippet},
                            municipality_name=city, state=uf, today=TODAY)

def test_news_month_hint_without_inventing_day_and_old_month_is_stale():
    result = q("Agência FGTAS/Sine de Caxias do Sul tem 162 vagas; saiba como se candidatar",
               "https://gauchazh.clicrbs.com.br/pioneiro/geral/noticia/2026/01/teste",
               "O Sine de Caxias do Sul tinha vagas.", "Caxias do Sul", "RS")
    assert result["result_type"] == "news"
    assert result["location_status"] == "consistent"
    assert result["publication_date"] is None
    assert result["publication_date_precision"] == "month"
    assert result["publication_month"] == {"year": 2026, "month": 1}
    assert result["date_status"] == "stale"
    assert "date_older_than_threshold" in result["flags"]

def test_month_hint_near_cutoff_stays_unknown_not_falsely_recent():
    result = q("Notícia de vagas", "https://example.com/noticia/2026/11/teste", "Vagas em Recife.")
    assert result["publication_date"] is None
    assert result["publication_month"] == {"year": 2026, "month": 11}
    assert result["date_status"] == "unknown"

def test_national_gov_portal_is_not_mismatch_for_sp():
    result = q("Buscar Emprego no Sistema Nacional de Emprego (Sine)",
               "https://www.gov.br/pt-br/servicos/buscar-emprego-no-sistema-nacional-de-emprego-sine",
               "Cidadãos podem buscar vagas no seu município.", "São Paulo", "SP")
    assert result["result_type"] == "institutional_portal"
    assert result["geographic_scope"] == "national"
    assert result["location_status"] == "not_confirmed"
    assert "source_scope_national" in result["flags"]

def test_sedepe_is_official_pe_state_source():
    result = q("Vaga de Emprego - Sedepe", "https://www.sedepe.pe.gov.br/vaga-de-emprego",
               "Vagas das Agências de Trabalho de todo o estado de Pernambuco.")
    assert result["result_type"] == "institutional_portal"
    assert result["geographic_scope"] == "state"
    assert result["location_status"] == "state_scope_only"
    assert "only_state_confirmed_municipality_not_confirmed" in result["flags"]

def test_third_party_hpg_page_is_generic_not_official_portal():
    result = q("SINE Empregos 2025: Vagas Abertas - HPG", "https://hpg.com.br/?p=38395",
               "O Sistema Nacional de Emprego oferece vagas em todo o Brasil.", "São Paulo", "SP")
    assert result["result_type"] == "generic_page"

def test_caxias_group_does_not_false_flag_random_uf_mentions():
    result = q("vagas de trabalho em caxias do sul e região",
               "https://www.facebook.com/groups/1543369609225240",
               "VAGA: AÇOUGUEIRO(A). Oportunidade em Caxias do Sul, RS, Brazil.",
               "Caxias do Sul", "RS")
    assert result["result_type"] == "job_group"
    assert result["location_status"] == "consistent"

def test_group_location_uses_group_title_not_posts_from_other_cities():
    result = q("Vagas de emprego SP", "https://facebook.com/groups/622892869698501",
               "Post: vaga no Shopping Villa Lobos. Outra oportunidade em Minas Gerais. Vaga em Cumbica.",
               "São Paulo", "SP")
    assert result["result_type"] == "job_group"
    assert result["location_status"] == "state_scope_only"
    assert "multiple_locations_detected" not in result["flags"]

def test_group_without_target_location_is_not_confirmed_not_mixed():
    result = q("Oportunidades de emprego", "https://facebook.com/groups/123456",
               "Publicações sobre vagas em Caxias do Sul, RS e Campinas, SP.",
               "Recife", "PE")
    assert result["result_type"] == "job_group"
    assert result["location_status"] == "not_confirmed"

def test_statewide_group_title_is_not_municipality_confirmation():
    result = q("Vagas de emprego SP", "https://facebook.com/groups/622892869698501",
               "Vaga no Shopping Villa Lobos, São Paulo. Outra oportunidade em Minas Gerais.",
               "São Paulo", "SP")
    assert result["location_status"] == "state_scope_only"

def test_local_post_at_other_city_and_uf_is_mismatch():
    result = q("Tenda Atacado contratando", "https://facebook.com/empresa/posts/123",
               "📍 Av. Guerino Lubiani, Piracicaba - SP.")
    assert result["result_type"] == "individual_vacancy"
    assert result["location_status"] == "mismatch"

def test_same_state_without_target_municipality_is_not_local_confirmation():
    result = q(
        "Contratando vendedor",
        "https://empresa.example/vagas/porto-alegre",
        "Vaga para vendedor em Porto Alegre/RS.",
        "Caxias do Sul",
        "RS",
    )
    assert result["location_status"] == "state_scope_only"


def test_facebook_group_url_is_not_individual_post():
    result = q("Vagas em Caxias do Sul", "https://facebook.com/groups/vagas.caxias",
               "Grupo de vagas e oportunidades.", "Caxias do Sul", "RS")
    assert result["result_type"] == "job_group"

def test_facebook_post_url_is_individual_vacancy():
    result = q("Contratando auxiliar", "https://facebook.com/groups/x/posts/123",
               "Envie seu currículo para a vaga.")
    assert result["result_type"] == "individual_vacancy"

def test_facebook_sine_post_is_not_misclassified_as_statewide_news():
    result = q(
        "SINE divulga 120 vagas no estado do Rio Grande do Sul",
        "https://facebook.com/groups/x/posts/123",
        "Estamos contratando auxiliar. Vaga para Caxias do Sul, RS. "
        "Envie seu currículo.",
        "Caxias do Sul",
        "RS",
    )
    assert result["result_type"] == "individual_vacancy"
    assert result["location_status"] == "consistent"
    assert result["decision"] == "review"

def test_facebook_sine_post_without_individual_vacancy_signals_stays_social():
    result = q(
        "SINE oferece 120 vagas no estado do Rio Grande do Sul",
        "https://facebook.com/groups/x/posts/124",
        "Informações gerais sobre oportunidades divulgadas no estado.",
        "Caxias do Sul",
        "RS",
    )
    assert result["result_type"] == "social_post"
    assert result["decision"] == "review"
    

def test_indeed_landing_page_is_national_aggregator_not_recife_vacancy():
    result = q("Busca grátis de vagas de emprego | Indeed", "https://www.indeed.com/",
               "Vagas em Recife, PE, São Paulo, SP e Caruaru, PE.")
    assert result["result_type"] == "generic_page"
    assert result["geographic_scope"] == "national"
    assert result["location_status"] == "not_confirmed"
    assert "source_scope_national" in result["flags"]

def test_iso_date_is_extracted_and_old_post_flagged():
    result = q("Vaga de emprego em Piracicaba", "https://facebook.com/groups/x/posts/1",
               "Posted: 2025-05-27T12:21:22+00:00 Contratando auxiliar. 📍 Piracicaba/SP")
    assert result["publication_date"] == "2025-05-27"
    assert result["date_status"] == "stale"
    assert result["location_status"] == "mismatch"

def test_recent_iso_date_remains_review():
    result = q("Vaga em São Paulo", "https://facebook.com/groups/x/posts/2",
               "Posted: 2026-12-02T02:31:58+00:00 Contratando vendedor.",
               "São Paulo", "SP")
    assert result["publication_date"] == "2026-12-02"
    assert result["date_status"] == "recent"
    assert result["decision"] == "review"

def test_numeric_date_is_extracted():
    result = q("Vagas", "https://example.com/vagas", "Publicado em 27/11/2026.")
    assert result["publication_date"] == "2026-11-27"

def test_last_seen_never_used_as_publication_date():
    result = assess_discovery({"title":"Vagas", "url":"https://example.com/vagas",
                               "snippet":"Consulte oportunidades.",
                               "last_seen_at":"2026-12-02T00:00:00Z"},
                              municipality_name="Recife", state="PE", today=TODAY)
    assert result["publication_date"] is None
    assert result["date_status"] == "unknown"

def test_all_results_stay_in_review():
    result = q("Vaga em Recife", "https://example.com/vaga", "Contratando para Recife, PE.")
    assert result["decision"] == "review"


def extraction_discovery(title, url, snippet, *, category="job_search", city="Caxias do Sul", uf="RS"):
    from app.discovery_quality import assess_extraction_eligibility

    return assess_extraction_eligibility({
        "category": category,
        "municipality_name": city,
        "state": uf,
        "normalized_url": url,
        "result": {"title": title, "url": url, "snippet": snippet},
    }, today=TODAY)



def test_extraction_gate_blocks_unverified_municipality_discovery():
    result = extraction_discovery(
        "Contratando auxiliar administrativo",
        "https://empresa.example/vagas/123",
        "Vaga para auxiliar administrativo em Caxias do Sul, RS.",
        category="unverified:municipality:RS",
    )
    assert result["eligible"] is False
    assert result["assessment"] is None
    assert "localidade da descoberta não foi confirmada" in result["reasons"][0]



def test_extraction_gate_allows_recent_individual_https_vacancy():
    result = extraction_discovery(
        "Contratando Auxiliar administrativo",
        "https://empresa.example/vagas/123",
        "Vaga para auxiliar administrativo em Caxias do Sul, RS. Envie seu currículo.",
    )
    assert result["eligible"] is True
    assert result["assessment"]["result_type"] == "individual_vacancy"


def test_extraction_gate_blocks_news_and_generic_aggregator_pages():
    news = extraction_discovery(
        "Notícia: mais de 300 vagas de emprego no estado",
        "https://news.example/noticia/vagas",
        "Reportagem sobre oportunidades divulgadas por agências.",
    )
    generic = extraction_discovery(
        "Busca grátis de vagas de emprego | Indeed",
        "https://www.indeed.com/",
        "Consulte vagas em várias cidades do Brasil.",
    )
    assert news["eligible"] is False
    assert generic["eligible"] is False
    assert any("news" in reason for reason in news["reasons"])
    assert any("generic_page" in reason for reason in generic["reasons"])


def test_extraction_gate_blocks_social_platform_even_for_a_single_post():
    result = extraction_discovery(
        "Contratando auxiliar administrativo",
        "https://www.facebook.com/groups/x/posts/123",
        "Vaga para auxiliar em Caxias do Sul, RS.",
    )
    assert result["eligible"] is False
    assert "redes sociais" in result["reasons"][0]


def test_extraction_gate_blocks_wrong_or_mixed_location():
    wrong = extraction_discovery(
        "Contratando vendedor",
        "https://empresa.example/vagas/123",
        "Vaga para vendedor em Piracicaba/SP.",
    )
    mixed = extraction_discovery(
        "Contratando vendedor",
        "https://empresa.example/vagas/124",
        "Vaga em Caxias do Sul/RS e Piracicaba/SP.",
    )
    assert wrong["eligible"] is False
    assert mixed["eligible"] is False


def test_extraction_gate_blocks_statewide_page_without_target_municipality():
    result = extraction_discovery(
        "Contratando vendedor",
        "https://www.sedepe.pe.gov.br/vaga-de-emprego",
        "Vagas das Agências de Trabalho de todo o estado de Pernambuco.",
        city="Recife",
        uf="PE",
    )
    assert result["eligible"] is False
    assert result["assessment"]["geographic_scope"] == "state"
    assert result["assessment"]["location_status"] == "state_scope_only"
    assert any("state_scope_only" in reason for reason in result["reasons"])


def test_extraction_gate_blocks_stale_and_future_publication_dates():
    stale = extraction_discovery(
        "Contratando auxiliar",
        "https://empresa.example/vagas/old",
        "Vaga em Caxias do Sul/RS. Publicado em 10/01/2025.",
    )
    future = extraction_discovery(
        "Contratando auxiliar",
        "https://empresa.example/vagas/future",
        "Vaga em Caxias do Sul/RS. Publicado em 10/01/2027.",
    )
    assert stale["eligible"] is False
    assert future["eligible"] is False


def test_extraction_gate_allows_unknown_location_and_date_for_page_level_review():
    result = extraction_discovery(
        "Contratando auxiliar administrativo",
        "https://empresa.example/vagas/sem-local",
        "Envie seu currículo. Requisitos: ensino médio completo.",
    )
    assert result["eligible"] is True
    assert result["assessment"]["location_status"] == "not_confirmed"
    assert result["assessment"]["date_status"] == "unknown"


def test_extraction_gate_blocks_non_https_urls():
    result = extraction_discovery(
        "Contratando auxiliar",
        "http://empresa.example/vagas/123",
        "Vaga em Caxias do Sul/RS.",
    )
    assert result["eligible"] is False
    assert "HTTPS" in result["reasons"][0]


def test_real_sine_news_in_es_is_classified_as_statewide_news_for_ap():
    result = extraction_discovery(
        "Sines contratam para 1.732 vagas de emprego no Espírito Santo",
        "https://www.agazeta.com.br/empregos/sines-contratam-para-1732-vagas-de-emprego-no-espirito-santo-0521",
        "Oportunidades divulgadas pelos Sines do Espírito Santo.",
        city="Pedra Branca do Amapari",
        uf="AP",
    )
    assert result["eligible"] is False
    assert result["assessment"]["result_type"] == "news"
    assert result["assessment"]["geographic_scope"] == "state"
    assert result["assessment"]["location_status"] == "mismatch"


def test_real_sine_news_in_es_is_classified_as_statewide_news_for_ba():
    result = extraction_discovery(
        "Sines abrem 1.541 vagas de emprego e estágio no ES",
        "https://www.agazeta.com.br/concursos-e-empregos/empregos/sines-abrem-1541-vagas-de-emprego-e-estagio-no-es-1221",
        "Vagas disponíveis nas agências do Sine da Serra, no Espírito Santo.",
        city="Conceição do Jacuípe",
        uf="BA",
    )
    assert result["eligible"] is False
    assert result["assessment"]["result_type"] == "news"
    assert result["assessment"]["geographic_scope"] == "state"
    assert result["assessment"]["location_status"] == "mismatch"


def test_real_bne_city_search_page_is_listing_not_individual_vacancy():
    result = extraction_discovery(
        "Vagas de emprego em Serra do Navio - AP",
        "https://www.bne.com.br/vagas-de-emprego-em-serra-do-navio-ap",
        "Confira vagas de emprego em Serra do Navio e outras cidades.",
        city="Serra do Navio",
        uf="AP",
    )
    assert result["eligible"] is False
    assert result["assessment"]["result_type"] == "job_listing"


def test_real_empregos_com_br_city_listing_is_not_individual_vacancy():
    result = extraction_discovery(
        "152 vagas de emprego no Empregos.com.br em Coração de Maria, BA",
        "https://empregos.com.br/vagas/oportunidades-em-coracao-de-maria-ba",
        "Encontre oportunidades de emprego em Coração de Maria.",
        city="Coração de Maria",
        uf="BA",
    )
    assert result["eligible"] is False
    assert result["assessment"]["result_type"] == "job_listing"


def test_real_infojobs_search_url_is_not_individual_vacancy():
    result = extraction_discovery(
        "Vagas de gerente de relacionamento PJ em Governador Mangabeira",
        "https://www.infojobs.com.br/vagas-de-gerente-relacionamento-pj-em-governador-mangabeira,-ba.aspx",
        "Confira oportunidades em várias cidades e candidate-se.",
        city="Governador Mangabeira",
        uf="BA",
    )
    assert result["eligible"] is False
    assert result["assessment"]["result_type"] == "job_listing"


def test_bne_individual_vacancy_page_remains_eligible():
    result = extraction_discovery(
        "Contratando vendedor",
        "https://www.bne.com.br/vaga-de-emprego/123456",
        "Vaga para vendedor em Serra do Navio, AP. Envie seu currículo.",
        city="Serra do Navio",
        uf="AP",
    )
    assert result["eligible"] is True
    assert result["assessment"]["result_type"] == "individual_vacancy"
