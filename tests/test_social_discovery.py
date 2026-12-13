from types import SimpleNamespace

import pytest

from app.search_engine import SearchProviderError
from app.social_discovery import (
    build_facebook_group_posts_query,
    build_facebook_municipality_posts_query,
    facebook_group_identifier,
    is_facebook_group_post_permalink,
    search_facebook_group_posts,
)


class FakeSearchEngine:
    def __init__(self, responses=None):
        self.responses = responses or {}
        self.calls = []

    def search(self, query, limit=10):
        self.calls.append((query, limit))
        response = self.responses.get(query, [])
        if isinstance(response, Exception):
            raise response
        return response


def result(
    url,
    title="Vaga",
    snippet="Contratando auxiliar em Caxias do Sul RS",
):
    return SimpleNamespace(
        url=url,
        title=title,
        snippet=snippet,
        provider="tavily",
    )


def test_facebook_group_identifier_accepts_group_base_url():
    assert facebook_group_identifier(
        "https://www.facebook.com/groups/123456789/"
    ) == "123456789"


@pytest.mark.parametrize(
    "url",
    [
        "https://facebook.com/empresa",
        "https://facebook.com/groups/123/posts/456",
        "https://facebook.com/groups/123/about",
        "http://facebook.com/groups/123",
        "https://example.com/groups/123",
    ],
)
def test_facebook_group_identifier_rejects_non_group_pages(url):
    assert facebook_group_identifier(url) is None


def test_facebook_post_permalink_accepts_real_group_post():
    assert is_facebook_group_post_permalink(
        "https://www.facebook.com/groups/123456/posts/987654/"
    )


def test_facebook_permalink_accepts_group_permalink_route():
    assert is_facebook_group_post_permalink(
        "https://www.facebook.com/groups/123456/permalink/987654/"
    )


@pytest.mark.parametrize(
    "url",
    [
        "https://www.facebook.com/groups/123456",
        "https://www.facebook.com/groups/123456/posts",
        "https://www.facebook.com/groups/999/posts/987654",
        "https://www.facebook.com/empresa/posts/987654",
        "https://example.com/groups/123456/posts/987654",
        "http://www.facebook.com/groups/123456/posts/987654",
    ],
)
def test_facebook_post_permalink_rejects_invalid_or_unrelated_urls(url):
    assert not is_facebook_group_post_permalink(
        url,
        expected_group="123456",
    )


def test_build_query_targets_one_group_and_municipality():
    query = build_facebook_group_posts_query(
        "https://facebook.com/groups/123456",
        "Caxias do Sul",
        "RS",
    )
    assert "site:facebook.com/groups/123456/posts" in query
    assert '"Caxias do Sul"' in query
    assert '"RS"' in query
    assert len(query) <= 300


def test_build_query_rejects_invalid_group():
    with pytest.raises(ValueError):
        build_facebook_group_posts_query(
            "https://facebook.com/groups/123/posts/456",
            "Caxias do Sul",
            "RS",
        )


def test_build_municipality_query_without_known_group():
    query = build_facebook_municipality_posts_query("Rio Branco", "AC")
    assert "site:facebook.com/groups/" in query
    assert '"Rio Branco"' in query
    assert '"AC"' in query
    assert len(query) <= 300


def test_build_municipality_query_rejects_invalid_municipality():
    with pytest.raises(ValueError):
        build_facebook_municipality_posts_query("", "AC")
    with pytest.raises(ValueError):
        build_facebook_municipality_posts_query("Rio Branco", "ABC")


def test_search_returns_only_individual_posts_from_expected_group():
    group_url = "https://facebook.com/groups/123456"
    query = build_facebook_group_posts_query(
        group_url, "Caxias do Sul", "RS"
    )
    expected = result(
        "https://www.facebook.com/groups/123456/posts/987654/"
    )
    engine = FakeSearchEngine({
        query: [
            result("https://www.facebook.com/groups/123456"),
            result("https://www.facebook.com/groups/999999/posts/111/"),
            expected,
        ],
    })

    report = search_facebook_group_posts(
        engine, [group_url], "Caxias do Sul", "RS", limit=3
    )
    assert len(engine.calls) == 1
    assert len(report.queries) == 1
    assert len(report.matches) == 1
    assert report.matches[0].result is expected
    assert report.matches[0].category == "social:facebook_post"
    assert report.matches[0].municipality == "Caxias do Sul"
    assert report.matches[0].state == "RS"
    assert report.matches[0].context_match is None
    assert report.matches[0].context_evidence == ()


def test_search_limits_complementary_queries_per_municipality():
    urls = [
        "https://facebook.com/groups/111",
        "https://facebook.com/groups/222",
        "https://facebook.com/groups/333",
    ]
    engine = FakeSearchEngine()
    report = search_facebook_group_posts(
        engine,
        urls,
        "Caxias do Sul",
        "RS",
        max_group_queries=1,
    )
    assert len(engine.calls) == 1
    assert len(report.queries) == 1


