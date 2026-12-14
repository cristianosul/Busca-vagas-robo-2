import httpx

from app.pilot_pdf_panel import (
    extract_gov_pdf_links,
    extract_panel_reference_date,
    extract_panel_vacancy_records,
    fetch_official_html,
    read_official_panel_pdf,
    _is_official_https_url,
)


def test_html_anchor_download_button_finds_official_pdf():
    html = '<a href="https://gcpstorage.caxias.rs.gov.br/documents/2026/12/painel.pdf">Abrir no navegador</a>'
    found = extract_gov_pdf_links("", [], "https://caxias.rs.gov.br/vagas", raw_html=html)
    assert found == ["https://gcpstorage.caxias.rs.gov.br/documents/2026/12/painel.pdf"]


def test_pdf_link_extractor_rejects_non_government_hosts():
    html = '<a href="https://example.com/painel.pdf">Painel PDF</a>'
    assert extract_gov_pdf_links("", [], "https://caxias.rs.gov.br/vagas", raw_html=html) == []
    assert not _is_official_https_url("http://caxias.rs.gov.br/painel.pdf")


def test_panel_reference_date_is_not_the_page_publication_date():
    assert extract_panel_reference_date("14/12/2026 (Segunda-feira)\nFGTAS/SINE oferece vagas.") == "2026-12-14"
    assert extract_panel_reference_date("Vagas de Emprego para 14 de dezembro de 2026.") == "2026-12-14"


def test_records_are_separated_and_other_city_is_not_assumed_local():
    text = (
        "14/12/2026 (Segunda-feira)\n"
        "FGTAS/SINE de Caxias do Sul - RS oferece vagas.\n"
        "9374268 - AÇOUGUEIRO - OBRIGATÓRIO: ENSINO FUNDAMENTAL. EXPERIÊNCIA COMPROVADA.\n"
        "9374324 - AUXILIAR DE PRODUÇÃO - TRABALHAR EM GARIBALDI. SALÁRIO R$ 2.100,00.\n"
    )
    records = extract_panel_vacancy_records(
        text, "Caxias do Sul", "RS", "https://gcpstorage.caxias.rs.gov.br/painel.pdf",
        source_publication_date="2026-12-11",
    )
    assert len(records) == 2
    assert records[0]["code"] == "9374268"
    assert records[0]["title"] == "AÇOUGUEIRO"
    assert records[0]["municipality_status"] == "not_confirmed"
    assert records[1]["municipality_status"] == "other_location_named"
    assert records[0]["panel_reference_date"] == "2026-12-14"
    assert records[0]["source_publication_date"] == "2026-12-11"
    assert records[0]["job_publication_date"] is None
    assert records[0]["decision"] == "review"
    assert records[0]["application_url"] is None



def test_html_fallback_is_bounded_and_does_not_follow_redirects():
    calls = []

    def handler(request):
        calls.append(request.url.host)
        return httpx.Response(
            200,
            headers={"content-type": "text/html", "content-length": "44"},
            content=b'<a href="/painel.pdf">Painel PDF</a>',
        )

    transport = httpx.MockTransport(handler)
    factory = lambda **kwargs: httpx.Client(transport=transport, **kwargs)
    html = fetch_official_html(
        "https://caxias.rs.gov.br/vagas", client_factory=factory
    )
    assert 'href="/painel.pdf"' in html
    assert calls == ["caxias.rs.gov.br"]


def test_pdf_reader_rejects_non_official_hosts_without_network():
    def forbidden_factory(**kwargs):
        raise AssertionError("A rede não deveria ser chamada para host não oficial")

    result = read_official_panel_pdf(
        "https://example.com/painel.pdf", "Caxias do Sul", "RS",
        client_factory=forbidden_factory,
    )
    assert result["status"] == "rejected_url"
    assert result["error"] == "non_official_host"


def test_pdf_reader_downloads_and_extracts_with_bounded_page_parser(monkeypatch):
    class FakePage:
        def extract_text(self):
            return (
                "14/12/2026 (Segunda-feira)\n"
                "9374268 - AÇOUGUEIRO - OBRIGATÓRIO: ENSINO FUNDAMENTAL."
            )

    class FakeReader:
        def __init__(self, stream, strict=False):
            self.pages = [FakePage()]

    monkeypatch.setattr("pypdf.PdfReader", FakeReader)

    def handler(request):
        assert request.url.host == "gcpstorage.caxias.rs.gov.br"
        return httpx.Response(
            200,
            headers={"content-type": "application/pdf"},
            content=b"%PDF-1.4 test fixture",
        )

    transport = httpx.MockTransport(handler)
    factory = lambda **kwargs: httpx.Client(transport=transport, **kwargs)
    result = read_official_panel_pdf(
        "https://gcpstorage.caxias.rs.gov.br/painel.pdf",
        "Caxias do Sul", "RS", source_publication_date="2026-12-11",
        client_factory=factory,
    )
    assert result["status"] == "fetched"
    assert result["parser"] == "pypdf"
    assert result["panel_reference_date"] == "2026-12-14"
    assert result["source_publication_date"] == "2026-12-11"
    assert result["vacancy_records_count"] == 1
    assert result["records"][0]["decision"] == "review"
