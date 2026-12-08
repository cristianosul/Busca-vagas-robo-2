from datetime import date
from types import SimpleNamespace

from app.facebook_group_previews import (
    assess_facebook_group_post_preview,
    extract_facebook_group_post_previews,
)


def group_result(snippet):
    return SimpleNamespace(
        title="Grupo de emprego em Caxias do Sul",
        url="https://www.facebook.com/groups/295820214176774",
        snippet=snippet,
    )


def test_extracts_each_post_from_group_snippet_separately():
    result = group_result(
        "## Posts\n"
        "### DG Performance Organizacional · 2026-12-07T12:15:15+00:00\n"
        "OPORTUNIDADES DA SEMANA. Caxias do Sul - RS. "
        "Envie seu currículo pelo WhatsApp.\n"
        "### Marcia · 2026-12-06T22:28:08+00:00\n"
        "Vagas abertas no Atacadão. Entrevista presencial em Caxias do Sul/RS.\n"
    )

    previews = extract_facebook_group_post_previews(result)

    assert len(previews) == 2
    assert previews[0].author == "DG Performance Organizacional"
    assert previews[0].published_at.startswith("2026-12-07")
    assert "Caxias do Sul - RS" in previews[0].text
    assert previews[1].author == "Marcia"
    assert previews[1].published_at.startswith("2026-12-06")
    assert "Atacadão" in previews[1].text


def test_ignores_group_snippet_without_individual_post_headers():
    result = group_result(
        "Grupo público de empregos. Há várias oportunidades na região."
    )

    assert extract_facebook_group_post_previews(result) == ()


def test_removes_indexer_metadata_after_post_body():
    result = group_result(
        "### Renata · 2026-12-06T18:03:29+00:00\n"
        "VAGA PARA ATENDENTE CAIXA. Envie currículo pelo WhatsApp.\n"
        "- Author: Renata\n"
        "- Posted: 2026-12-06T18:03:29+00:00\n"
        "- Reactions: 2\n"
    )

    previews = extract_facebook_group_post_previews(result)

    assert len(previews) == 1
    assert "VAGA PARA ATENDENTE" in previews[0].text
    assert "Reactions" not in previews[0].text


def test_skips_header_without_post_text():
    result = group_result(
        "### Autor · 2026-12-06T18:03:29+00:00\n"
        "### Outra pessoa · 2026-12-05T12:00:00+00:00\n"
        "Vaga para auxiliar. Envie currículo pelo WhatsApp."
    )

    previews = extract_facebook_group_post_previews(result)

    assert len(previews) == 1
    assert previews[0].author == "Outra pessoa"


def _preview(text, published="2026-12-06T12:00:00+00:00", author="Autor"):
    result = group_result(
        f"### {author} · {published}\n{text}"
    )
    previews = extract_facebook_group_post_previews(result)
    assert len(previews) == 1
    return previews[0]


def test_assesses_post_in_isolation_with_city_state_and_recent_date():
    preview = _preview(
        "VAGA PARA AUXILIAR. Caxias do Sul - RS. "
        "Envie seu currículo pelo WhatsApp."
    )

    assessment = assess_facebook_group_post_preview(
        preview,
        municipality_name="Caxias do Sul",
        state="RS",
        today=date(2026, 12, 7),
    )

    assert assessment["result_type"] == "group_post_preview"
    assert assessment["vacancy_signals"] is True
    assert assessment["location_status"] == "consistent"
    assert assessment["date_status"] == "recent"
    assert assessment["classification"] == "possible_recent_needs_permalink"
    assert assessment["candidate_for_manual_review"] is True
    assert assessment["strictly_confirmed"] is False
    assert assessment["individual_permalink_available"] is False


def test_post_city_without_state_is_not_a_local_candidate():
    preview = _preview(
        "VAGA PARA AUXILIAR EM CAXIAS DO SUL. "
        "Envie seu currículo pelo WhatsApp."
    )

    assessment = assess_facebook_group_post_preview(
        preview,
        municipality_name="Caxias do Sul",
        state="RS",
        today=date(2026, 12, 7),
    )

    assert assessment["location_status"] == "city_without_state"
    assert assessment["candidate_for_manual_review"] is False


def test_post_with_multiple_ufs_is_not_a_local_candidate():
    preview = _preview(
        "Vagas em Caxias do Sul/RS e Curitiba/PR. "
        "Envie seu currículo pelo WhatsApp."
    )

    assessment = assess_facebook_group_post_preview(
        preview,
        municipality_name="Caxias do Sul",
        state="RS",
        today=date(2026, 12, 7),
    )

    assert assessment["location_status"] == "mixed"
    assert assessment["candidate_for_manual_review"] is False


