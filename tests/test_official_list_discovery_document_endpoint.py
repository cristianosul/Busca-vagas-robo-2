"""Testes da aceitação conservadora de documentos oficiais de vagas."""

from app.official_list_worker import _is_official_list_discovery


BRASILIA_DOCUMENT_URL = (
    "https://www.agenciabrasilia.df.gov.br/"
    "documents/d/guest/vagas-abertas-em-10-12-2026-pdf"
)


def test_accepts_brasilia_official_document_endpoint_with_vacancy_table_headers():
    source = {
        "category": "municipality:DF",
        "state": "DF",
        "municipality_name": "Brasília",
        "normalized_url": BRASILIA_DOCUMENT_URL,
        "result": {
            "title": "Vagas abertas em 10/12/2026",
            "snippet": (
                "VAGA: CIDADE: QUANTIDADE: SALÁRIO: ESCOLARIDADE:"
            ),
        },
    }

    assert _is_official_list_discovery(source) is True


def test_rejects_brasilia_official_document_endpoint_without_table_headers():
    source = {
        "category": "municipality:DF",
        "state": "DF",
        "municipality_name": "Brasília",
        "normalized_url": BRASILIA_DOCUMENT_URL,
        "result": {
            "title": "Vagas abertas em 10/12/2026",
            "snippet": (
                "A Agência Brasília publicou oportunidades de emprego "
                "em Brasília."
            ),
        },
    }

    assert _is_official_list_discovery(source) is False


def test_direct_document_endpoint_is_sent_to_pdf_fetcher_not_html(monkeypatch):
    from app import official_list_worker as worker

    def unexpected_html_fetch(_url):
        raise AssertionError("endpoint documental não deve ser lido como HTML")

    monkeypatch.setattr(worker, "fetch_job_page", unexpected_html_fetch)
    source = {
        "normalized_url": BRASILIA_DOCUMENT_URL,
        "result": {"title": "Vagas abertas em 10/12/2026"},
    }

    documents = worker._source_documents(source, max_documents=1)

    assert documents == [(BRASILIA_DOCUMENT_URL, "Vagas abertas em 10/12/2026")]
