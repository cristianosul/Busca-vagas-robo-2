"""Integra o leitor limitado de painéis PDF ao piloto municipal, sem persistência.

O módulo envolve o verificador existente: não altera o fluxo de busca, não grava
no banco/fila e mantém os registros extraídos em revisão.
"""
from __future__ import annotations

import json
import re
from typing import Callable

from app import municipality_pilot_verified
from app.pilot_page_verification import (
    OriginalPageVerifier,
    extract_official_pdf_links,
)
from app.pilot_pdf_panel import fetch_official_html, read_official_panel_pdf

_original_verify = OriginalPageVerifier.verify
_original_public_verification = municipality_pilot_verified._public_verification
_DIRECT_PDF_RESULTS: list[dict] = []


def enrich_official_pdf_result(
    result: dict,
    municipality: str,
    state: str,
    *,
    html_fetcher: Callable = fetch_official_html,
    pdf_reader: Callable = read_official_panel_pdf,
) -> dict:
    """Acrescenta registros estruturados de no máximo um PDF oficial.

    A URL do PDF é aceita apenas pelo extrator governamental já existente e
    pelo leitor, que valida HTTPS/.gov.br, não segue redirecionamentos e limita
    bytes, páginas e texto. A data do painel fica separada da publicação HTML.
    """
    if not isinstance(result, dict) or result.get("status") != "fetched":
        return result
    if result.get("purpose") != "official_employment_source":
        return result

    source_url = result.get("url") or ""
    documents = list(result.get("pdf_documents_checked") or [])
    urls = []
    for document in documents:
        if isinstance(document, dict) and isinstance(document.get("url"), str):
            urls.append(document["url"])

    # Se o Firecrawl não devolveu um link explícito, procura no texto original.
    if not urls:
        page_text = result.get("page_text") or ""
        urls = extract_official_pdf_links(
            page_text, [], source_url, limit=1
        )
    if not urls:
        # Fallback HTML limitado: só acessa a própria página governamental.
        raw_html = html_fetcher(source_url, timeout=20.0)
        urls = extract_official_pdf_links(
            "", [], source_url, limit=1, raw_html=raw_html
        )

    if not urls:
        result["pdf_panel_reader"] = {
            "status": "no_official_pdf_link",
            "records_count": 0,
        }
        result["pdf_vacancy_records"] = []
        result["panel_reference_date"] = None
        return result

    # Um PDF por página oficial, evitando downloads em cascata.
    publication_date = result.get("publication_date")
    parsed = pdf_reader(
        urls[0],
        municipality,
        state,
        source_publication_date=publication_date,
        timeout=20.0,
    )
    records = parsed.get("records") or []
    result["pdf_panel_reader"] = {
        "status": parsed.get("status"),
        "url": urls[0],
        "error": parsed.get("error"),
        "parser": parsed.get("parser"),
        "pages_read": parsed.get("pages_read"),
        "records_count": len(records),
        "reader": "bounded_direct_pdf_reader",
    }
    # O relatório de piloto exibe amostra limitada; nenhum registro é persistido.
    result["pdf_vacancy_records"] = records[:50]
    result["panel_reference_date"] = parsed.get("panel_reference_date")
    result["pdf_documents_checked"] = documents
    _DIRECT_PDF_RESULTS.append({
        "status": parsed.get("status"),
        "url": urls[0],
        "records_count": len(records),
        "panel_reference_date": parsed.get("panel_reference_date"),
    })
    return result


def _verify_with_pdf_panel(self, url, *, purpose, municipality, state):
    result = _original_verify(
        self,
        url,
        purpose=purpose,
        municipality=municipality,
        state=state,
    )
    return enrich_official_pdf_result(result, municipality, state)


def _public_verification_with_pdf_records(verification):
    payload = _original_public_verification(verification)
    if not isinstance(payload, dict) or not isinstance(verification, dict):
        return payload
    payload["pdf_panel_reader"] = verification.get("pdf_panel_reader")
    payload["panel_reference_date"] = verification.get("panel_reference_date")
    payload["pdf_vacancy_records"] = list(
        verification.get("pdf_vacancy_records") or []
    )
    return payload


def main() -> int:
    _DIRECT_PDF_RESULTS.clear()
    OriginalPageVerifier.verify = _verify_with_pdf_panel
    municipality_pilot_verified._public_verification = (
        _public_verification_with_pdf_records
    )
    result = municipality_pilot_verified.main()
    print("LEITURA DIRETA DE PAINÉIS PDF OFICIAIS — SOMENTE LEITURA")
    print(
        "Resultado do leitor PDF: "
        + json.dumps(_DIRECT_PDF_RESULTS, ensure_ascii=False, sort_keys=True)
    )
    total = sum(item.get("records_count", 0) for item in _DIRECT_PDF_RESULTS)
    print(f"Registros extraídos dos painéis (todos em revisão): {total}")
    print("Nenhum registro foi gravado em banco, fila ou candidatos.")
    return result


if __name__ == "__main__":
    raise SystemExit(main())
