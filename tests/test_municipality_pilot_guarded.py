from datetime import date
from types import SimpleNamespace

import pytest

from app.municipality_pilot_guarded import (
    SearchResultWithPublicationDate,
    apply_provider_date_metadata,
    attach_provider_publication_dates,
    classify_pilot_result_with_guards,
    filter_facebook_group_matches,
    extract_provider_published_date,
    is_career_landing_page,
    is_public_facebook_group_url,
)
from app.search_engine import SearchResult
from app import discovery_quality, municipality_pilot, search_engine
import app.municipality_pilot_guarded as guarded


def test_social_query_accepts_only_https_facebook_group_pages():
    assert is_public_facebook_group_url("https://www.facebook.com/groups/123456")
    assert is_public_facebook_group_url("https://m.facebook.com/groups/abc123/posts/999")
    assert not is_public_facebook_group_url("https://www.gupy.io/candidates/jobs/123")
    assert not is_public_facebook_group_url("https://wa.me/5551999999999")
    assert not is_public_facebook_group_url("https://facebook.com/company/page")
    assert not is_public_facebook_group_url("https://notfacebook.com/groups/123456")
    assert not is_public_facebook_group_url("https://subdomain.facebook.com/groups/123456")
    assert not is_public_facebook_group_url("http://facebook.com/groups/123456")


def test_career_landing_routes_are_not_individual_vacancies():
    assert is_career_landing_page(
        "Trabalhe conosco | Empresa Exemplo",
        "https://empresa.example/carreiras",
    )
    assert is_career_landing_page(
        "Vagas abertas",
        "https://empresa.example/jobs",
    )


def test_generic_career_title_is_not_mistaken_for_a_specific_role():
    assert is_career_landing_page(
        "Trabalhe conosco — oportunidades na empresa",
        "https://empresa.example/oportunidades",
    )


def test_specific_ats_vacancy_route_is_not_reclassified_as_listing():
    assert not is_career_landing_page(
        "Analista de suporte",
        "https://jobs.ashbyhq.com/empresa/12345678",
    )
    assert not is_career_landing_page(
        "Operador de produção",
        "https://empresa.gupy.io/jobs/12345678",
    )


def test_ats_landing_page_remains_a_listing():
    assert is_career_landing_page(
        "Carreiras na empresa",
        "https://jobs.ashbyhq.com/empresa",
    )


def test_provider_date_parser_reads_exa_and_firecrawl_metadata():
    assert extract_provider_published_date({"publishedDate": "2026-12-12T08:30:00Z"}) == "2026-12-12T08:30:00Z"
    assert extract_provider_published_date({
        "metadata": {"publishedTime": "2026-12-11"}
    }) == "2026-12-11"


def test_provider_date_parser_ignores_non_string_or_oversized_fields():
    assert extract_provider_published_date({"publishedDate": 20261212}) is None
    assert extract_provider_published_date({"metadata": {"date": "x" * 101}}) is None


def test_provider_dates_are_attached_without_changing_result_order():
    first = SearchResult(
        title="Vaga A",
        url="https://empresa.example/vaga-a?utm_source=search",
        snippet="Vaga em Recife/PE",
        provider="exa",
    )
    second = SearchResult(
        title="Vaga B",
        url="https://empresa.example/vaga-b",
        snippet="Vaga em Recife/PE",
        provider="exa",
    )
    raw = [
        {
            "title": "Vaga A",
            "url": "https://empresa.example/vaga-a",
            "publishedDate": "2026-12-12",
        },
        {
            "title": "Vaga B",
            "url": "https://empresa.example/vaga-b",
        },
    ]

    enriched = attach_provider_publication_dates(raw, [first, second])

    assert isinstance(enriched[0], SearchResultWithPublicationDate)
    assert enriched[0].published_date == "2026-12-12"
    assert enriched[1].published_date is None
    assert [item.url for item in enriched] == [first.url, second.url]


def test_provider_date_can_fill_missing_date_but_is_never_marked_verified():
    original = {
        "publication_date": None,
        "publication_date_precision": None,
        "date_status": "unknown",
        "flags": ["publication_date_not_found"],
    }
    result = {"published_date": "2026-12-12T08:30:00Z"}

    updated = apply_provider_date_metadata(
        original,
        result,
        today=date(2026, 12, 14),
        stale_after_days=45,
    )

    assert updated["publication_date"] == "2026-12-12"
    assert updated["date_status"] == "recent"
    assert updated["publication_date_source"] == "search_provider_metadata_unverified"
    assert "provider_publication_date_not_verified_on_original_page" in updated["flags"]
    assert "publication_date_not_found" not in updated["flags"]
    assert original["publication_date"] is None


