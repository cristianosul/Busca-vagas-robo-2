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
