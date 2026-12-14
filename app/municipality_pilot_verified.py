"""Piloto municipal protegido com verificação original, somente leitura."""
from __future__ import annotations

from datetime import date, timedelta
import json
from urllib.parse import urlsplit

from app import discovery_quality, municipality_pilot, municipality_pilot_guarded
from app.pilot_page_verification import DEFAULT_MAX_PAGES, OriginalPageVerifier, is_official_employment_url
from app.search_engine import normalize_search_url

_PAGE_VERIFIER = None
_PAGE_VERIFICATIONS = {}
_ATTEMPTED_PURPOSES = set()
_EXTENDED_INSTALLED = False
_BASE_INSTALL = municipality_pilot_guarded._install_guards
_BASE_FUNCTIONS = {}


def _url_key(url):
    try:
        return normalize_search_url(url)
    except (TypeError, ValueError):
        return url


def _verification_for(result):
    url = result.get("url") if isinstance(result, dict) else getattr(result, "url", None)
    return _PAGE_VERIFICATIONS.get(_url_key(url))


def _public_verification(verification):
    if not isinstance(verification, dict):
        return None
    return {
        "status": verification.get("status"),
        "purpose": verification.get("purpose"),
        "page_title": verification.get("page_title"),
        "source_http_status": verification.get("source_http_status"),
        "publication_date": verification.get("publication_date"),
        "publication_date_source": verification.get("publication_date_source"),
        "vacancy_signals": verification.get("vacancy_signals"),
        "city_evidence": list(verification.get("city_evidence") or []),
        "pdf_documents_checked": list(verification.get("pdf_documents_checked") or []),
        "linked_article_pages_checked": list(verification.get("linked_article_pages_checked") or []),
        "error": verification.get("error"),
    }


def _set_verified_date(quality, verification, *, today, stale_after_days):
    """A data do buscador nunca prevalece sobre a conferência da página original."""
    updated = dict(quality or {})
    flags = list(updated.get("flags") or [])
    date_flags = {
        "publication_date_not_found", "date_older_than_threshold",
        "publication_date_in_future", "provider_publication_date_not_verified_on_original_page",
        "original_page_publication_date_not_found",
    }
    flags = [flag for flag in flags if flag not in date_flags]
    raw_date = verification.get("publication_date")
    published = None
    if isinstance(raw_date, str):
        try:
            published = date.fromisoformat(raw_date)
        except ValueError:
            published = None
    if published is None:
        updated.update(
            publication_date=None, publication_date_precision=None,
            publication_month=None, date_status="unknown",
            publication_date_source="original_page_date_not_found",
        )
        flags.append("original_page_publication_date_not_found")
    else:
        if published > today + timedelta(days=1):
            status = "invalid_future"
            flags.append("publication_date_in_future")
        elif published < today - timedelta(days=stale_after_days):
            status = "stale"
            flags.append("date_older_than_threshold")
        else:
            status = "recent"
        updated.update(
            publication_date=published.isoformat(), publication_date_precision="day",
            publication_month=None, date_status=status,
            publication_date_source=verification.get("publication_date_source") or "original_page_text",
        )
    updated["flags"] = flags
    return updated


def _apply_verified_individual_type(quality, verification):
    """Corrige o tipo quando uma página originalmente elegível prova vaga e cidade/UF."""
    updated = dict(quality or {})
    if (
        verification.get("purpose") == "individual_vacancy"
        and verification.get("vacancy_signals")
        and verification.get("city_evidence")
    ):
        updated["result_type"] = "individual_vacancy"
        updated["location_status"] = "consistent"
        updated["geographic_scope"] = "local_or_mixed"
        updated["flags"] = [
            flag for flag in (updated.get("flags") or [])
            if not str(flag).startswith("result_type_")
        ]
    return updated


