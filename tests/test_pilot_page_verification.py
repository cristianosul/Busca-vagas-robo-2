from datetime import date

from app.pilot_page_verification import (
    OriginalPageVerifier,
    extract_city_evidence,
    extract_official_pdf_links,
    extract_original_page_publication_date,
    has_vacancy_signals,
    is_official_employment_url,
)
from app.municipality_pilot_verified import _set_verified_date


def test_official_employment_url_accepts_government_hosts_only():
    assert is_official_employment_url("https://sine.ac.gov.br/vagas/")
    assert is_official_employment_url("https://caxias.rs.gov.br/servicos/vagas")
    assert is_official_employment_url("https://gcpstorage.caxias.rs.gov.br/painel.pdf")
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


def test_original_page_date_supports_brazilian_formats_and_split_labels():
    cases = (
        ("Publicado dia 04/12/2026 às 15:56", date(2026, 12, 4)),
        ("Data de publicação: 13/12/2026", date(2026, 12, 13)),
        ("Atualizado em: 14-12-2026", date(2026, 12, 14)),
        ("Última atualização:\n14 dez. 2026", date(2026, 12, 14)),
        ("Data da última atualização: 13/12/2026", date(2026, 12, 13)),
        ("Divulgada em\n12 de dezembro de 2026", date(2026, 12, 12)),
    )
    for text, expected in cases:
        found, source = extract_original_page_publication_date(text)
        assert found == expected, text
        assert source == "original_page_text"

    found, source = extract_original_page_publication_date(
        "Página\nPrazo de inscrição até 20/12/2026"
    )
    assert found is None
    assert source == "original_page_date_not_found"


def test_original_page_date_reads_nested_structured_metadata():
    found, source = extract_original_page_publication_date(
        "Página de vaga",
        {"article": {"datePublished": "2026-12-12T10:30:00Z"}},
    )
    assert found == date(2026, 12, 12)
    assert source == "original_page_metadata"


def test_city_evidence_requires_city_and_state_in_same_context():
    text = """
    Oportunidades disponíveis
    Atendente de loja
    Caxias do Sul - RS
    Ensino médio completo
    Vagas em todo o estado
    """
    evidence = extract_city_evidence(text, "Caxias do Sul", "RS")
    assert any("Caxias do Sul - RS" in item for item in evidence)

    # Alguns PDFs/quadros separam município e UF em linhas consecutivas.
    split_rows = "Cidade: Caxias do Sul\nUF: RS\nCargo: Auxiliar administrativo"
    evidence = extract_city_evidence(split_rows, "Caxias do Sul", "RS")
    assert evidence
    assert "Cidade: Caxias do Sul" in evidence[0]
    assert "UF: RS" in evidence[0]

    # Não combinar cidade no início da página com UF em outro parágrafo.
    unrelated = extract_city_evidence(
        "Oportunidades em Caxias do Sul\nVagas para várias regiões\n\nRS",
        "Caxias do Sul",
        "RS",
    )
    assert unrelated == []


def test_vacancy_signals_require_application_or_job_conditions():
    assert has_vacancy_signals(
        "Vaga para auxiliar. Requisitos: ensino médio. Envie seu currículo."
    )
    assert not has_vacancy_signals("Conheça nossas carreiras e oportunidades.")


def test_official_pdf_links_are_limited_to_government_hosts():
    links = [
        {
            "url": "https://gcpstorage.caxias.rs.gov.br/painel.pdf",
            "text": "Painel PDF",
        },
        {
            "url": "https://example.com/arquivo.pdf",
            "text": "Documento PDF",
        },
    ]
    found = extract_official_pdf_links(
        "", links, "https://caxias.rs.gov.br/servicos/vagas"
    )
    assert found == ["https://gcpstorage.caxias.rs.gov.br/painel.pdf"]

    relative = extract_official_pdf_links(
        "[PAINEL PDF](/arquivos/painel.pdf)",
        [],
        "https://caxias.rs.gov.br/servicos/vagas",
    )
    assert relative == ["https://caxias.rs.gov.br/arquivos/painel.pdf"]
    assert extract_official_pdf_links(
        "[PAINEL PDF](https://example.com/painel.pdf)",
        [],
        "https://caxias.rs.gov.br/servicos/vagas",
    ) == []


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
            assert "markdown" in json["formats"]
            assert json["parsers"][0]["type"] == "pdf"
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


def test_verifier_reads_official_pdf_and_combines_its_text():
    class FakeResponse:
        status_code = 200

        def __init__(self, payload):
            self.payload = payload

        def json(self):
            return self.payload

    class FakeClient:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, *, headers, json):
            assert headers["Authorization"] == "Bearer test-key"
            assert json["parsers"][0]["maxPages"] == 6
            if json["url"].endswith("/vagas"):
                return FakeResponse({
                    "success": True,
                    "data": {
                        "markdown": (
                            "# Vagas de Emprego - FGTAS/Sine\n"
                            "Publicado dia 04/12/2026\n"
                            "[PAINEL PDF](https://gcpstorage.caxias.rs.gov.br/painel.pdf)"
                        ),
                        "links": ["https://gcpstorage.caxias.rs.gov.br/painel.pdf"],
                        "metadata": {
                            "title": "Vagas SINE",
                            "contentType": "text/html",
                            "statusCode": 200,
                        },
                    },
                })
            return FakeResponse({
                "success": True,
                "data": {
                    "markdown": (
                        "AUXILIAR ADMINISTRATIVO\n"
                        "Cidade: Caxias do Sul\n"
                        "UF: RS\n"
                        "Requisitos: ensino fundamental. Candidate-se no SINE."
                    ),
                    "metadata": {
                        "title": "Painel oficial",
                        "contentType": "application/pdf",
                        "statusCode": 200,
                    },
                },
            })

    verifier = OriginalPageVerifier(
        api_key="test-key",
        max_pages=3,
        min_interval_seconds=0,
        client_factory=FakeClient,
    )
    result = verifier.verify(
        "https://caxias.rs.gov.br/vagas",
        purpose="official_employment_source",
        municipality="Caxias do Sul",
        state="RS",
    )
    assert result["status"] == "fetched"
    assert result["publication_date"] == "2026-12-04"
    assert result["publication_date_source"] == "original_page_text"
    assert result["city_evidence"]
    assert len(result["pdf_documents_checked"]) == 1
    assert result["pdf_documents_checked"][0]["status"] == "fetched"
    assert verifier.usage["calls_made"] == 2
    assert verifier.usage["pdf_documents_read"] == 1
    assert "Candidate-se" in result["page_text"]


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