def test_provider_date_conflict_does_not_override_explicit_text_date():
    quality = {
        "publication_date": "2026-12-10",
        "date_status": "recent",
        "flags": [],
    }
    updated = apply_provider_date_metadata(
        quality,
        {"published_date": "2026-12-12"},
        today=date(2026, 12, 14),
    )

    assert updated["publication_date"] == "2026-12-10"
    assert updated["publication_date_source"] == "title_or_snippet"
    assert "provider_metadata_date_differs_from_text" in updated["flags"]


def test_old_provider_date_is_flagged_stale_and_kept_unverified():
    updated = apply_provider_date_metadata(
        {"publication_date": None, "date_status": "unknown", "flags": []},
        {"published_date": "2026-10-01"},
        today=date(2026, 12, 14),
        stale_after_days=45,
    )

    assert updated["date_status"] == "stale"
    assert "date_older_than_threshold" in updated["flags"]
    assert updated["publication_date_source"] == "search_provider_metadata_unverified"


def test_social_result_filter_discards_non_facebook_group_domains():
    valid = SimpleNamespace(result=SimpleNamespace(url="https://www.facebook.com/groups/123456"))
    gupy = SimpleNamespace(result=SimpleNamespace(url="https://empresa.gupy.io/candidates/jobs/123"))
    whatsapp = SimpleNamespace(result=SimpleNamespace(url="https://chat.whatsapp.com/abc"))

    accepted, rejected = filter_facebook_group_matches((valid, gupy, whatsapp))

    assert accepted == (valid,)
    assert rejected == 2


@pytest.mark.parametrize("date_source", [
    "search_provider_metadata_unverified",
    "title_or_snippet",
])
def test_search_result_date_is_not_counted_as_verified_recent_vacancy(date_source):
    original_classifier = lambda *args: ("VAGA RECENTE", "current")
    quality = {
        "result_type": "individual_vacancy",
        "date_status": "recent",
        "publication_date_source": date_source,
    }

    status, classification = classify_pilot_result_with_guards(
        {}, quality, "Caxias do Sul", "RS", original_classifier
    )

    assert classification == "date_unknown"
    assert "AINDA NÃO CONFERIDA" in status


def test_generic_career_page_cannot_be_counted_as_individual_vacancy():
    original_classifier = lambda *args: ("VAGA RECENTE", "current")
    quality = {
        "result_type": "job_listing",
        "date_status": "recent",
        "publication_date_source": "title_or_snippet",
    }

    status, classification = classify_pilot_result_with_guards(
        {}, quality, "Recife", "PE", original_classifier
    )

    assert classification == "unverified"
    assert "PÁGINA DE CARREIRAS/LISTAGEM" in status


def test_runtime_guards_patch_provider_parser_and_career_classification(monkeypatch):
    # Registra os atributos originais para que a instalação temporária não
    # contamine os demais testes da suíte no mesmo processo.
    monkeypatch.setattr(search_engine, "_parse_results", search_engine._parse_results)
    monkeypatch.setattr(
        search_engine,
        "_robo2_original_parse_results",
        search_engine._parse_results,
        raising=False,
    )
    monkeypatch.setattr(discovery_quality, "classify_type", discovery_quality.classify_type)
    monkeypatch.setattr(discovery_quality, "assess_discovery", discovery_quality.assess_discovery)
    monkeypatch.setattr(municipality_pilot, "assess_discovery", municipality_pilot.assess_discovery)
    monkeypatch.setattr(municipality_pilot, "_result_payload", municipality_pilot._result_payload)
    monkeypatch.setattr(municipality_pilot, "_run_pilot_query", municipality_pilot._run_pilot_query)
    monkeypatch.setattr(
        municipality_pilot,
        "classify_pilot_result",
        municipality_pilot.classify_pilot_result,
    )
    monkeypatch.setattr(guarded, "_GUARDS_INSTALLED", False)
    guarded._install_guards()

    parsed = search_engine._parse_results(
        [{
            "title": "Vaga de auxiliar",
            "url": "https://empresa.example/vagas/auxiliar",
            "publishedDate": "2026-12-12T09:00:00Z",
        }],
        provider="exa",
        limit=1,
        snippet_fields=("highlights", "text"),
    )

    assert parsed[0].published_date == "2026-12-12T09:00:00Z"
    assert discovery_quality.classify_type(
        "Trabalhe conosco", "https://empresa.example/carreiras", ""
    ) == "job_listing"

    status, classification = municipality_pilot.classify_pilot_result(
        {},
        {
            "result_type": "individual_vacancy",
            "date_status": "recent",
            "publication_date_source": "search_provider_metadata_unverified",
        },
        "Caxias do Sul",
        "RS",
    )
    assert classification == "date_unknown"
    assert "PÁGINA ORIGINAL" in status
