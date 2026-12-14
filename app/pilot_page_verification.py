"""Leitura limitada e somente leitura de páginas originais do piloto municipal.

Usa a API Firecrawl Scrape v2 já configurada no workflow. Não grava dados,
não segue URLs fornecidas por páginas e limita o consumo por execução.
"""

from __future__ import annotations

import re
import time
from urllib.parse import urlsplit

import httpx

from app.discovery_quality import extract_publication_date, plain
from app.search_engine import normalize_search_url

FIRECRAWL_SCRAPE_ENDPOINT = "https://api.firecrawl.dev/v2/scrape"
DEFAULT_MAX_PAGES = 10
DEFAULT_MIN_INTERVAL_SECONDS = 6.2
MAX_MARKDOWN_CHARS = 40000

_PUBLICATION_CONTEXT = re.compile(
    r"(?:publicad[oa]|data\s+(?:da\s+)?publica[cç][aã]o|dateposted|"
    r"datepublished|published\s+(?:at|on))\s*[:：\-–]?\s*([^\n]{1,100})",
    re.IGNORECASE,
)


def is_official_employment_url(url: str) -> bool:
    """Aceita apenas domínios governamentais brasileiros."""
    try:
        normalized = normalize_search_url(url)
        host = (urlsplit(normalized).hostname or "").lower().rstrip(".")
    except (TypeError, ValueError):
        return False
    return (
        host == "gov.br"
        or host.endswith(".gov.br")
        or host.endswith(".rs.gov.br")
    )


def extract_original_page_publication_date(markdown: str, metadata: dict | None = None):
    """Extrai data declarada na própria página, não a data do buscador."""
    metadata = metadata if isinstance(metadata, dict) else {}
    for key in (
        "datePosted",
        "datePublished",
        "publishedTime",
        "article:published_time",
        "og:published_time",
    ):
        value = metadata.get(key)
        if isinstance(value, str) and value.strip() and len(value.strip()) <= 100:
            found = extract_publication_date(value)
            if found:
                return found, "original_page_metadata"

    text = markdown if isinstance(markdown, str) else ""
    for match in _PUBLICATION_CONTEXT.finditer(text):
        found = extract_publication_date(match.group(1))
        if found:
            return found, "original_page_text"
    return None, "original_page_date_not_found"


def extract_city_evidence(markdown: str, municipality: str, state: str, *, limit: int = 5):
    """Retorna linhas cujo contexto contém o município e a UF pesquisados."""
    if not isinstance(markdown, str) or not municipality or not state:
        return []
    city_token = plain(municipality)
    state_token = state.upper()
    lines = [line.strip() for line in markdown.splitlines() if line.strip()]
    evidence = []
    seen = set()
    for line in lines:
        normalized = plain(line)
        has_city = bool(re.search(rf"\b{re.escape(city_token)}\b", normalized))
        has_state = bool(re.search(rf"\b{re.escape(state_token)}\b", line, re.IGNORECASE))
        if not (has_city and has_state):
            continue
        item = line[:300]
        key = plain(item)
        if key in seen:
            continue
        seen.add(key)
        evidence.append(item)
        if len(evidence) >= limit:
            break
    return evidence


def has_vacancy_signals(markdown: str) -> bool:
    """Exige pistas de oportunidade e de candidatura/condições."""
    normalized = plain(markdown or "")
    vacancy = any(term in normalized for term in (
        "vaga", "vagas", "oportunidade", "oportunidades",
        "processo seletivo", "estamos contratando",
    ))
    application = any(term in normalized for term in (
        "candidate-se", "candidatar", "curriculo", "requisitos",
        "salario", "beneficios", "experiencia", "inscricoes",
        "inscreva-se", "apply",
    ))
    return vacancy and application


