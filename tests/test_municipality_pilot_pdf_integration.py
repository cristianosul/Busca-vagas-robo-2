from types import SimpleNamespace

from app.municipality_pilot_pdf_integration import (
    _official_source_priority,
    _verification_has_current_pdf_records,
    enrich_official_pdf_result,
)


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
            "extraction_status": "fetched_with_records",
            "parser": "pypdf",
            "pages_read": 2,
            "panel_reference_date": "2026-12-14",
            "panel_reference_date_status": "current",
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
    assert enriched["pdf_panel_reader"]["extraction_status"] == "fetched_zero_records"


def test_pdf_link_found_in_official_html_fallback():
    calls = []
    html = (
        "<title>Vagas FGTAS/SINE</title>"
        '<a href="https://gcpstorage.caxias.rs.gov.br/painel.pdf">Abrir no navegador</a>'
    )
    enriched = enrich_official_pdf_result(
        _result(),
        "Caxias do Sul", "RS",
        html_fetcher=lambda *a, **k: html,
        pdf_reader=lambda url, *a, **k: (
            calls.append(url) or {
                "status": "fetched", "records": [], "panel_reference_date": "2026-12-14"
            }
        ),
    )
    assert calls == ["https://gcpstorage.caxias.rs.gov.br/painel.pdf"]
    assert enriched["pdf_panel_reader"]["detection_stages"][0] == "official_html_anchor"
    assert enriched["direct_html_fallback"] is True
    assert enriched["page_title"] == "Vagas FGTAS/SINE"


def test_direct_html_is_used_even_when_firecrawl_verification_failed():
    calls = []
    html = (
        "<title>Vagas de Emprego - FGTAS/SINE</title>"
        "<p>Publicado dia 11/12/2026</p>"
        '<a href="https://gcpstorage.caxias.rs.gov.br/painel-14-12-2026.pdf">PAINEL PDF</a>'
    )
    enriched = enrich_official_pdf_result(
        _result(status="unavailable", page_text="", publication_date=None),
        "Caxias do Sul", "RS",
        html_fetcher=lambda *a, **k: html,
        pdf_reader=lambda url, *a, **k: (
            calls.append(url) or {
                "status": "fetched", "records": [{"code": "9374268", "decision": "review"}],
                "panel_reference_date": "2026-12-14",
                "panel_reference_date_status": "current",
            }
        ),
    )
    assert calls == ["https://gcpstorage.caxias.rs.gov.br/painel-14-12-2026.pdf"]
    assert enriched["status"] == "fetched"
    assert enriched["publication_date"] == "2026-12-11"
    assert enriched["pdf_panel_reader"]["records_count"] == 1


def test_current_official_html_pdf_precedes_stale_scraper_document():
    calls = []
    current_url = "https://gcpstorage.caxias.rs.gov.br/painel-atual.pdf"
    stale_url = "https://gcpstorage.caxias.rs.gov.br/painel-antigo.pdf"
    html = f'<a href="{current_url}">PAINEL PDF</a>'
    enriched = enrich_official_pdf_result(
        _result(pdf_documents_checked=[{"url": stale_url, "status": "fetched"}]),
        "Caxias do Sul", "RS",
        html_fetcher=lambda *a, **k: html,
        pdf_reader=lambda url, *a, **k: (
            calls.append(url) or {"status": "fetched", "records": []}
        ),
    )
    assert calls == [current_url]
    assert enriched["pdf_panel_reader"]["url"] == current_url


def test_no_pdf_link_has_diagnostic_instead_of_silent_empty_list():
    enriched = enrich_official_pdf_result(
        _result(page_text="Página oficial sem documento anexado"),
        "Caxias do Sul", "RS",
        html_fetcher=lambda *a, **k: "",
        pdf_reader=lambda *a, **k: (_ for _ in ()).throw(AssertionError("not called")),
    )
    assert enriched["pdf_panel_reader"]["status"] == "no_official_pdf_link"
    assert "official_html_empty" in enriched["pdf_panel_reader"]["stages"]


def test_unavailable_html_and_unavailable_scraper_are_distinguished():
    enriched = enrich_official_pdf_result(
        _result(status="unavailable", page_text=""),
        "Caxias do Sul", "RS",
        html_fetcher=lambda *a, **k: "",
        pdf_reader=lambda *a, **k: (_ for _ in ()).throw(AssertionError("not called")),
    )
    assert enriched["pdf_panel_reader"]["status"] == "official_page_unavailable"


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


def test_reader_exception_is_reported_without_aborting_pilot():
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


def test_official_source_priority_prefers_current_panel_page():
    municipality = SimpleNamespace(name="Caxias do Sul")
    panel = SimpleNamespace(result=SimpleNamespace(
        title="Vagas de Emprego - FGTAS/Sine",
        url="https://caxias.rs.gov.br/servicos/vagas-de-emprego-fgtas-sine",
        snippet="Vagas de Emprego para 14 de dezembro. PAINEL PDF publicado dia 11/12/2026.",
    ))
    directory = SimpleNamespace(result=SimpleNamespace(
        title="Caxias do Sul - FGTAS",
        url="https://www.fgtas.rs.gov.br/caxias-do-sul",
        snippet="Serviços oferecidos: captação de vagas e seguro-desemprego.",
    ))
    assert _official_source_priority(panel, municipality) < _official_source_priority(directory, municipality)


def test_only_current_pdf_with_records_ends_official_source_retry():
    assert _verification_has_current_pdf_records({
        "pdf_panel_reader": {
            "records_count": 12,
            "panel_reference_date": "2026-12-14",
            "panel_reference_date_status": "current",
        }
    })
    assert not _verification_has_current_pdf_records({
        "pdf_panel_reader": {
            "records_count": 0,
            "panel_reference_date": "2026-12-14",
            "panel_reference_date_status": "current",
        }
    })
    assert not _verification_has_current_pdf_records({
        "pdf_panel_reader": {
            "records_count": 12,
            "panel_reference_date": "2024-12-14",
            "panel_reference_date_status": "stale",
        }
    })


def test_http_403_is_reported_as_unavailable_not_no_pdf_or_zero_vacancies():
    class AccessError(RuntimeError):
        code = "HTTP_403"

    enriched = enrich_official_pdf_result(
        _result(),
        "Caxias do Sul", "RS",
        html_fetcher=lambda *a, **k: (_ for _ in ()).throw(AccessError("forbidden")),
        pdf_reader=lambda *a, **k: (_ for _ in ()).throw(AssertionError("PDF não deveria ser baixado sem URL")),
    )
    diagnostic = enriched["pdf_panel_reader"]
    assert diagnostic["status"] == "official_page_unavailable"
    assert diagnostic["html_error"] == "HTTP_403"
    assert "official_html_error:HTTP_403" in diagnostic["stages"]
    assert "extraction_status" not in diagnostic
    assert enriched["pdf_vacancy_records"] == []
