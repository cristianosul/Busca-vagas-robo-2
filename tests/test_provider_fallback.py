import pytest

from app.provider_fallback import FallbackSearchEngine, build_configured_search_engine
from app.search_engine import (
    SearchProviderError,
    SearchProvidersUnavailable,
    SearchQuotaExhausted,
    SearchResult,
)


class FakeProvider:
    def __init__(self, name, results=None, error=None):
        self.name = name
        self.results = results or []
        self.error = error
        self.calls = []
        self.calls_made = 0
        self.max_calls = 5

    def search(self, query, *, limit):
        self.calls.append((query, limit))
        self.calls_made += 1
        if self.error:
            raise self.error
        return self.results[:limit]


def result(url="https://example.org/jobs", provider=""):
    return SearchResult("Vagas abertas", url, "Descrição", provider)


def test_first_provider_with_results_prevents_redundant_calls():
    primary = FakeProvider("tavily", [result(provider="tavily")])
    secondary = FakeProvider("exa", [result("https://other.org/jobs", "exa")])
    engine = FallbackSearchEngine([primary, secondary])

    found = engine.search("vagas em Caxias", limit=10)

    assert [item.provider for item in found] == ["tavily"]
    assert len(primary.calls) == 1
    assert secondary.calls == []


def test_empty_response_uses_next_provider():
    primary = FakeProvider("tavily", [])
    secondary = FakeProvider("exa", [result(provider="exa")])
    engine = FallbackSearchEngine([primary, secondary])

    found = engine.search("vagas em Recife")

    assert found[0].provider == "exa"
    assert len(primary.calls) == 1
    assert len(secondary.calls) == 1


def test_quota_exhaustion_disables_provider_for_rest_of_run():
    primary = FakeProvider("tavily", error=SearchQuotaExhausted("cota esgotada"))
    secondary = FakeProvider("exa", [result(provider="exa")])
    engine = FallbackSearchEngine([primary, secondary])

    engine.search("vagas em Recife")
    engine.search("vagas em Caxias")

    assert len(primary.calls) == 1
    assert len(secondary.calls) == 2
    assert engine.provider_usage["tavily"]["quota_exhausted"] is True


def test_authentication_error_disables_provider_for_rest_of_run():
    primary = FakeProvider("tavily", error=SearchProviderError("O Tavily recusou a autenticação."))
    secondary = FakeProvider("exa", [result(provider="exa")])
    engine = FallbackSearchEngine([primary, secondary])

    engine.search("vagas em Recife")
    engine.search("vagas em Caxias")

    assert len(primary.calls) == 1
    assert len(secondary.calls) == 2
    assert engine.provider_usage["tavily"]["disabled"] is True


def test_builder_supports_exa_without_tavily(monkeypatch):
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.setenv("EXA_API_KEY", "fake-exa")
    monkeypatch.delenv("FIRECRAWL_API_KEY", raising=False)

    engine = build_configured_search_engine(max_calls_per_provider=4)

    assert [provider.name for provider in engine.providers] == ["exa"]
    assert engine.providers[0].max_calls == 4


def test_builder_preserves_provider_priority(monkeypatch):
    monkeypatch.setenv("TAVILY_API_KEY", "fake-tavily")
    monkeypatch.setenv("EXA_API_KEY", "fake-exa")
    monkeypatch.setenv("FIRECRAWL_API_KEY", "fake-firecrawl")

    engine = build_configured_search_engine(max_calls_per_provider=6)

    assert [provider.name for provider in engine.providers] == ["tavily", "exa", "firecrawl"]
    assert all(provider.max_calls == 6 for provider in engine.providers)


def test_global_call_budget_is_shared_across_providers():
    primary = FakeProvider("tavily", error=SearchProviderError("serviço indisponível"))
    secondary = FakeProvider("exa", [result(provider="exa")])
    tertiary = FakeProvider("firecrawl", [result("https://third.org/jobs", "firecrawl")])
    engine = FallbackSearchEngine(
        [primary, secondary, tertiary],
        max_total_calls=2,
    )

    found = engine.search("vagas em Recife")

    assert [item.provider for item in found] == ["exa"]
    assert len(primary.calls) == 1
    assert len(secondary.calls) == 1
    assert tertiary.calls == []
    assert engine.global_usage == {
        "calls_made": 2,
        "max_calls": 2,
        "remaining": 0,
        "exhausted": True,
    }
    with pytest.raises(SearchProvidersUnavailable, match="limite global"):
        engine.search("vagas em Caxias")
    assert len(primary.calls) + len(secondary.calls) + len(tertiary.calls) == 2


def test_global_call_budget_counts_actual_provider_requests_only():
    class PreflightQuotaProvider(FakeProvider):
        def search(self, query, *, limit):
            raise SearchQuotaExhausted("cota local já esgotada")

    preflight = PreflightQuotaProvider("tavily")
    exa = FakeProvider("exa", [result(provider="exa")])
    engine = FallbackSearchEngine([preflight, exa], max_total_calls=1)

    found = engine.search("vagas em Recife")

    assert found[0].provider == "exa"
    assert engine.global_usage["calls_made"] == 1
    assert len(exa.calls) == 1


def test_builder_configures_global_call_ceiling(monkeypatch):
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.setenv("EXA_API_KEY", "fake-exa")
    monkeypatch.setenv("FIRECRAWL_API_KEY", "fake-firecrawl")

    engine = build_configured_search_engine(
        max_calls_per_provider=5,
        max_total_calls=2,
    )

    assert [provider.name for provider in engine.providers] == ["exa", "firecrawl"]
    assert all(provider.max_calls == 5 for provider in engine.providers)
    assert engine.global_usage["max_calls"] == 2
