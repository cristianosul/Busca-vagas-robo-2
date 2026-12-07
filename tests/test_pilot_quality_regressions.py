
from app.discovery_quality import (
    assess_discovery,
    result_matches_municipality,
)
from app.municipality_pilot import classify_pilot_result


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
    assert (
        "municipality_name_found_state_not_confirmed"
        in assessment["flags"]
    )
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
    assert (
        "group_may_contain_individual_vacancy_posts"
        in assessment["flags"]
    )
    assert not result_matches_municipality(
        item, "Caxias do Sul", "RS"
    )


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
    assert (
        "group_may_contain_individual_vacancy_posts"
        not in assessment["flags"]
    )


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
        _valid_local_vacancy(),
        _quality("recent"),
        "Caxias do Sul",
        "RS",
    )

    assert classification == "current"
    assert "VAGA RECENTE" in status


def test_pilot_keeps_unknown_date_for_review_but_not_as_current():
    status, classification = classify_pilot_result(
        _valid_local_vacancy(),
        _quality("unknown"),
        "Caxias do Sul",
        "RS",
    )

    assert classification == "date_unknown"
    assert "DATA NÃO COMPROVADA" in status


def test_pilot_does_not_count_stale_vacancy_as_current():
    status, classification = classify_pilot_result(
        _valid_local_vacancy(),
        _quality("stale"),
        "Caxias do Sul",
        "RS",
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
        item,
        _quality("recent"),
        "Caxias do Sul",
        "RS",
    )

    assert classification == "unverified"
    assert status == "NÃO CONFIRMADA COMO VAGA MUNICIPAL"
