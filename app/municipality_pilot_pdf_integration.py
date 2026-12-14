"""Resgate de painéis PDF oficiais no piloto municipal — somente leitura.

Prioriza PDFs localizados diretamente no HTML oficial, tenta o acesso HTTP
limitado mesmo quando o Firecrawl falha e só considera a extração comprovada
quando há data do painel e registros separados. Não grava banco, fila ou vagas.
"""
from __future__ import annotations

import json
import re
from html import unescape
from typing import Callable
from urllib.parse import urlsplit

from app import municipality_pilot, municipality_pilot_verified
from app.pilot_page_verification import (
    OriginalPageVerifier,
    extract_city_evidence,
    extract_official_pdf_links,
    extract_original_page_publication_date,
    has_vacancy_signals,
    is_official_employment_url,
)
from app.pilot_pdf_panel import fetch_official_html, read_official_panel_pdf
from app.search_engine import normalize_search_url

_original_verify = OriginalPageVerifier.verify
_original_public_verification = municipality_pilot_verified._public_verification
_original_install_all_guards = municipality_pilot_verified._install_all_guards
_DIRECT_PDF_RESULTS: list[dict] = []
_OFFICIAL_RESCUE_INSTALLED = False

# O piloto atual inclui Caxias do Sul. A URL é a página oficial do próprio
# município; a extração continua dependendo do HTML/PDF realmente publicado.
PILOT_OFFICIAL_SOURCE_SEEDS = {
    "4305108": "https://caxias.rs.gov.br/servicos/desenvolvimento-economico/vagas-de-emprego-fgtas-sine",
}
MAX_OFFICIAL_SOURCE_PAGES_PER_MUNICIPALITY = 2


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


def _html_to_text(raw_html: str) -> str:
    """Converte HTML oficial em texto legível sem depender de parser externo."""
    if not isinstance(raw_html, str) or not raw_html:
        return ""
    value = re.sub(r"(?is)<(script|style|noscript)\b.*?</\1\s*>", " ", raw_html)
    value = re.sub(r"(?i)<\s*br\s*/?\s*>|</\s*(?:p|div|li|tr|h[1-6]|section|article|header|footer)\s*>", "\n", value)
    value = re.sub(r"<[^>]{1,2000}>", " ", value)
    value = unescape(value)
    lines = [re.sub(r"\s+", " ", line).strip() for line in value.splitlines()]
    return "\n".join(line for line in lines if line)[:70000]


def _html_title(raw_html: str) -> str | None:
    match = re.search(r"(?is)<title\b[^>]*>(.*?)</title\s*>", raw_html or "")
    if not match:
        return None
    title = re.sub(r"<[^>]+>", " ", match.group(1))
    title = re.sub(r"\s+", " ", unescape(title)).strip()
    return title[:300] or None


