from datetime import date

from app.pilot_page_verification import (
    OriginalPageVerifier,
    extract_city_evidence,
    extract_original_page_publication_date,
    has_vacancy_signals,
    is_official_employment_url,
)
from app.municipality_pilot_verified import _set_verified_date


def test_official_employment_url_accepts_government_hosts_only():
    assert is_official_employment_url("https://sine.ac.gov.br/vagas/")
    assert is_official_employment_url("https://caxias.rs.gov.br/servicos/vagas")
    assert not is_official_employment_url("https://www.radiocaxias.com.br/vagas/")
    assert not is_official_employment_url("http://sine.ac.gov.br/vagas/")
    assert not is_official_employment_url("https://example.com/vagas/")


def test_original_page_date_requires_publication_context_or_metadata():
    found, source = extract_original_page_publication_date(
        "A vaga oferece benefício em 2026-12-12, sem data de publicação."
    )
    assert found is None
    assert source == "original_page_date_not_found"

    found, source = extract_original_page_publication_date(
        "Publicado em: 12/12/2026"
    )
    assert found == date(2026, 12, 12)
    assert source == "original_page_text"

    found, source = extract_original_page_publication_date(
        "Página de vaga",
        {"datePosted": "2026-12-11T10:30:00Z"},
    )
    assert found == date(2026, 12, 11)
    assert source == "original_page_metadata"


def test_city_evidence_requires_city_and_state_in_nearby_context():
    text = """
    Oportunidades disponíveis
    Atendente de loja
    Caxias do Sul - RS
    Ensino médio completo
    Vagas em todo o estado
    """
    evidence = extract_city_evidence(text, "Caxias do Sul", "RS")
    assert "Caxias do Sul - RS" in evidence

    unrelated = extract_city_evidence(
        "Oportunidades em Caxias do Sul\nVagas em todo o RS",
        "Caxias do Sul",
        "RS",
    )
    assert unrelated == []


def test_vacancy_signals_require_application_or_job_conditions():
    assert has_vacancy_signals(
        "Vaga para auxiliar. Requisitos: ensino médio. Envie seu currículo."
    )
    assert not has_vacancy_signals("Conheça nossas carreiras e oportunidades.")


def test_verifier_skips_without_key_and_rejects_invalid_urls():
    verifier = OriginalPageVerifier(api_key="", max_pages=1, min_interval_seconds=0)
    skipped = verifier.verify(
        "https://example.com/vaga",
        purpose="individual_vacancy",
        municipality="Caxias do Sul",
        state="RS",
    )
    assert skipped["status"] == "skipped_no_api_key"
    assert verifier.calls_made == 0

    verifier = OriginalPageVerifier(api_key="test", max_pages=1, min_interval_seconds=0)
    skipped = verifier.verify(
        "http://example.com/vaga",
        purpose="individual_vacancy",
        municipality="Caxias do Sul",
        state="RS",
    )
    assert skipped["status"] == "skipped_invalid_url"
    assert verifier.calls_made == 0


def test_verifier_reads_original_markdown_without_exposing_api_key():
    class FakeResponse:
        status_code = 200

        def json(self):
            return {
                "success": True,
                "data": {
                    "markdown": (
                        "# Atendente de Loja\n"
                        "Vaga em Caxias do Sul - RS.\n"
                        "Publicado em: 12/12/2026.\n"
                        "Requisitos: ensino médio. Candidate-se."
                    ),
                    "metadata": {
                        "title": "Atendente de Loja",
                        "statusCode": 200,
                    },
                },
            }

    class FakeClient:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, *, headers, json):
            assert url.endswith("/v2/scrape")
            assert headers["Authorization"] == "Bearer test-key"
            assert json["formats"] == ["markdown"]
            return FakeResponse()

    verifier = OriginalPageVerifier(
        api_key="test-key",
        max_pages=1,
        min_interval_seconds=0,
        client_factory=FakeClient,
    )
    result = verifier.verify(
        "https://empresa.example/vaga",
        purpose="individual_vacancy",
        municipality="Caxias do Sul",
        state="RS",
    )
    assert result["status"] == "fetched"
    assert result["publication_date"] == "2026-12-12"
    assert result["publication_date_source"] == "original_page_text"
    assert result["vacancy_signals"] is True
    assert result["city_evidence"]
    assert verifier.usage["calls_made"] == 1
    assert "test-key" not in repr(result)


def test_verified_original_page_overrides_unverified_provider_date():
    quality = {
        "publication_date": "2026-12-13",
        "date_status": "recent",
        "publication_date_source": "search_provider_metadata_unverified",
        "flags": ["provider_publication_date_not_verified_on_original_page"],
    }
    updated = _set_verified_date(
        quality,
        {
            "publication_date": None,
            "publication_date_source": "original_page_date_not_found",
        },
        today=date(2026, 12, 14),
        stale_after_days=45,
    )
    assert updated["publication_date"] is None
    assert updated["date_status"] == "unknown"
    assert updated["publication_date_source"] == "original_page_date_not_found"
    assert "provider_publication_date_not_verified_on_original_page" not in updated["flags"]


def test_verified_original_page_date_is_marked_as_original_source():
    updated = _set_verified_date(
        {"flags": []},
        {
            "publication_date": "2026-12-12",
            "publication_date_source": "original_page_text",
        },
        today=date(2026, 12, 14),
        stale_after_days=45,
    )
    assert updated["date_status"] == "recent"
    assert updated["publication_date_source"] == "original_page_text"