class OriginalPageVerifier:
    """Cliente Firecrawl limitado; falhas de leitura não interrompem o piloto."""

    def __init__(
        self,
        api_key: str | None = None,
        *,
        max_pages: int = DEFAULT_MAX_PAGES,
        min_interval_seconds: float = DEFAULT_MIN_INTERVAL_SECONDS,
        timeout: float = 25.0,
        client_factory=None,
        sleep_fn=None,
    ):
        import os

        self.api_key = (
            api_key if api_key is not None else os.getenv("FIRECRAWL_API_KEY", "")
        ).strip()
        if (
            isinstance(max_pages, bool)
            or not isinstance(max_pages, int)
            or not 0 <= max_pages <= DEFAULT_MAX_PAGES
        ):
            raise ValueError(f"max_pages deve ficar entre 0 e {DEFAULT_MAX_PAGES}.")
        if (
            isinstance(min_interval_seconds, bool)
            or not isinstance(min_interval_seconds, (int, float))
            or min_interval_seconds < 0
        ):
            raise ValueError("min_interval_seconds deve ser não negativo.")
        self.max_pages = max_pages
        self.min_interval_seconds = float(min_interval_seconds)
        self.timeout = float(timeout)
        self.client_factory = client_factory or httpx.Client
        self.sleep_fn = sleep_fn or time.sleep
        self.calls_made = 0
        self.quota_exhausted = False
        self.disabled_reason = None
        self._last_call_at = None

    @property
    def usage(self):
        return {
            "calls_made": self.calls_made,
            "max_pages": self.max_pages,
            "quota_exhausted": self.quota_exhausted,
            "disabled_reason": self.disabled_reason,
        }

    def verify(self, url: str, *, purpose: str, municipality: str, state: str) -> dict:
        result = {
            "status": "skipped",
            "purpose": purpose,
            "url": url,
            "page_title": None,
            "source_http_status": None,
            "publication_date": None,
            "publication_date_source": "original_page_not_checked",
            "vacancy_signals": False,
            "city_evidence": [],
            "page_text": "",
            "error": None,
        }
        if not self.api_key:
            result["status"] = "skipped_no_api_key"
            return result
        if self.disabled_reason:
            result["status"] = "skipped_provider_unavailable"
            result["error"] = self.disabled_reason
            return result
        if self.calls_made >= self.max_pages:
            result["status"] = "skipped_page_limit"
            return result
        try:
            normalized_url = normalize_search_url(url)
        except (TypeError, ValueError):
            result["status"] = "skipped_invalid_url"
            result["error"] = "URL HTTPS pública inválida."
            return result

        if self._last_call_at is not None and self.min_interval_seconds:
            elapsed = time.monotonic() - self._last_call_at
            remaining = self.min_interval_seconds - elapsed
            if remaining > 0:
                self.sleep_fn(remaining)

        self.calls_made += 1
        self._last_call_at = time.monotonic()
        try:
            with self.client_factory(
                timeout=self.timeout,
                follow_redirects=False,
                trust_env=False,
            ) as client:
                response = client.post(
                    FIRECRAWL_SCRAPE_ENDPOINT,
                    headers={
                        "Authorization": f"Bearer {self.api_key}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "url": normalized_url,
                        "formats": ["markdown"],
                        "onlyMainContent": True,
                        "timeout": 15000,
                    },
                )
        except httpx.TimeoutException:
            result.update(status="unavailable", error="timeout")
            return result
        except httpx.RequestError:
            result.update(status="unavailable", error="request_error")
            return result

        status_code = getattr(response, "status_code", 0)
        if status_code in (402, 429):
            self.quota_exhausted = True
            self.disabled_reason = f"HTTP_{status_code}"
            result.update(status="unavailable", error=self.disabled_reason)
            return result
        if status_code in (401, 403):
            self.disabled_reason = f"HTTP_{status_code}"
            result.update(status="unavailable", error=self.disabled_reason)
            return result
        if status_code < 200 or status_code >= 300:
            result.update(status="unavailable", error=f"HTTP_{status_code}")
            return result

        try:
            payload = response.json()
        except (TypeError, ValueError):
            result.update(status="unavailable", error="invalid_json")
            return result
        if not isinstance(payload, dict) or payload.get("success") is False:
            result.update(status="unavailable", error="invalid_response")
            return result

        data = payload.get("data")
        if not isinstance(data, dict):
            result.update(status="unavailable", error="missing_data")
            return result
        markdown = data.get("markdown")
        if not isinstance(markdown, str) or not markdown.strip():
            result.update(status="unavailable", error="empty_page")
            return result
        markdown = markdown[:MAX_MARKDOWN_CHARS]
        metadata = data.get("metadata")
        if not isinstance(metadata, dict):
            metadata = {}
        published, date_source = extract_original_page_publication_date(markdown, metadata)
        result.update(
            status="fetched",
            page_title=(metadata.get("title") or data.get("title") or None),
            source_http_status=metadata.get("statusCode"),
            publication_date=published.isoformat() if published else None,
            publication_date_source=date_source,
            vacancy_signals=has_vacancy_signals(markdown),
            city_evidence=extract_city_evidence(markdown, municipality, state),
            page_text=markdown,
            error=None,
        )
        return result
