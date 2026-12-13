from datetime import date
from types import SimpleNamespace

import pytest

from app.facebook_group_previews import FacebookGroupPostPreview
from app.municipality_pilot import (
    build_pilot_official_query,
    build_pilot_social_group_query,
    build_pilot_vacancy_query,
    MAX_QUERIES_PER_MUNICIPALITY,
    PILOT_MAX_CALLS,
    PILOT_MUNICIPALITY_CODES,
    collect_group_post_previews,
    search_municipality_pilot,
    select_group_post_context,
    select_relevant_group_urls,
)
from app.search_engine import SearchResult


def make_result(url, title="Vagas", snippet="Oportunidades de emprego"):
    return SearchResult(
        title=title,
        url=url,
        snippet=snippet,
        provider="tavily",
    )


def make_group_match(url, snippet, title="Grupo de empregos"):
    result = make_result(url, title=title, snippet=snippet)
    return SimpleNamespace(category="social:facebook", result=result)


def recent_group_snippet(city="Caxias do Sul", state="RS", author="RH Serra"):
    return (
        f"### {author} · {date.today().isoformat()}T10:00:00+00:00\n"
        f"VAGAS ABERTAS! Estamos contratando auxiliar em {city}/{state}. "
        "Envie seu currículo e participe do processo seletivo."
    )


@pytest.mark.parametrize("city,state", [
    ("Caxias do Sul", "RS"),
    ("São Paulo", "SP"),
    ("Rio Branco", "AC"),
    ("Brasília", "DF"),
])
def test_pilot_queries_include_exact_municipality_and_state(city, state):
    queries = (
        build_pilot_vacancy_query(city, state),
        build_pilot_social_group_query(city, state),
        build_pilot_official_query(city, state),
    )
    assert all(f'"{city}"' in query for query in queries)
    assert all(f'"{state}"' in query for query in queries)
    assert all(len(query) <= 300 for query in queries)


def test_vacancy_query_focuses_on_individual_jobs_and_career_pages():
    query = build_pilot_vacancy_query("Caxias do Sul", "RS")
    assert '"vaga de emprego"' in query
    assert '"processo seletivo"' in query
    assert '"trabalhe conosco"' in query
    assert "-site:facebook.com" in query


def test_social_query_is_limited_to_public_group_pages():
    query = build_pilot_social_group_query("Caxias do Sul", "RS")
    assert "site:facebook.com/groups/" in query
    assert '"Caxias do Sul"' in query
    assert '"RS"' in query


def test_official_query_includes_sine_and_local_employment_services():
    query = build_pilot_official_query("Caxias do Sul", "RS")
    assert "SINE" in query
    assert "FGTAS" in query
    assert '"secretaria do trabalho"' in query


def test_collect_group_previews_preserves_unverified_permalink_status():
    match = make_group_match(
        "https://www.facebook.com/groups/123456",
        recent_group_snippet(),
    )
    previews = collect_group_post_previews([match], "Caxias do Sul", "RS")
    assert len(previews) == 1
    assert previews[0]["quality"]["classification"] == "possible_recent_needs_permalink"
    assert previews[0]["quality"]["strictly_confirmed"] is False


def test_group_selection_requires_local_recent_preview_not_group_title():
    wrong_city = make_group_match(
        "https://www.facebook.com/groups/111111",
        recent_group_snippet("São Bento do Sul", "SC"),
        title="Vagas Caxias do Sul RS",
    )
    right_city = make_group_match(
        "https://www.facebook.com/groups/222222",
        recent_group_snippet("Caxias do Sul", "RS"),
        title="Grupo regional de empregos",
    )
    selected = select_relevant_group_urls(
        [wrong_city, right_city],
        "Caxias do Sul",
        "RS",
    )
    assert selected == ["https://www.facebook.com/groups/222222"]


def test_group_selection_rejects_group_without_local_post():
    only_unrelated = make_group_match(
        "https://www.facebook.com/groups/111111",
        recent_group_snippet("São Bento do Sul", "SC"),
        title="Grupo Caxias do Sul RS",
    )
    assert select_relevant_group_urls(
        [only_unrelated], "Caxias do Sul", "RS"
    ) == []


