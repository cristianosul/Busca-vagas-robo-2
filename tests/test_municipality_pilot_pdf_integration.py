from app.municipality_pilot_pdf_integration import enrich_official_pdf_result


def _result(**overrides):
    value = {
        "status": "fetched",
        "purpose": "official_employment_source",
        "url": "https://caxias.rs.gov.br/servicos/vagas",
        "publication_date": "2026-12-11",
        "page_text": "",
        "pdf_documents_checked": [],
    }
    value.update(overrides)
    return value


def test_pdf_link_found_in_markdown_and_records_stay_in_review():
    calls = []

    def reader(url, municipality, state, **kwargs):
        calls.append(url)
        return {
            "status": "fetched",
            "parser": "pypdf",
            "pages_read": 2,
            "panel_reference_date": "2026-12-14",
            "records": [{"code": "9374268", "title": "AÇOUGUEIRO", "decision": "review"}],
        }

    enriched = enrich_official_pdf_result(
        _result(page_text="[PAINEL PDF](https://gcpstorage.caxias.rs.gov.br/painel.pdf)"),
        "Caxias do Sul", "RS",
        html_fetcher=lambda *a, **k: "",
        pdf_reader=reader,
    )
    assert calls == ["https://gcpstorage.caxias.rs.gov.br/painel.pdf"]
    assert enriched["pdf_panel_reader"]["status"] == "fetched"
    assert enriched["panel_reference_date"] == "2026-12-14"
    assert enriched["pdf_vacancy_records"][0]["decision"] == "review"


def test_pdf_link_found_as_plain_url_without_markdown():
    calls = []
    enriched = enrich_official_pdf_result(
        _result(page_text="Documento: https://gcpstorage.caxias.rs.gov.br/painel.pdf"),
        "Caxias do Sul", "RS",
        html_fetcher=lambda *a, **k: "",
        pdf_reader=lambda url, *a, **k: (
            calls.append(url) or {"status": "fetched", "records": []}
        ),
    )
    assert calls == ["https://gcpstorage.caxias.rs.gov.br/painel.pdf"]
    assert enriched["pdf_panel_reader"]["status"] == "fetched"


def test_pdf_link_found_in_official_html_fallback():
    calls = []
    html = '<a href="https://gcpstorage.caxias.rs.gov.br/painel.pdf">Download</a>'
    enriched = enrich_official_pdf_result(
        _result(),
        "Caxias do Sul", "RS",
        html_fetcher=lambda *a, **k: html,
        pdf_reader=lambda url, *a, **k: (
            calls.append(url) or {"status": "fetched", "records": []}
        ),
    )
    assert calls == ["https://gcpstorage.caxias.rs.gov.br/painel.pdf"]
    assert enriched["pdf_panel_reader"]["detection_stages"] == ["official_html_anchor"]


def test_no_pdf_link_has_diagnostic_instead_of_silent_empty_list():
    enriched = enrich_official_pdf_result(
        _result(page_text="Página oficial sem documento anexado"),
        "Caxias do Sul", "RS",
        html_fetcher=lambda *a, **k: "",
        pdf_reader=lambda *a, **k: (_ for _ in ()).throw(AssertionError("not called")),
    )
    assert enriched["pdf_panel_reader"]["status"] == "no_official_pdf_link"
    assert "official_html_no_pdf_link" in enriched["pdf_panel_reader"]["stages"]


def test_non_government_pdf_url_is_never_downloaded():
    calls = []
    enriched = enrich_official_pdf_result(
        _result(page_text="[PDF](https://example.com/painel.pdf)"),
        "Caxias do Sul", "RS",
        html_fetcher=lambda *a, **k: "",
        pdf_reader=lambda *a, **k: calls.append(a),
    )
    assert calls == []
    assert enriched["pdf_panel_reader"]["status"] == "no_official_pdf_link"


def test_pdf_reader_exception_is_reported_without_aborting_pilot():
    enriched = enrich_official_pdf_result(
        _result(page_text="[PDF](https://gcpstorage.caxias.rs.gov.br/painel.pdf)"),
        "Caxias do Sul", "RS",
        html_fetcher=lambda *a, **k: "",
        pdf_reader=lambda *a, **k: (_ for _ in ()).throw(TimeoutError()),
    )
    assert enriched["pdf_panel_reader"]["status"] == "reader_error"
    assert enriched["pdf_panel_reader"]["error"] == "TimeoutError"


def test_non_official_purpose_is_unchanged():
    value = _result(purpose="individual_vacancy")
    returned = enrich_official_pdf_result(value, "Caxias do Sul", "RS")
    assert returned is value
    assert "pdf_panel_reader" not in returned