def test_search_deduplicates_repeated_group_urls():
    url = "https://facebook.com/groups/123456"
    engine = FakeSearchEngine()
    report = search_facebook_group_posts(
        engine, [url, url, url], "Caxias do Sul", "RS"
    )
    assert len(engine.calls) == 1
    assert len(report.queries) == 1


def test_search_records_provider_errors_without_creating_matches():
    url = "https://facebook.com/groups/123456"
    query = build_facebook_group_posts_query(
        url, "Caxias do Sul", "RS"
    )
    engine = FakeSearchEngine({
        query: SearchProviderError("Tavily indisponível"),
    })
    report = search_facebook_group_posts(
        engine, [url], "Caxias do Sul", "RS"
    )
    assert len(report.queries) == 1
    assert report.matches == ()
    assert len(report.errors) == 1
    assert "Tavily indisponível" in report.errors[0].message


def test_search_does_not_query_when_group_limit_is_zero():
    engine = FakeSearchEngine()
    report = search_facebook_group_posts(
        engine,
        ["https://facebook.com/groups/123456"],
        "Caxias do Sul",
        "RS",
        max_group_queries=0,
    )
    assert engine.calls == []
    assert report.queries == ()
    assert report.matches == ()


def test_search_uses_municipality_fallback_when_no_group_is_known():
    query = build_facebook_municipality_posts_query("Rio Branco", "AC")
    expected = result(
        "https://www.facebook.com/groups/123456/posts/987654/"
    )
    engine = FakeSearchEngine({
        query: [
            result("https://www.facebook.com/groups/123456"),
            expected,
            result("https://example.com/vaga"),
        ],
    })
    report = search_facebook_group_posts(
        engine, [], "Rio Branco", "AC", limit=3
    )
    assert len(engine.calls) == 1
    assert len(report.queries) == 1
    assert len(report.matches) == 1
    assert report.matches[0].result is expected
    assert report.matches[0].municipality == "Rio Branco"
    assert report.matches[0].state == "AC"


def test_search_uses_fallback_when_all_group_urls_are_invalid():
    query = build_facebook_municipality_posts_query("Recife", "PE")
    expected = result(
        "https://www.facebook.com/groups/123456/posts/987654/"
    )
    engine = FakeSearchEngine({query: [expected]})
    report = search_facebook_group_posts(
        engine,
        [
            "https://facebook.com/groups/123/posts/456",
            "https://example.com/groups/999",
        ],
        "Recife",
        "PE",
    )
    assert len(engine.calls) == 1
    assert len(report.matches) == 1
    assert report.matches[0].result is expected


def test_search_fallback_records_provider_error():
    query = build_facebook_municipality_posts_query("Brasília", "DF")
    engine = FakeSearchEngine({
        query: SearchProviderError("Tavily indisponível"),
    })
    report = search_facebook_group_posts(
        engine, [], "Brasília", "DF"
    )
    assert len(report.queries) == 1
    assert report.matches == ()
    assert len(report.errors) == 1
    assert "Tavily indisponível" in report.errors[0].message


def test_search_fallback_respects_zero_query_limit():
    engine = FakeSearchEngine()
    report = search_facebook_group_posts(
        engine, [], "Rio Branco", "AC", max_group_queries=0
    )
    assert engine.calls == []
    assert report.queries == ()
    assert report.matches == ()


def test_group_query_uses_author_and_specific_post_terms():
    query = build_facebook_group_posts_query(
        "https://facebook.com/groups/123456",
        "Caxias do Sul",
        "RS",
        post_context={
            "author": "Gabriela Nery",
            "text": (
                "Vaga Motorista CNH Categoria B "
                "Grupo Pacaembu Autopeças Caxias do Sul RS"
            ),
        },
    )
    assert '"Gabriela Nery"' in query
    assert "Motorista" in query
    assert "Caxias do Sul" in query
    assert '"RS"' in query
    assert len(query) <= 300


def test_group_query_without_context_keeps_compatible_behavior():
    query = build_facebook_group_posts_query(
        "https://facebook.com/groups/123456",
        "Caxias do Sul",
        "RS",
    )
    assert "Caxias do Sul" in query
    assert '"RS"' in query
    assert "estamos contratando" in query
    assert len(query) <= 300


def test_group_query_rejects_invalid_post_context():
    with pytest.raises(ValueError):
        build_facebook_group_posts_query(
            "https://facebook.com/groups/123456",
            "Caxias do Sul",
            "RS",
            post_context="texto inválido",
        )


