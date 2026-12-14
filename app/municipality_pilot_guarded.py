"""Executor com proteções adicionais para o piloto municipal do Robô 2.

Este módulo envolve o piloto existente sem alterar seus fluxos de persistência.
Ele aplica três controles conservadores:
1. descarta da consulta social URLs que não sejam páginas públicas de grupos do Facebook;
2. diferencia páginas gerais de carreiras/listagens de anúncios individuais;
3. preserva datas estruturadas dos provedores, identificando-as como metadados
   ainda não confirmados na página original.

A execução continua somente leitura: usa app.municipality_pilot.main(), que não
importa banco/repository nem persiste descobertas, filas, candidatas ou vagas.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
import re
from urllib.parse import urlsplit

from app import discovery_quality, municipality_pilot, search_engine
from app.ats_platforms import classify_ats_url, detect_ats_platform
from app.discovery_quality import extract_publication_date, plain
from app.search_engine import SearchResult, normalize_search_url


_GENERIC_CAREER_PATHS = {
    "career",
    "careers",
    "carreira",
    "carreiras",
    "jobs",
    "job",
    "vagas",
    "oportunidades",
    "opportunities",
    "trabalhe-conosco",
    "trabalhe_conosco",
    "trabalheconosco",
    "work-with-us",
    "join-us",
}

_GENERIC_CAREER_TITLE_PHRASES = (
    "trabalhe conosco",
    "nossas carreiras",
    "oportunidades de carreira",
    "career opportunities",
    "join our team",
    "vagas na empresa",
    "oportunidades na empresa",
)

_SPECIFIC_ROLE_TERMS = (
    "analista",
    "assistente",
    "auxiliar",
    "operador",
    "operadora",
    "motorista",
    "coordenador",
    "coordenadora",
    "gerente",
    "engenheiro",
    "engenheira",
    "mecanico",
    "mecanica",
    "vendedor",
    "vendedora",
    "recepcionista",
    "tecnico",
    "tecnica",
    "estoquista",
    "aprendiz",
    "estagio",
    "estagiario",
    "estagiaria",
    "supervisor",
    "supervisora",
    "desenvolvedor",
    "desenvolvedora",
    "contador",
    "contadora",
    "farmaceutico",
    "farmaceutica",
)

_DATE_FLAGS = {
    "publication_date_not_found",
    "date_older_than_threshold",
    "publication_date_in_future",
}

_COUNTERS = {"rejected_social_domain_results": 0}
_GUARDS_INSTALLED = False


@dataclass(frozen=True)
class SearchResultWithPublicationDate(SearchResult):
    """SearchResult compatível com o modelo atual e com metadados de data."""

    published_date: str | None = None


def is_public_facebook_group_url(url: str) -> bool:
    """Aceita somente URLs HTTPS de páginas /groups/{id} do Facebook."""
    if not isinstance(url, str) or not url.strip():
        return False
    try:
        parsed = urlsplit(url.strip())
    except ValueError:
        return False
    host = (parsed.hostname or "").lower().rstrip(".")
    if parsed.scheme.lower() != "https" or parsed.username or parsed.password:
        return False
    if host not in {"facebook.com", "www.facebook.com", "m.facebook.com", "mbasic.facebook.com"}:
        return False
    try:
        if parsed.port not in (None, 443):
            return False
    except ValueError:
        return False
    return bool(re.match(r"^/groups/[^/?#]+(?:/|$)", parsed.path or "", re.I))


def is_career_landing_page(title: str, url: str) -> bool:
    """Detecta páginas gerais de carreiras sem rebaixar URLs ATS individuais."""
    if not isinstance(url, str):
        return False
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        return False

    ats_kind = classify_ats_url(url)
    if ats_kind == "individual":
        return False
    if ats_kind == "listing":
        return True

    segments = [part.lower() for part in (parsed.path or "").strip("/").split("/") if part]
    # Algumas páginas públicas da Gupy utilizam /jobs/{id}, além da rota
    # canônica /candidates/jobs/{id}. Não rebaixar esses anúncios a listagem.
    if (
        detect_ats_platform(parsed.hostname or "") == "gupy"
        and len(segments) >= 2
        and segments[0] == "jobs"
        and segments[1].isdigit()
    ):
        return False
    last_segment = segments[-1] if segments else ""
    if last_segment in _GENERIC_CAREER_PATHS:
        return True

    normalized_title = plain(title or "")
    if not any(phrase in normalized_title for phrase in _GENERIC_CAREER_TITLE_PHRASES):
        return False
    if any(term in normalized_title for term in _SPECIFIC_ROLE_TERMS):
        return False
    return True


def extract_provider_published_date(item: dict) -> str | None:
    """Obtém somente campos explícitos de publicação enviados pelo provedor."""
    if not isinstance(item, dict):
        return None

    direct_keys = (
        "publishedDate",
        "published_date",
        "datePublished",
        "published_at",
        "publishedAt",
        "date",
    )
    metadata_keys = (
        "publishedDate",
        "published_date",
        "datePublished",
        "published_at",
        "publishedAt",
        "publishedTime",
        "date",
        "article:published_time",
        "og:published_time",
    )

    for key in direct_keys:
        value = item.get(key)
        if isinstance(value, str) and value.strip() and len(value.strip()) <= 100:
            return value.strip()

    metadata = item.get("metadata")
    if isinstance(metadata, dict):
        for key in metadata_keys:
            value = metadata.get(key)
            if isinstance(value, str) and value.strip() and len(value.strip()) <= 100:
                return value.strip()
    return None


def attach_provider_publication_dates(raw_results, parsed_results):
    """Anexa publishedDate aos SearchResult sem alterar a ordem dos resultados."""
    dates_by_url = {}
    if isinstance(raw_results, list):
        for item in raw_results:
            if not isinstance(item, dict):
                continue
            url = item.get("url") or item.get("link")
            published_date = extract_provider_published_date(item)
            if not isinstance(url, str) or not published_date:
                continue
            try:
                dates_by_url[normalize_search_url(url)] = published_date
            except ValueError:
                continue

    enriched = []
    for result in parsed_results:
        if not isinstance(result, SearchResult):
            enriched.append(result)
            continue
        published_date = dates_by_url.get(result.url)
        if isinstance(result, SearchResultWithPublicationDate):
            if result.published_date or not published_date:
                enriched.append(result)
                continue
        enriched.append(
            SearchResultWithPublicationDate(
                title=result.title,
                url=result.url,
                snippet=result.snippet,
                provider=result.provider,
                published_date=published_date,
            )
        )
    return enriched


def filter_facebook_group_matches(matches):
    """Mantém apenas resultados cuja URL pertence a um grupo público do Facebook."""
    accepted = tuple(
        match for match in matches
        if is_public_facebook_group_url(getattr(getattr(match, "result", None), "url", ""))
    )
    return accepted, len(matches) - len(accepted)


def classify_pilot_result_with_guards(result, quality, municipality_name, state, original_classifier):
    """Não conta landing pages nem datas do buscador como vagas confirmadas."""
    if quality.get("result_type") != "individual_vacancy":
        return (
            "PÁGINA DE CARREIRAS/LISTAGEM OU CONTEÚDO NÃO INDIVIDUAL — REVISÃO",
            "unverified",
        )

    if (
        quality.get("date_status") == "recent"
        and quality.get("publication_date_source") in {
            "search_provider_metadata_unverified",
            "title_or_snippet",
        }
    ):
        return (
            "POTENCIAL VAGA MUNICIPAL — DATA INDICADA NO RESULTADO DE BUSCA, "
            "AINDA NÃO CONFERIDA NA PÁGINA ORIGINAL (REVISÃO)",
            "date_unknown",
        )

    return original_classifier(result, quality, municipality_name, state)


def apply_provider_date_metadata(
    quality: dict,
    result: dict,
    *,
    today: date | None = None,
    stale_after_days: int = 45,
) -> dict:
    """Usa data estruturada apenas quando o texto não trouxe data completa.

    O campo publication_date_source deixa explícito que metadados do buscador
    não substituem a conferência da data na página original.
    """
    updated = dict(quality or {})
    flags = list(updated.get("flags") or [])
    existing_date = updated.get("publication_date")
    provider_raw = result.get("published_date") if isinstance(result, dict) else None
    provider_date = extract_publication_date(provider_raw) if isinstance(provider_raw, str) else None

    if existing_date:
        updated["publication_date_source"] = "title_or_snippet"
        if provider_date and provider_date.isoformat() != existing_date:
            if "provider_metadata_date_differs_from_text" not in flags:
                flags.append("provider_metadata_date_differs_from_text")
        updated["flags"] = flags
        return updated

    if provider_date is None:
        updated["publication_date_source"] = (
            "url_month_hint" if updated.get("publication_month") else "not_found"
        )
        updated["flags"] = flags
        return updated

    reference = today or date.today()
    if provider_date > reference + timedelta(days=1):
        date_status = "invalid_future"
        date_flag = "publication_date_in_future"
    elif provider_date < reference - timedelta(days=stale_after_days):
        date_status = "stale"
        date_flag = "date_older_than_threshold"
    else:
        date_status = "recent"
        date_flag = None

    flags = [flag for flag in flags if flag not in _DATE_FLAGS]
    if date_flag:
        flags.append(date_flag)
    flags.append("provider_publication_date_not_verified_on_original_page")

    updated.update(
        {
            "publication_date": provider_date.isoformat(),
            "publication_date_precision": "day",
            "publication_month": None,
            "date_status": date_status,
            "publication_date_source": "search_provider_metadata_unverified",
            "flags": flags,
        }
    )
    return updated


def _parse_results_with_provider_dates(raw_results, *, provider, limit, snippet_fields):
    original_parser = search_engine._robo2_original_parse_results
    parsed = original_parser(
        raw_results,
        provider=provider,
        limit=limit,
        snippet_fields=snippet_fields,
    )
    return attach_provider_publication_dates(raw_results, parsed)


def _install_guards() -> None:
    """Instala os adaptadores uma única vez antes de construir o provedor."""
    global _GUARDS_INSTALLED
    if _GUARDS_INSTALLED:
        return

    if not hasattr(search_engine, "_robo2_original_parse_results"):
        search_engine._robo2_original_parse_results = search_engine._parse_results
    search_engine._parse_results = _parse_results_with_provider_dates

    original_classify_type = discovery_quality.classify_type

    def classify_type_guarded(title, url, snippet):
        if is_career_landing_page(title, url):
            return "job_listing"
        return original_classify_type(title, url, snippet)

    discovery_quality.classify_type = classify_type_guarded

    original_assess_discovery = discovery_quality.assess_discovery

    def assess_discovery_guarded(result, *, municipality_name, state, today=None, stale_after_days=45):
        quality = original_assess_discovery(
            result,
            municipality_name=municipality_name,
            state=state,
            today=today,
            stale_after_days=stale_after_days,
        )
        return apply_provider_date_metadata(
            quality,
            result if isinstance(result, dict) else {},
            today=today,
            stale_after_days=stale_after_days,
        )

    discovery_quality.assess_discovery = assess_discovery_guarded
    municipality_pilot.assess_discovery = assess_discovery_guarded

    original_result_payload = municipality_pilot._result_payload

    def result_payload_guarded(result):
        payload = original_result_payload(result)
        published_date = getattr(result, "published_date", None)
        if isinstance(published_date, str) and published_date.strip():
            payload["published_date"] = published_date.strip()
        return payload

    municipality_pilot._result_payload = result_payload_guarded

    original_run_pilot_query = municipality_pilot._run_pilot_query

    def run_pilot_query_guarded(search_engine_instance, query, category, municipality):
        matches, errors = original_run_pilot_query(
            search_engine_instance,
            query,
            category,
            municipality,
        )
        if category != "social:facebook":
            return matches, errors

        accepted, rejected = filter_facebook_group_matches(matches)
        if rejected:
            _COUNTERS["rejected_social_domain_results"] += rejected
            print(
                "  Filtro social: descartados resultados fora de "
                f"facebook.com/groups/: {rejected}"
            )
        return accepted, errors

    municipality_pilot._run_pilot_query = run_pilot_query_guarded

    original_classify_pilot_result = municipality_pilot.classify_pilot_result

    def classify_pilot_result_guarded(result, quality, municipality_name, state):
        return classify_pilot_result_with_guards(
            result,
            quality,
            municipality_name,
            state,
            original_classify_pilot_result,
        )

    municipality_pilot.classify_pilot_result = classify_pilot_result_guarded
    _GUARDS_INSTALLED = True


def main() -> int:
    """Executa o piloto original com os filtros adicionais habilitados."""
    _COUNTERS["rejected_social_domain_results"] = 0
    _install_guards()
    result = municipality_pilot.main()
    print(
        "Resultados descartados da consulta social por domínio incompatível: "
        f"{_COUNTERS['rejected_social_domain_results']}"
    )
    print("Filtro de anúncio individual: páginas gerais de carreiras/listagens não contam como vagas individuais.")
    print("Datas estruturadas: sinal auxiliar do provedor; exigem conferência na página original.")
    return result


if __name__ == "__main__":
    raise SystemExit(main())