def _is_employment_roundup_result(result, municipality):
    """Aceita notícia local sobre SINE/vagas para seguir somente links do mesmo site."""
    title = getattr(result, "title", "") or ""
    url = getattr(result, "url", "") or ""
    snippet = getattr(result, "snippet", "") or ""
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    if parsed.scheme.lower() != "https" or not parsed.hostname or parsed.username or parsed.password:
        return False
    title_text = discovery_quality.plain(title)
    snippet_text = discovery_quality.plain(snippet)
    text = f"{title_text} {snippet_text}"
    city = discovery_quality.plain(municipality.name)
    # O nome precisa aparecer tanto no título quanto no trecho indexado; uma
    # menção isolada no título não pode mascarar conteúdo de outro município.
    if not city or city not in title_text or city not in snippet_text:
        return False
    if not any(term in text for term in ("vaga", "vagas", "emprego", "empregos", "sine", "fgtas")):
        return False
    kind = discovery_quality.classify_type(title, url, snippet)
    return kind == "news"


def _install_extended_wrappers():
    global _EXTENDED_INSTALLED
    if _EXTENDED_INSTALLED:
        return

    _BASE_FUNCTIONS["run_query"] = municipality_pilot._run_pilot_query
    _BASE_FUNCTIONS["result_payload"] = municipality_pilot._result_payload
    _BASE_FUNCTIONS["assess_pilot"] = municipality_pilot.assess_discovery
    _BASE_FUNCTIONS["result_match"] = municipality_pilot.result_matches_municipality
    _BASE_FUNCTIONS["classify"] = municipality_pilot.classify_pilot_result

    def run_query_with_original_page(search_engine, query, category, municipality):
        matches, errors = _BASE_FUNCTIONS["run_query"](search_engine, query, category, municipality)
        if category == "social:facebook" or _PAGE_VERIFIER is None:
            return matches, errors

        candidates_by_purpose = []
        if category.startswith("municipality:"):
            eligible = [
                item for item in matches
                if discovery_quality.classify_type(
                    item.result.title, item.result.url, item.result.snippet
                ) == "individual_vacancy"
            ]
            candidates_by_purpose.append(("individual_vacancy", eligible))
        elif category.startswith("official_sources:"):
            official = [item for item in matches if is_official_employment_url(item.result.url)]
            roundups = [
                item for item in matches
                if _is_employment_roundup_result(item.result, municipality)
            ]
            candidates_by_purpose.extend((
                ("official_employment_source", official),
                ("employment_roundup", roundups),
            ))
        else:
            return matches, errors

        for purpose, eligible in candidates_by_purpose:
            purpose_key = (municipality.name, municipality.state, purpose)
            if purpose_key in _ATTEMPTED_PURPOSES or not eligible:
                continue
            for match in eligible:
                _ATTEMPTED_PURPOSES.add(purpose_key)
                verification = _PAGE_VERIFIER.verify(
                    match.result.url, purpose=purpose,
                    municipality=municipality.name, state=municipality.state,
                )
                _PAGE_VERIFICATIONS[_url_key(match.result.url)] = verification
                break
        return matches, errors

    def result_payload_with_verification(result):
        payload = _BASE_FUNCTIONS["result_payload"](result)
        verification = _verification_for(payload)
        if verification:
            payload["original_page_verification"] = _public_verification(verification)
        return payload

    def assess_with_original_page(result, *, municipality_name, state, today=None, stale_after_days=45):
        verification = _verification_for(result)
        if not verification or verification.get("status") != "fetched":
            return _BASE_FUNCTIONS["assess_pilot"](
                result, municipality_name=municipality_name, state=state,
                today=today, stale_after_days=stale_after_days,
            )
        enriched = dict(result or {})
        enriched["snippet"] = verification.get("page_text") or enriched.get("snippet", "")
        if verification.get("page_title"):
            enriched["title"] = verification["page_title"]
        quality = _BASE_FUNCTIONS["assess_pilot"](
            enriched, municipality_name=municipality_name, state=state,
            today=today, stale_after_days=stale_after_days,
        )
        quality = _set_verified_date(
            quality, verification, today=today or date.today(),
            stale_after_days=stale_after_days,
        )
        quality = _apply_verified_individual_type(quality, verification)
        quality["original_page_checked"] = True
        quality["original_page_status"] = "fetched"
        quality["original_page_vacancy_signals"] = bool(verification.get("vacancy_signals"))
        quality["original_page_city_evidence"] = list(verification.get("city_evidence") or [])
        if verification.get("purpose") == "employment_roundup":
            quality["employment_roundup_checked"] = True
            quality["linked_article_pages_checked"] = list(verification.get("linked_article_pages_checked") or [])
        if verification.get("pdf_documents_checked"):
            quality["official_pdf_documents_checked"] = list(verification["pdf_documents_checked"])
        return quality

    def result_matches_with_original_page(result, municipality_name, state):
        enriched = dict(result or {})
        verification = _verification_for(enriched)
        if verification and verification.get("status") == "fetched":
            if verification.get("purpose") == "individual_vacancy" and not verification.get("city_evidence"):
                return False
            enriched["snippet"] = verification.get("page_text") or enriched.get("snippet", "")
            if verification.get("page_title"):
                enriched["title"] = verification["page_title"]
        return _BASE_FUNCTIONS["result_match"](enriched, municipality_name, state)

    def classify_with_original_page(result, quality, municipality_name, state):
        verification = _verification_for(result)
        if verification and verification.get("status") == "fetched":
            if verification.get("purpose") == "official_employment_source":
                if verification.get("city_evidence"):
                    return ("FONTE OFICIAL LIDA — CIDADE/UF MENCIONADAS; VAGAS INDIVIDUAIS EXIGEM SEPARAÇÃO — REVISÃO", "unverified")
                return ("FONTE OFICIAL LIDA — SEM MENÇÃO CONJUNTA À CIDADE/UF — REVISÃO", "unverified")
            if verification.get("purpose") == "employment_roundup":
                return ("MATÉRIA LOCAL DE EMPREGO LIDA — MATÉRIA VINCULADA EM REVISÃO; NÃO É VAGA INDIVIDUAL — REVISÃO", "unverified")
            if quality.get("result_type") == "individual_vacancy" and not verification.get("vacancy_signals"):
                return ("PÁGINA ORIGINAL LIDA, MAS SEM SINAIS SUFICIENTES DE VAGA/CANDIDATURA — REVISÃO", "unverified")
        return _BASE_FUNCTIONS["classify"](result, quality, municipality_name, state)

    municipality_pilot._run_pilot_query = run_query_with_original_page
    municipality_pilot._result_payload = result_payload_with_verification
    municipality_pilot.assess_discovery = assess_with_original_page
    discovery_quality.assess_discovery = assess_with_original_page
    municipality_pilot.result_matches_municipality = result_matches_with_original_page
    municipality_pilot.classify_pilot_result = classify_with_original_page
    _EXTENDED_INSTALLED = True


