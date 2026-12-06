
from app.discovery_quality import (
    assess_discovery,
    result_matches_municipality,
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
