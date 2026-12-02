from datetime import date
from app.discovery_quality import assess_discovery

def test_old_news_flagged_but_kept_in_review():
    q = assess_discovery(
        {"title":"Notícia: SINE oferece vagas","url":"https://news.example/a",
         "snippet":"Reportagem publicada em 10/01/2026."},
        municipality_name="Caxias do Sul", state="RS", today=date(2026,12,2))
    assert q["result_type"] == "news"
    assert q["date_status"] == "stale"
    assert "date_older_than_threshold" in q["flags"]
    assert q["decision"] == "review"

def test_explicit_other_state_flagged():
    q = assess_discovery(
        {"title":"Vaga em Piracicaba/SP","url":"https://facebook.com/groups/vagas/posts/1",
         "snippet":"Contratando em Piracicaba - SP."},
        municipality_name="Recife", state="PE", today=date(2026,12,2))
    assert q["location_status"] == "mismatch"
    assert "possible_wrong_state" in q["flags"]

def test_recent_vacancy_still_requires_review():
    q = assess_discovery(
        {"title":"Estamos contratando vendedor","url":"https://empresa.example/vagas",
         "snippet":"Vagas abertas em Caxias do Sul/RS. Publicado em 01/12/2026."},
        municipality_name="Caxias do Sul", state="RS", today=date(2026,12,2))
    assert q["result_type"] == "individual_vacancy"
    assert q["location_status"] == "consistent"
    assert q["date_status"] == "recent"
    assert q["decision"] == "review"

def test_last_seen_is_not_publication_date():
    q = assess_discovery(
        {"title":"Vagas de emprego","url":"https://example.com/vagas",
         "snippet":"Consulte oportunidades.","last_seen_at":"2026-12-02T00:00:00Z"},
        municipality_name="Recife", state="PE", today=date(2026,12,2))
    assert q["publication_date"] is None
    assert q["date_status"] == "unknown"

def test_facebook_group_not_individual_vacancy():
    q = assess_discovery(
        {"title":"Vagas em Caxias","url":"https://facebook.com/groups/vagas.caxias",
         "snippet":"Grupo de vagas e oportunidades."},
        municipality_name="Caxias do Sul", state="RS", today=date(2026,12,2))
    assert q["result_type"] == "job_group"
    assert q["decision"] == "review"