def _install_all_guards():
    _BASE_INSTALL()
    _install_extended_wrappers()


def main() -> int:
    global _PAGE_VERIFIER
    _PAGE_VERIFICATIONS.clear()
    _ATTEMPTED_PURPOSES.clear()
    _PAGE_VERIFIER = OriginalPageVerifier(max_pages=DEFAULT_MAX_PAGES)
    municipality_pilot_guarded._install_guards = _install_all_guards
    result = municipality_pilot_guarded.main()

    usage = _PAGE_VERIFIER.usage
    fetched = [item for item in _PAGE_VERIFICATIONS.values() if item.get("status") == "fetched"]
    individual = sum(item.get("purpose") == "individual_vacancy" for item in fetched)
    official = sum(item.get("purpose") == "official_employment_source" for item in fetched)
    roundup = sum(item.get("purpose") == "employment_roundup" for item in fetched)
    official_with_city = sum(item.get("purpose") == "official_employment_source" and bool(item.get("city_evidence")) for item in fetched)
    print("VERIFICAÇÃO DAS PÁGINAS ORIGINAIS — SOMENTE LEITURA")
    print("Uso Firecrawl Scrape: " + json.dumps(usage, ensure_ascii=False, sort_keys=True))
    print(f"Páginas individuais de vagas lidas: {individual}")
    print(f"Fontes oficiais de emprego lidas: {official}")
    print(f"Fontes oficiais com evidência textual de cidade/UF: {official_with_city}")
    print(f"Matérias locais de emprego lidas: {roundup}")
    print(f"Matérias vinculadas lidas: {usage['linked_article_pages_read']}")
    print("Nenhum conteúdo foi persistido; banco e fila permaneceram intocados.")
    return result


if __name__ == "__main__":
    raise SystemExit(main())
