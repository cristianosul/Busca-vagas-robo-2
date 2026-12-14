"""Integração diagnóstica e limitada do leitor PDF ao piloto municipal.

Somente páginas oficiais HTTPS (.gov.br), no máximo um PDF por página,
download limitado pelo leitor existente e registros sempre em revisão.
Nenhuma escrita em banco, fila ou candidatos.
"""
from __future__ import annotations

import json
import re
from typing import Callable
from urllib.parse import urlsplit

from app import municipality_pilot_verified
from app.pilot_page_verification import (
    OriginalPageVerifier,
    extract_official_pdf_links,
)
from app.pilot_pdf_panel import fetch_official_html, read_official_panel_pdf

_original_verify = OriginalPageVerifier.verify
_original_public_verification = municipality_pilot_verified._public_verification
_DIRECT_PDF_RESULTS: list[dict] = []


def _plain_url_candidates(text: str) -> list[str]:
    """Recupera URLs PDF que o scraper eventualmente deixou sem Markdown."""
    if not isinstance(text, str) or not text:
        return []
    pattern = re.compile(
        r"""(?i)(?:https://|/)[^\s<>"')\]]+?\.pdf(?:\?[^\s<>"')\]]*)?"""
    )
    return [match.group(0).rstrip(".,;") for match in pattern.finditer(text)]


def _is_gov_host(url: str) -> bool:
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower().rstrip(".")
        return (
            parsed.scheme.lower() == "https"
            and not parsed.username and not parsed.password
            and parsed.port in (None, 443)
            and (host == "gov.br" or host.endswith(".gov.br"))
        )
    except (TypeError, ValueError):
        return False


def _diagnostic(status: str, **details) -> dict:
    return {"status": status, **details}


def enrich_official_pdf_result(
    result: dict,
    municipality: str,
    state: str,
    *,
    html_fetcher: Callable = fetch_official_html,
    pdf_reader: Callable = read_official_panel_pdf,
) -> dict:
    """Encontra e lê um único PDF oficial; sempre devolve diagnóstico."""
    if not isinstance(result, dict):
        return result
    if result.get("status") != "fetched" or result.get("purpose") != "official_employment_source":
        return result

    source_url = result.get("url") or ""
    page_text = result.get("page_text") or ""
    documents = list(result.get("pdf_documents_checked") or [])
    stages = []
    urls: list[str] = []

    # 1) URLs já extraídas pelo verificador Firecrawl.
    for document in documents:
        if isinstance(document, dict):
            candidate = document.get("url")
            if isinstance(candidate, str) and _is_gov_host(candidate):
                urls.append(candidate)
    if urls:
        stages.append("verifier_pdf_documents")

    # 2) Markdown/links presentes na resposta do verificador.
    if not urls:
        try:
            urls = extract_official_pdf_links(page_text, [], source_url, limit=1)
        except Exception as exc:
            stages.append("markdown_extractor_error:" + type(exc).__name__)
        if urls:
            stages.append("page_text_markdown")

    # 3) URLs PDF sem sintaxe Markdown.
    if not urls:
        plain_urls = _plain_url_candidates(page_text)
        if plain_urls:
            try:
                urls = extract_official_pdf_links(
                    "", plain_urls, source_url, limit=1
                )
            except Exception as exc:
                stages.append("plain_url_extractor_error:" + type(exc).__name__)
        if urls:
            stages.append("page_text_plain_url")

    # 4) HTML original da própria página oficial. Nunca segue redirecionamentos.
    html_chars = 0
    html_error = None
    if not urls:
        try:
            raw_html = html_fetcher(source_url, timeout=20.0)
            html_chars = len(raw_html or "")
            urls = extract_official_pdf_links(
                "", [], source_url, limit=1, raw_html=raw_html or ""
            )
            if urls:
                stages.append("official_html_anchor")
            else:
                stages.append("official_html_no_pdf_link")
        except Exception as exc:
            html_error = type(exc).__name__
            stages.append("official_html_error")

    # Defesa adicional: somente host governamental HTTPS pode chegar ao leitor.
    urls = [url for url in urls if _is_gov_host(url)]
    if not urls:
        diagnostic = _diagnostic(
            "no_official_pdf_link",
            source_url=source_url,
            stages=stages,
            page_text_chars=len(page_text),
            html_chars=html_chars,
            html_error=html_error,
            verifier_documents=len(documents),
            records_count=0,
        )
        result["pdf_panel_reader"] = diagnostic
        result["pdf_vacancy_records"] = []
        result["panel_reference_date"] = None
        _DIRECT_PDF_RESULTS.append(diagnostic)
        return result

    # Um documento por página; o leitor valida o cabeçalho PDF e os limites.
    pdf_url = urls[0]
    try:
        parsed = pdf_reader(
            pdf_url,
            municipality,
            state,
            source_publication_date=result.get("publication_date"),
            timeout=20.0,
        )
    except Exception as exc:
        parsed = {
            "status": "reader_error",
            "error": type(exc).__name__,
            "records": [],
        }

    records = parsed.get("records") or []
    diagnostic = _diagnostic(
        parsed.get("status", "unknown"),
        url=pdf_url,
        error=parsed.get("error"),
        parser=parsed.get("parser"),
        pages_read=parsed.get("pages_read"),
        records_count=len(records),
        panel_reference_date=parsed.get("panel_reference_date"),
        reader="bounded_direct_pdf_reader",
        detection_stages=stages,
    )
    result["pdf_panel_reader"] = diagnostic
    result["pdf_vacancy_records"] = records[:50]
    result["panel_reference_date"] = parsed.get("panel_reference_date")
    result["pdf_documents_checked"] = documents
    _DIRECT_PDF_RESULTS.append(diagnostic)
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
        "Diagnóstico dos leitores PDF: "
        + json.dumps(_DIRECT_PDF_RESULTS, ensure_ascii=False, sort_keys=True)
    )
    total = sum(item.get("records_count", 0) for item in _DIRECT_PDF_RESULTS)
    fetched = sum(item.get("status") == "fetched" for item in _DIRECT_PDF_RESULTS)
    print(f"PDFs baixados e analisados: {fetched}")
    print(f"Registros extraídos dos painéis (todos em revisão): {total}")
    print("Nenhum registro foi gravado em banco, fila ou candidatos.")
    return result


if __name__ == "__main__":
    raise SystemExit(main())