def test_context_search_accepts_permalink_matching_author():
    group_url = "https://facebook.com/groups/123456"
    context = {
        "author": "Gabriela Nery",
        "text": "Vaga Motorista CNH Categoria B Pacaembu Autopeças",
    }
    query = build_facebook_group_posts_query(
        group_url, "Caxias do Sul", "RS", post_context=context
    )
    matching = result(
        "https://www.facebook.com/groups/123456/posts/987654/",
        title="Publicação de Gabriela Nery",
        snippet="Vaga para auxiliar em Caxias do Sul RS.",
    )
    engine = FakeSearchEngine({query: [matching]})
    report = search_facebook_group_posts(
        engine,
        [group_url],
        "Caxias do Sul",
        "RS",
        post_context=context,
    )
    assert len(report.matches) == 1
    assert report.matches[0].context_match is True
    assert any(item.startswith("author:") for item in report.matches[0].context_evidence)


def test_context_search_accepts_permalink_matching_distinctive_terms():
    group_url = "https://facebook.com/groups/123456"
    context = {
        "author": "Autora que não aparece",
        "text": "Vaga Motorista CNH Categoria B Pacaembu Autopeças",
    }
    query = build_facebook_group_posts_query(
        group_url, "Caxias do Sul", "RS", post_context=context
    )
    matching = result(
        "https://www.facebook.com/groups/123456/posts/987655/",
        title="Motorista com CNH categoria B",
        snippet="Oportunidade em Caxias do Sul RS.",
    )
    engine = FakeSearchEngine({query: [matching]})
    report = search_facebook_group_posts(
        engine,
        [group_url],
        "Caxias do Sul",
        "RS",
        post_context=context,
    )
    assert len(report.matches) == 1
    assert report.matches[0].context_match is True
    assert any(item.startswith("terms:") for item in report.matches[0].context_evidence)


def test_context_search_rejects_unrelated_post_in_same_group():
    group_url = "https://facebook.com/groups/123456"
    context = {
        "author": "Gabriela Nery",
        "text": "Vaga Motorista CNH Categoria B Pacaembu Autopeças",
    }
    query = build_facebook_group_posts_query(
        group_url, "Caxias do Sul", "RS", post_context=context
    )
    unrelated = result(
        "https://www.facebook.com/groups/123456/posts/987656/",
        title="Vaga para vendedor",
        snippet="Contratando vendedor em Caxias do Sul RS.",
    )
    engine = FakeSearchEngine({query: [unrelated]})
    report = search_facebook_group_posts(
        engine,
        [group_url],
        "Caxias do Sul",
        "RS",
        post_context=context,
    )
    assert report.matches == ()


def test_context_search_requires_more_than_one_weak_term():
    group_url = "https://facebook.com/groups/123456"
    context = {
        "author": "Autora ausente",
        "text": "Vaga Motorista CNH Categoria B Pacaembu Autopeças",
    }
    query = build_facebook_group_posts_query(
        group_url, "Caxias do Sul", "RS", post_context=context
    )
    weak_match = result(
        "https://www.facebook.com/groups/123456/posts/987657/",
        title="Vaga para motorista",
        snippet="Caxias do Sul RS.",
    )
    engine = FakeSearchEngine({query: [weak_match]})
    report = search_facebook_group_posts(
        engine,
        [group_url],
        "Caxias do Sul",
        "RS",
        post_context=context,
    )
    assert report.matches == ()


def test_context_search_still_executes_only_one_query_per_municipality():
    urls = [
        "https://facebook.com/groups/111",
        "https://facebook.com/groups/222",
    ]
    engine = FakeSearchEngine()
    report = search_facebook_group_posts(
        engine,
        urls,
        "Caxias do Sul",
        "RS",
        max_group_queries=1,
        post_context={"author": "Maria Silva", "text": "Vaga de soldador"},
    )
    assert len(engine.calls) == 1
    assert len(report.queries) == 1


def test_group_query_uses_distinctive_terms_from_entire_post():
    context = {
        "author": "Gabriela Nery",
        "text": (
            "Estamos contratando! Vagas abertas, envie seu currículo. "
            "Motorista CNH categoria B para Pacaembu Autopeças "
            "em Caxias do Sul RS."
        ),
    }

    query = build_facebook_group_posts_query(
        "https://www.facebook.com/groups/123456",
        "Caxias do Sul",
        "RS",
        post_context=context,
    )

    assert '"Gabriela Nery"' in query
    assert "Pacaembu" in query
    assert "Autopeças" in query
    assert len(query) <= 300


def test_group_query_does_not_depend_only_on_opening_words():
    context = {
        "author": "RH Serra",
        "text": (
            "Estamos contratando e temos vagas abertas. "
            "Oportunidade para operador de empilhadeira "
            "na empresa Metalúrgica Exemplo em Caxias do Sul RS."
        ),
    }

    query = build_facebook_group_posts_query(
        "https://www.facebook.com/groups/123456",
        "Caxias do Sul",
        "RS",
        post_context=context,
    )

    assert "empilhadeira" in query
    assert "Metalúrgica" in query
    assert len(query) <= 300
    