def test_context_selection_prefers_recent_preview_over_unknown_date():
    group_url = "https://www.facebook.com/groups/123456"
    unknown = FacebookGroupPostPreview(
        author="Autor sem data",
        published_at="",
        text="Vaga auxiliar em Caxias do Sul RS; envie currículo.",
    )
    recent = FacebookGroupPostPreview(
        author="RH Serra",
        published_at=date.today().isoformat(),
        text="Vaga operador em Caxias do Sul RS; envie currículo.",
    )
    records = [
        {
            "group_url": group_url,
            "preview": unknown,
            "quality": {
                "vacancy_signals": True,
                "location_status": "consistent",
                "date_status": "unknown",
                "publication_date": None,
            },
        },
        {
            "group_url": group_url,
            "preview": recent,
            "quality": {
                "vacancy_signals": True,
                "location_status": "consistent",
                "date_status": "recent",
                "publication_date": date.today().isoformat(),
            },
        },
    ]
    context = select_group_post_context(records, group_url)
    assert context == {"author": "RH Serra", "text": recent.text}
    assert "published_at" not in context


class FakeSearchEngine:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def search(self, query, limit=10):
        self.calls.append((query, limit))
        return self.responses.pop(0)


def test_municipality_plan_uses_third_call_for_permalink_when_local_preview_exists():
    city = "Caxias do Sul"
    state = "RS"
    group_url = "https://www.facebook.com/groups/123456"
    group = make_group_match(group_url, recent_group_snippet(city, state, "RH Serra"))
    permalink = make_result(
        "https://www.facebook.com/groups/123456/posts/987654",
        title="Publicação de RH Serra — vaga auxiliar",
        snippet="Estamos contratando auxiliar em Caxias do Sul RS. Envie seu currículo.",
    )
    engine = FakeSearchEngine([[], [group.result], [permalink]])

    report = search_municipality_pilot(
        engine,
        SimpleNamespace(name=city, state=state),
    )

    assert len(engine.calls) == 3
    assert engine.calls[2][1] == 10
    assert len(report.queries) == 3
    assert report.third_query_kind == "facebook_permalink"
    assert report.selected_group_url == group_url
    assert len(report.group_preview_records) == 1
    assert len(report.matches) == 2
    assert report.matches[-1].category == "social:facebook_post"
    assert report.matches[-1].context_match is True


def test_municipality_plan_uses_third_call_for_official_sources_without_local_preview():
    city = "Caxias do Sul"
    state = "RS"
    unrelated_group = make_group_match(
        "https://www.facebook.com/groups/123456",
        recent_group_snippet("São Bento do Sul", "SC"),
    )
    official_result = make_result(
        "https://www.gov.br/trabalho-e-emprego",
        title="SINE e oportunidades de emprego em Caxias do Sul RS",
        snippet="Serviço público de emprego; consulte as vagas disponíveis.",
    )
    engine = FakeSearchEngine([[], [unrelated_group.result], [official_result]])

    report = search_municipality_pilot(
        engine,
        SimpleNamespace(name=city, state=state),
    )

    assert len(engine.calls) == 3
    assert report.third_query_kind == "official_sources"
    assert report.selected_group_url is None
    assert report.queries[-1] == build_pilot_official_query(city, state)
    assert report.matches[-1].category == "official_sources:RS"


def test_every_municipality_is_limited_to_three_queries():
    engine = FakeSearchEngine([[], [], []])
    report = search_municipality_pilot(
        engine,
        SimpleNamespace(name="Recife", state="PE"),
    )
    assert len(report.queries) <= 3
    assert len(engine.calls) <= 3


@pytest.mark.parametrize("bad_city,bad_state", [
    ("", "RS"),
    ("Caxias do Sul", "ABC"),
    (None, "RS"),
])
def test_query_builders_reject_invalid_municipality(bad_city, bad_state):
    with pytest.raises(ValueError):
        build_pilot_vacancy_query(bad_city, bad_state)


def test_global_budget_matches_five_municipalities_times_three_queries():
    assert len(PILOT_MUNICIPALITY_CODES) == 5
    assert MAX_QUERIES_PER_MUNICIPALITY == 3
    assert PILOT_MAX_CALLS == 15
    assert PILOT_MAX_CALLS == len(PILOT_MUNICIPALITY_CODES) * MAX_QUERIES_PER_MUNICIPALITY
