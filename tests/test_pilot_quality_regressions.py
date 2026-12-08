from datetime import date
from types import SimpleNamespace

from app.discovery_quality import (
    assess_discovery,
    result_matches_municipality,
)
from app.municipality_pilot import (
    classify_pilot_result,
    complementary_group_query_limit,
    pilot_stale_after_days,
    select_group_post_context,
)


def test_social_vacancy_with_city_but_without_state_is_not_confirmed():
    item = {
        "title": "Café Vovó Pureza: vaga para supervisor de vendas",
        "url": (
            "https://www.facebook.com/cafevovopureza/"
            "posts/1030157762444392"
        ),
        "snippet": (
            "Estamos contratando. Vaga para Supervisor de vendas. "
            "Vaga: Rio Branco. Enviar currículo para vagas@example.com."
        ),
    }
    assessment = assess_discovery(
        item,
        municipality_name="Rio Branco",
        state="AC",
    )
    assert assessment["result_type"] == "individual_vacancy"
    assert assessment["location_status"] == "city_without_state"
    assert "municipality_name_found_state_not_confirmed" in assessment["flags"]
    assert not result_matches_municipality(item, "Rio Branco", "AC")


def test_facebook_group_with_job_ads_is_flagged_for_review_only():
    item = {
        "title": "Vagas de Emprego - Caxias do Sul e Região",
        "url": "https://www.facebook.com/groups/113259317531571",
        "snippet": (
            "Estamos contratando pintor industrial. "
            "Caxias do Sul - RS. Envie seu currículo pelo WhatsApp."
        ),
    }
    assessment = assess_discovery(
        item,
        municipality_name="Caxias do Sul",
        state="RS",
    )
    assert assessment["result_type"] == "job_group"
    assert "group_may_contain_individual_vacancy_posts" in assessment["flags"]
    assert not result_matches_municipality(item, "Caxias do Sul", "RS")


def test_generic_facebook_group_does_not_receive_job_post_flag():
    item = {
        "title": "Grupo de moradores de Caxias do Sul",
        "url": "https://www.facebook.com/groups/123456789",
        "snippet": "Conversas e notícias da comunidade local.",
    }
    assessment = assess_discovery(
        item,
        municipality_name="Caxias do Sul",
        state="RS",
    )
    assert assessment["result_type"] == "job_group"
    assert "group_may_contain_individual_vacancy_posts" not in assessment["flags"]


def _quality(date_status):
    return {
        "result_type": "individual_vacancy",
        "location_status": "consistent",
        "date_status": date_status,
    }


def _valid_local_vacancy():
    return {
        "title": "Estamos contratando auxiliar",
        "url": "https://www.facebook.com/groups/123/posts/456",
        "snippet": (
            "Vaga para auxiliar em Caxias do Sul, RS. "
            "Envie seu currículo."
        ),
    }


def test_pilot_counts_recent_local_vacancy_as_current():
    status, classification = classify_pilot_result(
        _valid_local_vacancy(), _quality("recent"), "Caxias do Sul", "RS"
    )
    assert classification == "current"
    assert "VAGA RECENTE" in status


def test_pilot_keeps_unknown_date_for_review_but_not_as_current():
    status, classification = classify_pilot_result(
        _valid_local_vacancy(), _quality("unknown"), "Caxias do Sul", "RS"
    )
    assert classification == "date_unknown"
    assert "DATA NÃO COMPROVADA" in status


def test_pilot_does_not_count_stale_vacancy_as_current():
    status, classification = classify_pilot_result(
        _valid_local_vacancy(), _quality("stale"), "Caxias do Sul", "RS"
    )
    assert classification == "stale"
    assert "DATA ANTIGA" in status


def test_pilot_does_not_count_future_date_as_current():
    status, classification = classify_pilot_result(
        _valid_local_vacancy(),
        _quality("invalid_future"),
        "Caxias do Sul",
        "RS",
    )
    assert classification == "future"
    assert "FUTURA INVÁLIDA" in status


def test_pilot_does_not_confirm_wrong_municipality():
    item = {
        "title": "Estamos contratando vendedor",
        "url": "https://empresa.example/vagas/123",
        "snippet": "Vaga para vendedor em Piracicaba, SP.",
    }
    status, classification = classify_pilot_result(
        item, _quality("recent"), "Caxias do Sul", "RS"
    )
    assert classification == "unverified"
    assert status == "NÃO CONFIRMADA COMO VAGA MUNICIPAL"


def test_social_sources_use_shorter_freshness_window():
    assert pilot_stale_after_days("social:facebook_post") == 14
    assert pilot_stale_after_days("social:facebook") == 14


def test_non_social_sources_keep_existing_freshness_window():
    assert pilot_stale_after_days("municipality:RS") == 45
    assert pilot_stale_after_days("company:careers") == 45


