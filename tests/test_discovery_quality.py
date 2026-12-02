from datetime import date
from app.discovery_quality import assess_discovery

TODAY = date(2026, 12, 2)

def test_news_about_caxias_is_not_misclassified_as_wrong_state():
    q = assess_discovery(
        {"title":"Agência FGTAS/Sine de Caxias do Sul tem 162 vagas; saiba como se candidatar",
         "url":"https://gauchazh.clicrbs.com.br/pioneiro/geral/noticia/2026/01/teste",
         "snippet":"O Sine de Caxias do Sul tinha vagas disponíveis."},
        municipality_name="Caxias do Sul", state="RS", today=TODAY)
    assert q["result_type"] == "news"
    assert q["location_status"] == "consistent"
    assert q["publication_date"] is None
    assert q["publication_date_precision"] == "month"
    assert q["publication_month"] == {"year": 2026, "month": 1}
    assert q["date_status"] == "unknown"
    assert q["decision"] == "review"

def test_national_gov_service_is_national_and_not_wrong_state():
    q = assess_discovery(
        {"title":"Buscar Emprego no Sistema Nacional de Emprego (Sine)",
         "url":"https://www.gov.br/pt-br/servicos/buscar-emprego-no-sistema-nacional-de-emprego-sine",
         "snippet":"O cidadão pode buscar vagas no seu município."},
        municipality_name="São Paulo", state="SP", today=TODAY)
    assert q["location_status"] == "not_confirmed"
    assert q["geographic_scope"] == "national"
    assert "source_scope_national" in q["flags"]

def test_sedepe_portal_recife_is_state_scope_and_consistent():
    q = assess_discovery(
        {"title":"Vaga de Emprego - Sedepe",
         "url":"https://www.sedepe.pe.gov.br/vaga-de-emprego",
         "snippet":"Agências de Trabalho de todo o estado de Pernambuco."},
        municipality_name="Recife", state="PE", today=TODAY)
    assert q["location_status"] == "consistent"
    assert q["result_type"] == "institutional_portal"
    assert q["geographic_scope"] == "state"

def test_iso_social_post_date_is_extracted_and_old_date_flagged():
    q = assess_discovery(
        {"title":"Vaga de emprego em Piracicaba",
         "url":"https://facebook.com/groups/x/posts/1",
         "snippet":"Posted: 2025-05-27T12:21:22+00:00 Contratando auxiliar. 📍 Piracicaba/SP"},
        municipality_name="Recife", state="PE", today=TODAY)
    assert q["publication_date"] == "2025-05-27"
    assert q["date_status"] == "stale"
    assert q["result_type"] == "individual_vacancy"
    assert q["location_status"] == "mismatch"

def test_recent_iso_post_still_review():
    q = assess_discovery(
        {"title":"Vaga em São Paulo",
         "url":"https://facebook.com/groups/x/posts/2",
         "snippet":"Posted: 2026-12-02T02:31:58+00:00 Contratando vendedor."},
        municipality_name="São Paulo", state="SP", today=TODAY)
    assert q["publication_date"] == "2026-12-02"
    assert q["date_status"] == "recent"
    assert q["decision"] == "review"

def test_facebook_group_page_is_not_individual_post():
    q = assess_discovery(
        {"title":"Vagas em Caxias do Sul",
         "url":"https://facebook.com/groups/vagas.caxias",
         "snippet":"Grupo de vagas e oportunidades."},
        municipality_name="Caxias do Sul", state="RS", today=TODAY)
    assert q["result_type"] == "job_group"

def test_news_with_thousands_of_jobs_is_news_not_single_vacancy():
    q = assess_discovery(
        {"title":"Mais de 8,7 mil oportunidades estão disponíveis nas agências Sine do RS",
         "url":"https://abcmais.com/brasil/rs/vagas",
         "snippet":"Caxias do Sul tem 315 vagas."},
        municipality_name="Caxias do Sul", state="RS", today=TODAY)
    assert q["result_type"] == "news"
    assert q["location_status"] == "consistent"

def test_group_with_target_and_other_state_is_mixed_not_local_only():
    q = assess_discovery(
        {"title":"Vagas de emprego SP",
         "url":"https://facebook.com/groups/622892869698501",
         "snippet":"Vaga no Shopping Villa Lobos, São Paulo. Outra oportunidade em Minas Gerais."},
        municipality_name="São Paulo", state="SP", today=TODAY)
    assert q["result_type"] == "job_group"
    assert q["location_status"] == "mixed"
    assert "multiple_locations_detected" in q["flags"]

def test_other_city_with_uf_is_mismatch():
    q = assess_discovery(
        {"title":"Tenda Atacado contratando",
         "url":"https://facebook.com/empresa/posts/123",
         "snippet":"📍 Av. Guerino Lubiani, Piracicaba - SP."},
        municipality_name="Recife", state="PE", today=TODAY)
    assert q["location_status"] == "mismatch"

def test_last_seen_is_never_used_as_publication_date():
    q = assess_discovery(
        {"title":"Vagas de emprego","url":"https://example.com/vagas",
         "snippet":"Consulte oportunidades.","last_seen_at":"2026-12-02T00:00:00Z"},
        municipality_name="Recife", state="PE", today=TODAY)
    assert q["publication_date"] is None
    assert q["date_status"] == "unknown"
