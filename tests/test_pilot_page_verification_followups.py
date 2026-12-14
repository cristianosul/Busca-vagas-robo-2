from app.pilot_page_verification import (
    OriginalPageVerifier,
    extract_employment_article_links,
    extract_official_pdf_links,
)


PDF_URL = "https://gcpstorage.caxias.rs.gov.br/arquivos/painel?id=publico"


def test_pdf_link_is_found_in_raw_html_even_without_pdf_extension_or_markdown_link():
    html = (
        '<section><strong>PAINEL PDF</strong>'
        f'<a href="{PDF_URL}">Abrir no navegador</a></section>'
    )
    found = extract_official_pdf_links(
        "Painel de vagas", [], "https://caxias.rs.gov.br/servicos/vagas", raw_html=html
    )
    assert found == [PDF_URL]


def test_pdf_discovery_rejects_external_non_government_hosts_from_html():
    html = (
        '<div>PAINEL PDF '
        '<a href="https://example.com/painel?id=1">Download</a></div>'
    )
    assert extract_official_pdf_links(
        "", [], "https://caxias.rs.gov.br/vagas", raw_html=html
    ) == []


def test_roundup_article_links_require_same_host_and_city():
    markdown = (
        "- [FGTAS/Sine de Caxias do Sul oferece 139 vagas de emprego "
        "em 07/12/2026](https://www.radiocaxias.com.br/noticias/vagas-caxias)\n"
        "- [Vagas em Recife](https://outro-site.example/vagas-recife)"
    )
    found = extract_employment_article_links(
        markdown, [], "https://www.radiocaxias.com.br/vagas-de-emprego-caxias-do-sul/",
        "Caxias do Sul",
    )
    assert found == ["https://www.radiocaxias.com.br/noticias/vagas-caxias"]


def test_verifier_reads_pdf_link_exposed_only_in_raw_html():
    class FakeResponse:
        status_code = 200

        def __init__(self, payload):
            self.payload = payload

        def json(self):
            return self.payload

    class FakeClient:
        calls = []

        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, *, headers, json):
            self.calls.append(json)
            if json["url"].endswith("/vagas"):
                assert "rawHtml" in json["formats"]
                return FakeResponse({
                    "success": True,
                    "data": {
                        "markdown": "# Vagas FGTAS/Sine\nPublicado em: 04/12/2026",
                        "links": [],
                        "rawHtml": (
                            '<div><strong>PAINEL PDF</strong>'
                            f'<a href="{PDF_URL}">Abrir no navegador</a></div>'
                        ),
                        "metadata": {"title": "Vagas SINE", "statusCode": 200},
                    },
                })
            assert json["url"] == PDF_URL
            assert json["formats"] == ["markdown"]
            assert json["parsers"][0]["maxPages"] == 6
            return FakeResponse({
                "success": True,
                "data": {
                    "markdown": (
                        "AUXILIAR ADMINISTRATIVO\nCidade: Caxias do Sul\nUF: RS\n"
                        "Requisitos: ensino fundamental. Candidate-se no SINE."
                    ),
                    "metadata": {"title": "Painel oficial", "contentType": "application/pdf", "statusCode": 200},
                },
            })

    verifier = OriginalPageVerifier(
        api_key="test-key", max_pages=3, min_interval_seconds=0, client_factory=FakeClient
    )
    result = verifier.verify(
        "https://caxias.rs.gov.br/vagas", purpose="official_employment_source",
        municipality="Caxias do Sul", state="RS",
    )
    assert result["status"] == "fetched"
    assert len(result["pdf_documents_checked"]) == 1
    assert result["pdf_documents_checked"][0]["status"] == "fetched"
    assert verifier.usage["pdf_documents_read"] == 1
    assert verifier.usage["calls_made"] == 2
    assert result["city_evidence"]


def test_verifier_follows_one_same_site_job_roundup_article():
    class FakeResponse:
        status_code = 200

        def __init__(self, payload):
            self.payload = payload

        def json(self):
            return self.payload

    article_url = "https://www.radiocaxias.com.br/noticias/vagas-caxias"

    class FakeClient:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, *, headers, json):
            if json["url"].endswith("/vagas-de-emprego-caxias-do-sul/"):
                return FakeResponse({
                    "success": True,
                    "data": {
                        "markdown": "Lista semanal de vagas em Caxias do Sul.",
                        "links": [],
                        "rawHtml": (
                            '<div><a href="' + article_url + '">'
                            'FGTAS/Sine de Caxias do Sul oferece 139 vagas de emprego'
                            '</a></div>'
                        ),
                        "metadata": {"title": "Vagas em Caxias do Sul", "statusCode": 200},
                    },
                })
            assert json["url"] == article_url
            return FakeResponse({
                "success": True,
                "data": {
                    "markdown": (
                        "Publicado em: 07/12/2026\n"
                        "Vagas de emprego em Caxias do Sul\n"
                        "Local: Caxias do Sul\nUF: RS\n"
                        "Como se candidatar: encaminhamento pelo SINE."
                    ),
                    "metadata": {"title": "FGTAS/Sine oferece vagas", "statusCode": 200},
                },
            })

    verifier = OriginalPageVerifier(
        api_key="test-key", max_pages=3, min_interval_seconds=0, client_factory=FakeClient
    )
    result = verifier.verify(
        "https://www.radiocaxias.com.br/vagas-de-emprego-caxias-do-sul/",
        purpose="employment_roundup", municipality="Caxias do Sul", state="RS",
    )
    assert result["status"] == "fetched"
    assert result["publication_date"] == "2026-12-07"
    assert result["vacancy_signals"] is True
    assert result["city_evidence"]
    assert result["linked_article_pages_checked"][0]["status"] == "fetched"
    assert verifier.usage["linked_article_pages_read"] == 1
    assert verifier.usage["calls_made"] == 2


def test_verifier_has_hard_cap_of_25_scrape_pages():
    import pytest
    from app.pilot_page_verification import DEFAULT_MAX_PAGES

    assert DEFAULT_MAX_PAGES == 25
    verifier = OriginalPageVerifier(api_key="test-key", max_pages=25, min_interval_seconds=0)
    assert verifier.usage["max_pages"] == 25
    with pytest.raises(ValueError):
        OriginalPageVerifier(api_key="test-key", max_pages=26, min_interval_seconds=0)