def _merge_direct_html_verification(
    result: dict, raw_html: str, municipality: str, state: str
) -> str:
    """Promove a leitura HTTP direta oficial quando o scraper não respondeu."""
    page_text = _html_to_text(raw_html)
    if not page_text:
        return ""
    published, date_source = extract_original_page_publication_date(page_text)
    result.update(
        status="fetched",
        page_title=_html_title(raw_html) or result.get("page_title"),
        page_text=page_text,
        vacancy_signals=has_vacancy_signals(page_text),
        city_evidence=extract_city_evidence(page_text, municipality, state),
        direct_html_fallback=True,
        direct_html_chars=len(raw_html),
    )
    if published:
        result["publication_date"] = published.isoformat()
        result["publication_date_source"] = date_source
    elif not result.get("publication_date"):
        result["publication_date_source"] = "original_page_date_not_found"
    return page_text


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
    """Localiza e lê um PDF oficial, mesmo quando o Firecrawl falha.

    A página HTML oficial é consultada primeiro: links atuais do próprio site
    prevalecem sobre documentos antigos/inconsistentes retornados pelo scraper.
    Um único PDF é baixado por página e todos os registros continuam em revisão.
    """
    if not isinstance(result, dict):
        return result
    if result.get("purpose") != "official_employment_source":
        return result

    source_url = result.get("url") or ""
    original_status = result.get("status")
    if not _is_gov_host(source_url):
        diagnostic = _diagnostic(
            "rejected_source_url", source_url=source_url,
            verification_status=original_status, records_count=0,
        )
        result["pdf_panel_reader"] = diagnostic
        result["pdf_vacancy_records"] = []
        _DIRECT_PDF_RESULTS.append(diagnostic)
        return result

    page_text = result.get("page_text") or ""
    documents = list(result.get("pdf_documents_checked") or [])
    stages: list[str] = []
    html_chars = 0
    html_error = None
    html_pdf_urls: list[str] = []

    # Sempre tenta a página oficial diretamente. Isso cobre respostas 403,
    # 429, timeout ou conteúdo vazio do Firecrawl sem abandonar o documento.
    raw_html = ""
    try:
        raw_html = html_fetcher(source_url, timeout=20.0) or ""
        html_chars = len(raw_html)
        if raw_html:
            _merge_direct_html_verification(result, raw_html, municipality, state)
            html_pdf_urls = extract_official_pdf_links(
                "", [], source_url, limit=3, raw_html=raw_html
            )
            stages.append("official_html_anchor" if html_pdf_urls else "official_html_no_pdf_link")
        else:
            stages.append("official_html_empty")
    except Exception as exc:
        html_error = getattr(exc, "code", type(exc).__name__)
        stages.append(f"official_html_error:{html_error}")

    # A ordem é deliberada: HTML oficial atual, documentos do scraper,
    # Markdown e, por último, URLs simples do texto indexado.
    urls: list[str] = []
    urls.extend(html_pdf_urls)
    if html_pdf_urls:
        stages.append("html_link_preferred_over_scraper_document")

    document_urls = [
        item.get("url") for item in documents
        if isinstance(item, dict) and isinstance(item.get("url"), str)
        and _is_gov_host(item.get("url"))
    ]
    if document_urls:
        urls.extend(document_urls)
        stages.append("verifier_pdf_documents_available")

    if page_text:
        try:
            markdown_urls = extract_official_pdf_links(
                page_text, [], source_url, limit=3
            )
        except Exception as exc:
            markdown_urls = []
            stages.append("markdown_extractor_error:" + type(exc).__name__)
        if markdown_urls:
            urls.extend(markdown_urls)
            stages.append("page_text_markdown")

        plain_urls = _plain_url_candidates(page_text)
        if plain_urls:
            try:
                extracted_plain = extract_official_pdf_links(
                    "", plain_urls, source_url, limit=3
                )
            except Exception as exc:
                extracted_plain = []
                stages.append("plain_url_extractor_error:" + type(exc).__name__)
            if extracted_plain:
                urls.extend(extracted_plain)
                stages.append("page_text_plain_url")

    unique_urls = []
    seen = set()
    for candidate in urls:
        if candidate not in seen and _is_gov_host(candidate):
            seen.add(candidate)
            unique_urls.append(candidate)

    if not unique_urls:
        if html_error or (original_status != "fetched" and not raw_html):
            status = "official_page_unavailable"
        else:
            status = "no_official_pdf_link"
        diagnostic = _diagnostic(
            status,
            source_url=source_url,
            verification_status=original_status,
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

    pdf_url = unique_urls[0]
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
            "status": "reader_error", "error": type(exc).__name__, "records": [],
        }

    records = parsed.get("records") or []
    panel_date_status = parsed.get("panel_reference_date_status")
    if panel_date_status is None and parsed.get("panel_reference_date"):
        panel_date_status = "date_present_not_assessed"
    extraction_status = parsed.get("extraction_status")
    if extraction_status is None and parsed.get("status") == "fetched":
        extraction_status = "fetched_with_records" if records else "fetched_zero_records"
    diagnostic = _diagnostic(
        parsed.get("status", "unknown"),
        **({"extraction_status": extraction_status} if extraction_status else {}),
        url=pdf_url,
        error=parsed.get("error"),
        parser=parsed.get("parser"),
        pages_read=parsed.get("pages_read"),
        records_count=len(records),
        panel_reference_date=parsed.get("panel_reference_date"),
        panel_reference_date_status=panel_date_status,
        panel_reference_date_age_days=parsed.get("panel_reference_date_age_days"),
        source_publication_date=result.get("publication_date"),
        reader="bounded_direct_pdf_reader",
        detection_stages=stages,
        original_verification_status=original_status,
    )
    result["pdf_panel_reader"] = diagnostic
    result["pdf_vacancy_records"] = records[:50]
    result["panel_reference_date"] = parsed.get("panel_reference_date")
    result["pdf_documents_checked"] = documents + [{
        "url": pdf_url,
        "status": parsed.get("status", "unknown"),
        "records_count": len(records),
        "panel_reference_date": parsed.get("panel_reference_date"),
    }]
    _DIRECT_PDF_RESULTS.append(diagnostic)
    return result


def _official_source_priority(match, municipality) -> tuple:
    """Ordena páginas oficiais: painel municipal atual antes de diretórios gerais."""
    result = getattr(match, "result", None)
    title = getattr(result, "title", "") or ""
    snippet = getattr(result, "snippet", "") or ""
    url = getattr(result, "url", "") or ""
    text = f"{title} {snippet} {url}".casefold()
    normalized = re.sub(r"[^a-z0-9]+", " ", text)
    city_tokens = [
        token for token in re.sub(r"[^a-z0-9]+", " ", municipality.name.casefold()).split()
        if len(token) > 2 and token not in {"dos", "das", "de", "do"}
    ]
    location_hits = sum(1 for token in city_tokens if token in normalized)
    has_panel = any(term in normalized for term in ("painel pdf", "abrir no navegador", "vagas de emprego para"))
    has_fgtas_sine = any(term in normalized for term in ("fgtas", "sine", "agencia do trabalhador"))
    has_current_vacancy_page = "vagas" in normalized and "emprego" in normalized
    return (
        0 if has_panel else 1,
        0 if has_current_vacancy_page else 1,
        -location_hits,
        0 if has_fgtas_sine else 1,
        url,
    )


