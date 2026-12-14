from types import SimpleNamespace

import pytest

from app import municipality_pilot
from app.search_engine import SearchProvidersUnavailable


class FakeFallbackEngine:
    provider_usage = {
        "exa": {"calls_made": 2, "max_calls": 15, "quota_exhausted": False}
    }


def fake_catalog():
    return [
        SimpleNamespace(code=code, name=f"Município {index}", state="RS")
        for index, code in enumerate(municipality_pilot.PILOT_MUNICIPALITY_CODES, start=1)
    ]


def empty_report():
    return SimpleNamespace(
        queries=(),
        matches=(),
        errors=(),
        group_preview_records=(),
        selected_group_url=None,
        third_query_kind="official_sources",
    )


def test_pilot_accepts_exa_without_tavily_and_builds_per_provider_budget(monkeypatch, capsys):
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.setenv("EXA_API_KEY", "fake-exa-key")
    monkeypatch.delenv("FIRECRAWL_API_KEY", raising=False)
    monkeypatch.setenv("PUBLISHING_ENABLED", "false")
    monkeypatch.setattr(municipality_pilot, "load_brazilian_municipalities", fake_catalog)

    builder_calls = []
    monkeypatch.setattr(
        municipality_pilot,
        "build_configured_search_engine",
        lambda **kwargs: builder_calls.append(kwargs) or FakeFallbackEngine(),
    )
    monkeypatch.setattr(
        municipality_pilot,
        "search_municipality_pilot",
        lambda engine, municipality: empty_report(),
    )

    result = municipality_pilot.main()

    output = capsys.readouterr().out
    assert result == 0
    assert builder_calls == [{"max_calls_per_provider": municipality_pilot.PILOT_MAX_CALLS}]
    assert "exa" in output
    assert "Uso por provedor" in output
    assert "Banco de dados consultado ou alterado: NÃO" in output
    assert "Publicação: DESATIVADA" in output


def test_pilot_refuses_to_run_without_any_provider_key(monkeypatch, capsys):
    for key in ("TAVILY_API_KEY", "EXA_API_KEY", "FIRECRAWL_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("PUBLISHING_ENABLED", "false")

    result = municipality_pilot.main()

    captured = capsys.readouterr()
    assert result == 2
    assert "TAVILY_API_KEY, EXA_API_KEY ou FIRECRAWL_API_KEY" in captured.err


def test_pilot_stops_when_all_fallback_providers_are_unavailable(monkeypatch, capsys):
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.setenv("EXA_API_KEY", "fake-exa-key")
    monkeypatch.setenv("PUBLISHING_ENABLED", "false")
    monkeypatch.setattr(municipality_pilot, "load_brazilian_municipalities", fake_catalog)
    monkeypatch.setattr(
        municipality_pilot,
        "build_configured_search_engine",
        lambda **kwargs: FakeFallbackEngine(),
    )

    visited = []

    def unavailable(engine, municipality):
        visited.append(municipality.code)
        raise SearchProvidersUnavailable(["exa: limite atingido", "firecrawl: indisponível"])

    monkeypatch.setattr(municipality_pilot, "search_municipality_pilot", unavailable)

    result = municipality_pilot.main()

    captured = capsys.readouterr()
    assert result == 1
    assert len(visited) == 1
    assert "todos os provedores disponíveis" in captured.err
    assert '"Uso por provedor"' not in captured.out
    assert "Uso por provedor" in captured.out
    assert "Publicação: DESATIVADA" in captured.out


def test_pilot_rejects_enabled_publishing_even_when_exa_is_configured(monkeypatch, capsys):
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.setenv("EXA_API_KEY", "fake-exa-key")
    monkeypatch.setenv("PUBLISHING_ENABLED", "true")

    result = municipality_pilot.main()

    captured = capsys.readouterr()
    assert result == 2
    assert "PUBLISHING_ENABLED=false" in captured.err


def test_query_helper_does_not_swallow_total_provider_outage():
    municipality = SimpleNamespace(name="Caxias do Sul", state="RS")

    class UnavailableEngine:
        def search(self, query, limit=10):
            raise SearchProvidersUnavailable(["nenhum provedor disponível"])

    with pytest.raises(SearchProvidersUnavailable):
        municipality_pilot._run_pilot_query(
            UnavailableEngine(),
            municipality_pilot.build_pilot_vacancy_query("Caxias do Sul", "RS"),
            "municipality:RS",
            municipality,
        )


def test_pilot_promotes_unavailable_permalink_provider_chain_to_stop(monkeypatch):
    municipality = SimpleNamespace(name="Caxias do Sul", state="RS")
    group_url = "https://www.facebook.com/groups/123456"
    unavailable = SearchProvidersUnavailable(["exa: limite atingido"])
    social_report = SimpleNamespace(
        queries=(),
        errors=(SimpleNamespace(query="permalink", message=str(unavailable)),),
        matches=(),
    )

    class EmptyEngine:
        def search(self, query, limit=10):
            return []

    monkeypatch.setattr(municipality_pilot, "collect_group_post_previews", lambda *args: [])
    monkeypatch.setattr(
        municipality_pilot,
        "select_relevant_group_urls",
        lambda *args: [group_url],
    )
    monkeypatch.setattr(
        municipality_pilot,
        "select_group_post_context",
        lambda *args: {"author": "RH Serra", "text": "Vaga em Caxias do Sul RS"},
    )
    monkeypatch.setattr(
        municipality_pilot,
        "search_facebook_group_posts",
        lambda *args, **kwargs: social_report,
    )

    with pytest.raises(SearchProvidersUnavailable):
        municipality_pilot.search_municipality_pilot(EmptyEngine(), municipality)
