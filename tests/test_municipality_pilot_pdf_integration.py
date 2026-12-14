from app.municipality_pilot_pdf_integration import enrich_official_pdf_result


def test_enrichment_reads_only_one_official_pdf_and_keeps_records_in_review():
    calls = []

    def fake_reader(url, municipality, state, **kwargs):
        calls.append((url, municipality, state, kwargs))
        return {
            "status": "fetched",
            "parser": "pypdf",
            "pages_read": 2,
            "panel_reference_date": "2026-12-14",
            "records": [
                {
                    "code": "9374268",
                    "title": "AÇOUGUEIRO",
                    "decision": "review",
                    "job_publication_date": None,
                }
            ],
        }

    result = {
        "status": "fetched",
        "purpose": "official_employment_source",
        "url": "https://caxias.rs.gov.br/vagas",
        "publication_date": "2026-12-11",
        "page_text": "[Painel](https://gcpstorage.caxias.rs.gov.br/painel.pdf)",
        "pdf_documents_checked": [],
    }
    enriched = enrich_official_pdf_result(
        result,
        "Caxias do Sul",
        "RS",
        html_fetcher=lambda *args, **kwargs: "",
        pdf_reader=fake_reader,
    )

    assert len(calls) == 1
    assert calls[0][0] == "https://gcpstorage.caxias.rs.gov.br/painel.pdf"
    assert calls[0][3]["source_publication_date"] == "2026-12-11"
    assert enriched["panel_reference_date"] == "2026-12-14"
    assert enriched["pdf_vacancy_records"][0]["decision"] == "review"
    assert enriched["pdf_panel_reader"]["records_count"] == 1


def test_enrichment_does_not_read_pdf_for_non_official_purpose():
    calls = []
    result = {
        "status": "fetched",
        "purpose": "individual_vacancy",
        "url": "https://example.com/vaga",
    }
    returned = enrich_official_pdf_result(
        result,
        "Caxias do Sul",
        "RS",
        pdf_reader=lambda *args, **kwargs: calls.append(args),
    )
    assert returned is result
    assert calls == []


def test_enrichment_falls_back_to_bounded_html_for_pdf_link():
    calls = []

    def fake_reader(url, municipality, state, **kwargs):
        calls.append(url)
        return {
            "status": "fetched",
            "records": [],
            "panel_reference_date": None,
        }

    result = {
        "status": "fetched",
        "purpose": "official_employment_source",
        "url": "https://caxias.rs.gov.br/vagas",
        "page_text": "Página oficial sem link detectável",
        "pdf_documents_checked": [],
    }
    enriched = enrich_official_pdf_result(
        result,
        "Caxias do Sul",
        "RS",
        html_fetcher=lambda *args, **kwargs: (
            '<a href="https://gcpstorage.caxias.rs.gov.br/painel.pdf">Painel PDF</a>'
        ),
        pdf_reader=fake_reader,
    )
    assert calls == ["https://gcpstorage.caxias.rs.gov.br/painel.pdf"]
    assert enriched["pdf_panel_reader"]["status"] == "fetched"


def test_enrichment_skips_when_no_official_pdf_is_found():
    result = {
        "status": "fetched",
        "purpose": "official_employment_source",
        "url": "https://caxias.rs.gov.br/vagas",
        "page_text": "Sem painel",
        "pdf_documents_checked": [],
    }
    enriched = enrich_official_pdf_result(
        result,
        "Caxias do Sul",
        "RS",
        html_fetcher=lambda *args, **kwargs: "",
        pdf_reader=lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("Não deveria tentar ler PDF")
        ),
    )
    assert enriched["pdf_panel_reader"]["status"] == "no_official_pdf_link"
    assert enriched["pdf_vacancy_records"] == []