def _verification_has_current_pdf_records(verification: dict | None) -> bool:
    if not isinstance(verification, dict):
        return False
    diagnostic = verification.get("pdf_panel_reader") or {}
    return (
        isinstance(diagnostic, dict)
        and int(diagnostic.get("records_count") or 0) > 0
        and diagnostic.get("panel_reference_date") is not None
        and diagnostic.get("panel_reference_date_status") == "current"
    )


def _install_official_source_rescue_wrapper() -> None:
    """Tenta uma segunda fonte oficial se a primeira não entregar painel atual."""
    global _OFFICIAL_RESCUE_INSTALLED
    if _OFFICIAL_RESCUE_INSTALLED:
        return
    original_run_query = municipality_pilot._run_pilot_query

    def run_query_with_official_rescue(search_engine, query, category, municipality):
        matches, errors = original_run_query(search_engine, query, category, municipality)
        if not category.startswith("official_sources:"):
            return matches, errors
        verifier = municipality_pilot_verified._PAGE_VERIFIER
        if verifier is None:
            return matches, errors

        official = [
            item for item in matches
            if is_official_employment_url(getattr(item.result, "url", ""))
        ]
        official.sort(key=lambda item: _official_source_priority(item, municipality))

        # A página municipal conhecida entra como reserva mesmo que o provedor
        # a omita no resultado curto da busca. Nunca substitui o conteúdo real.
        municipality_code = str(getattr(municipality, "code", ""))
        seed_url = PILOT_OFFICIAL_SOURCE_SEEDS.get(municipality_code)
        if seed_url and not any(getattr(item.result, "url", "") == seed_url for item in official):
            official.append(type("_SeedMatch", (), {
                "result": type("_SeedResult", (), {
                    "url": seed_url,
                    "title": "Fonte oficial FGTAS/SINE municipal prioritária",
                    "snippet": "Painel oficial de vagas do município",
                })(),
            })())

        attempted = 0
        for match in official:
            url = getattr(match.result, "url", "")
            key = municipality_pilot_verified._url_key(url)
            verification = municipality_pilot_verified._PAGE_VERIFICATIONS.get(key)
            if verification is None:
                try:
                    verification = verifier.verify(
                        url,
                        purpose="official_employment_source",
                        municipality=municipality.name,
                        state=municipality.state,
                    )
                except Exception as exc:
                    verification = {
                        "status": "verification_error",
                        "purpose": "official_employment_source",
                        "url": url,
                        "error": type(exc).__name__,
                    }
                municipality_pilot_verified._PAGE_VERIFICATIONS[key] = verification
            attempted += 1
            if _verification_has_current_pdf_records(verification):
                break
            if attempted >= MAX_OFFICIAL_SOURCE_PAGES_PER_MUNICIPALITY:
                break
        return matches, errors

    municipality_pilot._run_pilot_query = run_query_with_official_rescue
    _OFFICIAL_RESCUE_INSTALLED = True


def _install_all_guards_with_official_rescue() -> None:
    _original_install_all_guards()
    _install_official_source_rescue_wrapper()


def _verify_with_pdf_panel(self, url, *, purpose, municipality, state):
    result = _original_verify(
        self,
        url,
        purpose=purpose,
        municipality=municipality,
        state=state,
    )
    if purpose != "official_employment_source":
        return result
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
    payload["direct_html_fallback"] = bool(verification.get("direct_html_fallback"))
    return payload


def main() -> int:
    _DIRECT_PDF_RESULTS.clear()
    global _OFFICIAL_RESCUE_INSTALLED
    _OFFICIAL_RESCUE_INSTALLED = False
    OriginalPageVerifier.verify = _verify_with_pdf_panel
    municipality_pilot_verified._public_verification = (
        _public_verification_with_pdf_records
    )
    municipality_pilot_verified._install_all_guards = (
        _install_all_guards_with_official_rescue
    )
    result = municipality_pilot_verified.main()
    print("LEITURA DIRETA DE PAINÉIS PDF OFICIAIS — SOMENTE LEITURA")
    print(
        "Diagnóstico dos leitores PDF: "
        + json.dumps(_DIRECT_PDF_RESULTS, ensure_ascii=False, sort_keys=True)
    )
    total = sum(item.get("records_count", 0) for item in _DIRECT_PDF_RESULTS)
    fetched = sum(item.get("status") == "fetched" for item in _DIRECT_PDF_RESULTS)
    current = sum(
        item.get("panel_reference_date_status") == "current"
        and item.get("records_count", 0) > 0
        for item in _DIRECT_PDF_RESULTS
    )
    print(f"PDFs baixados e analisados: {fetched}")
    print(f"PDFs com registros extraídos e data atual: {current}")
    print(f"Registros extraídos dos painéis (todos em revisão): {total}")
    print("Nenhum registro foi gravado em banco, fila ou candidatos.")
    return result


if __name__ == "__main__":
    raise SystemExit(main())