def test_post_older_than_fourteen_days_is_stale():
    preview = _preview(
        "Vaga para auxiliar em Caxias do Sul/RS. "
        "Envie seu currículo pelo WhatsApp.",
        published="2026-11-20T12:00:00+00:00",
    )

    assessment = assess_facebook_group_post_preview(
        preview,
        municipality_name="Caxias do Sul",
        state="RS",
        today=date(2026, 12, 7),
    )

    assert assessment["date_status"] == "stale"
    assert assessment["classification"] == "stale"
    assert assessment["candidate_for_manual_review"] is False


def test_post_within_fourteen_days_is_recent():
    preview = _preview(
        "Vaga para auxiliar em Caxias do Sul/RS. "
        "Envie seu currículo pelo WhatsApp.",
        published="2026-12-01T12:00:00+00:00",
    )

    assessment = assess_facebook_group_post_preview(
        preview,
        municipality_name="Caxias do Sul",
        state="RS",
        today=date(2026, 12, 7),
    )

    assert assessment["date_status"] == "recent"
    assert assessment["candidate_for_manual_review"] is True


def test_future_post_date_is_invalid():
    preview = _preview(
        "Vaga para auxiliar em Caxias do Sul/RS. "
        "Envie seu currículo pelo WhatsApp.",
        published="2026-12-20T12:00:00+00:00",
    )

    assessment = assess_facebook_group_post_preview(
        preview,
        municipality_name="Caxias do Sul",
        state="RS",
        today=date(2026, 12, 7),
    )

    assert assessment["date_status"] == "invalid_future"
    assert assessment["candidate_for_manual_review"] is False


def test_post_without_application_evidence_is_not_a_vacancy_candidate():
    preview = _preview(
        "Vaga para auxiliar em Caxias do Sul/RS."
    )

    assessment = assess_facebook_group_post_preview(
        preview,
        municipality_name="Caxias do Sul",
        state="RS",
        today=date(2026, 12, 7),
    )

    assert assessment["vacancy_signals"] is False
    assert assessment["classification"] == "not_vacancy"
    assert assessment["candidate_for_manual_review"] is False


def test_post_preview_has_no_individual_url_field():
    preview = _preview(
        "Vaga para auxiliar em Caxias do Sul/RS. "
        "Envie seu currículo pelo WhatsApp."
    )

    assert not hasattr(preview, "url")
    assert not hasattr(preview, "permalink")


def test_pilot_collects_embedded_posts_as_separate_records():
    from types import SimpleNamespace

    from app.municipality_pilot import collect_group_post_previews

    today = date.today().isoformat()
    match = SimpleNamespace(
        category="social:facebook",
        result=group_result(
            f"### Empresa A · {today}T12:00:00+00:00\n"
            "Vaga para auxiliar em Caxias do Sul/RS. Envie currículo pelo WhatsApp.\n"
            f"### Empresa B · {today}T13:00:00+00:00\n"
            "Vaga para vendedor em Curitiba/PR. Envie currículo pelo WhatsApp.\n"
        ),
    )

    records = collect_group_post_previews(
        [match],
        "Caxias do Sul",
        "RS",
    )

    assert len(records) == 2
    assert records[0]["quality"]["location_status"] == "consistent"
    assert records[1]["quality"]["location_status"] == "mismatch"
    assert records[0]["quality"]["strictly_confirmed"] is False
    assert records[0]["group_url"].endswith("295820214176774")


def test_pilot_selects_group_with_recent_local_job_preview():
    from types import SimpleNamespace

    from app.municipality_pilot import select_relevant_group_urls

    today = date.today().isoformat()
    unrelated = SimpleNamespace(
        category="social:facebook",
        result=SimpleNamespace(
            title="Grupo de empregos de Curitiba",
            url="https://www.facebook.com/groups/111111",
            snippet=(
                f"### Empresa · {today}T10:00:00+00:00\n"
                "Vaga para auxiliar em Curitiba/PR. Envie currículo pelo WhatsApp."
            ),
        ),
    )
    relevant = SimpleNamespace(
        category="social:facebook",
        result=SimpleNamespace(
            title="Grupo de emprego em Caxias do Sul",
            url="https://www.facebook.com/groups/222222",
            snippet=(
                f"### Empresa · {today}T11:00:00+00:00\n"
                "Vaga para auxiliar em Caxias do Sul/RS. "
                "Envie currículo pelo WhatsApp."
            ),
        ),
    )

    selected = select_relevant_group_urls(
        [unrelated, relevant],
        "Caxias do Sul",
        "RS",
    )

    assert selected == ["https://www.facebook.com/groups/222222"]