def test_social_post_older_than_fourteen_days_is_stale():
    item = {
        "title": "Vaga para auxiliar logístico em Caxias do Sul RS",
        "url": "https://www.facebook.com/groups/123/posts/456",
        "snippet": (
            "Publicado em 27/10/2026. Estamos contratando. "
            "Caxias do Sul RS. Envie seu currículo pelo WhatsApp."
        ),
    }
    assessment = assess_discovery(
        item,
        municipality_name="Caxias do Sul",
        state="RS",
        today=date(2026, 12, 7),
        stale_after_days=pilot_stale_after_days("social:facebook_post"),
    )
    assert assessment["result_type"] == "individual_vacancy"
    assert assessment["location_status"] == "consistent"
    assert assessment["date_status"] == "stale"


def test_recent_social_post_within_fourteen_days_remains_recent():
    item = {
        "title": "Vaga para auxiliar logístico em Caxias do Sul RS",
        "url": "https://www.facebook.com/groups/123/posts/456",
        "snippet": (
            "Publicado em 01/12/2026. Estamos contratando. "
            "Caxias do Sul RS. Envie seu currículo pelo WhatsApp."
        ),
    }
    assessment = assess_discovery(
        item,
        municipality_name="Caxias do Sul",
        state="RS",
        today=date(2026, 12, 7),
        stale_after_days=pilot_stale_after_days("social:facebook_post"),
    )
    assert assessment["date_status"] == "recent"


def test_selected_preview_context_contains_no_publication_date():
    preview = SimpleNamespace(
        author="Gabriela Nery",
        published_at="2026-12-04",
        text="Vaga para Motorista CNH categoria B em Caxias do Sul RS",
    )
    records = [{
        "group_url": "https://www.facebook.com/groups/123456",
        "preview": preview,
        "quality": {
            "vacancy_signals": True,
            "location_status": "consistent",
            "date_status": "recent",
            "candidate_for_manual_review": True,
        },
    }]
    context = select_group_post_context(
        records, "https://www.facebook.com/groups/123456"
    )
    assert context == {
        "author": "Gabriela Nery",
        "text": "Vaga para Motorista CNH categoria B em Caxias do Sul RS",
    }
    assert "published_at" not in context


def test_old_or_future_preview_is_not_used_for_permalink_search_context():
    old_preview = SimpleNamespace(
        author="Autora antiga",
        published_at="2026-10-01",
        text="Vaga para motorista em Caxias do Sul RS",
    )
    future_preview = SimpleNamespace(
        author="Autora futura",
        published_at="2027-01-01",
        text="Vaga para motorista em Caxias do Sul RS",
    )
    records = [
        {
            "group_url": "https://www.facebook.com/groups/123456",
            "preview": old_preview,
            "quality": {
                "vacancy_signals": True,
                "location_status": "consistent",
                "date_status": "stale",
            },
        },
        {
            "group_url": "https://www.facebook.com/groups/123456",
            "preview": future_preview,
            "quality": {
                "vacancy_signals": True,
                "location_status": "consistent",
                "date_status": "invalid_future",
            },
        },
    ]
    assert select_group_post_context(
        records, "https://www.facebook.com/groups/123456"
    ) is None


def test_permalink_without_its_own_date_remains_date_unknown():
    preview_context = {
        "author": "Gabriela Nery",
        "text": "Vaga para Motorista CNH categoria B em Caxias do Sul RS",
    }
    permalink_payload = {
        "title": "Publicação de Gabriela Nery — vaga Motorista",
        "url": "https://www.facebook.com/groups/123456/posts/987654",
        "snippet": (
            "Estamos contratando motorista com CNH categoria B. "
            "Caxias do Sul RS. Envie seu currículo."
        ),
    }
    # O contexto da prévia não entra no payload entregue ao avaliador.
    assert "published_at" not in preview_context
    assessment = assess_discovery(
        permalink_payload,
        municipality_name="Caxias do Sul",
        state="RS",
        today=date(2026, 12, 8),
        stale_after_days=14,
    )
    assert assessment["location_status"] == "consistent"
    assert assessment["date_status"] == "unknown"


def test_group_with_preview_requires_context_before_complementary_query():
    records = [{
        "group_url": "https://www.facebook.com/groups/123456",
        "quality": {"vacancy_signals": True},
    }]
    group_url = "https://www.facebook.com/groups/123456"
    assert complementary_group_query_limit(records, group_url, None) == 0
    assert complementary_group_query_limit(
        records, group_url, {"author": "Ana", "text": "Vaga soldador"}
    ) == 1


def test_group_without_vacancy_preview_can_keep_one_generic_query():
    assert complementary_group_query_limit(
        [], "https://www.facebook.com/groups/123456", None
    ) == 1
