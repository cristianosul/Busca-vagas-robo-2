"""Verificação pública, limitada e somente leitura de páginas originais."""
from __future__ import annotations

import re
import time
from html import unescape
from urllib.parse import unquote, urljoin, urlsplit

import httpx

from app.discovery_quality import UF_NAMES, extract_publication_date, plain
from app.search_engine import normalize_search_url

FIRECRAWL_SCRAPE_ENDPOINT = "https://api.firecrawl.dev/v2/scrape"
DEFAULT_MAX_PAGES = 25
DEFAULT_MIN_INTERVAL_SECONDS = 6.2
MAX_MARKDOWN_CHARS = 40000
MAX_PDF_MARKDOWN_CHARS = 30000
PDF_MAX_PAGES = 6
MAX_PDF_DOCUMENTS_PER_OFFICIAL_PAGE = 1
MAX_ARTICLE_PAGES_PER_ROUNDUP = 1
CITY_CONTEXT_LINE_DISTANCE = 2

_PUBLICATION_LABEL = re.compile(
    r"(?:\bdata\s+(?:(?:da|de)\s+)?publica[cç][aã]o\b|"
    r"\bdata\s+(?:(?:da|de)\s+)?divulga[cç][aã]o\b|"
    r"\b(?:ultima\s+)?atualiza[cç][aã]o\b|"
    r"\bdata\s+(?:(?:da|de)\s+)?atualiza[cç][aã]o\b|"
    r"\bdata\s+(?:(?:da|de)\s+)?ultima\s+atualiza[cç][aã]o\b|"
    r"\b(?:publicad[oa]s?|divulgad[oa]s?|disponibilizad[oa]s?|"
    r"atualizad[oa]s?|inserid[oa]s?)\b|"
    r"\b(?:dateposted|datepublished|published(?:\s+(?:at|on))?)\b)"
    r"(?:\s+(?:em|no\s+dia|dia))?\s*[:：\-–]?\s*(.*)$",
    re.IGNORECASE,
)
_MONTHS = {
    "jan": 1, "janeiro": 1, "fev": 2, "fevereiro": 2,
    "mar": 3, "marco": 3, "abr": 4, "abril": 4,
    "mai": 5, "maio": 5, "jun": 6, "junho": 6,
    "jul": 7, "julho": 7, "ago": 8, "agosto": 8,
    "set": 9, "setembro": 9, "out": 10, "outubro": 10,
    "nov": 11, "novembro": 11, "dez": 12, "dezembro": 12,
}
_METADATA_DATE_KEYS = {
    "dateposted", "datepublished", "publishedtime", "published_time",
    "publishedat", "published_at", "published_date",
    "article:published_time", "og:published_time",
}
_MARKDOWN_LINK = re.compile(r"\[([^\]]{0,500})\]\((https?://[^)\s]+|/[^)\s]+)\)")


def is_official_employment_url(url: str) -> bool:
    """Somente HTTPS em domínio governamental brasileiro."""
    try:
        parsed = urlsplit(normalize_search_url(url))
        host = (parsed.hostname or "").lower().rstrip(".")
        return (
            parsed.scheme.lower() == "https"
            and not parsed.username and not parsed.password
            and parsed.port in (None, 443)
            and (host == "gov.br" or host.endswith(".gov.br"))
        )
    except (TypeError, ValueError):
        return False


def _extract_date_value(value: str):
    if not isinstance(value, str) or not value.strip():
        return None
    found = extract_publication_date(value)
    if found:
        return found
    from datetime import date
    normalized = plain(value).replace(".", " ")
    months = "|".join(re.escape(x) for x in sorted(_MONTHS, key=len, reverse=True))
    match = re.search(rf"\b(\d{{1,2}})\s+(?:de\s+)?({months})\s+(?:de\s+)?(20\d{{2}})\b", normalized)
    if match:
        try:
            return date(int(match.group(3)), _MONTHS[match.group(2)], int(match.group(1)))
        except ValueError:
            return None
    match = re.search(r"\b(\d{1,2})-(\d{1,2})-(20\d{2})\b", value)
    if match:
        try:
            return date(int(match.group(3)), int(match.group(2)), int(match.group(1)))
        except ValueError:
            return None
    return None


def _metadata_date_values(metadata, depth=0):
    if depth > 5:
        return
    if isinstance(metadata, dict):
        for key, value in metadata.items():
            if str(key).strip().casefold() in _METADATA_DATE_KEYS:
                if isinstance(value, str) and value.strip() and len(value.strip()) <= 100:
                    yield value.strip()
            if isinstance(value, (dict, list, tuple)):
                yield from _metadata_date_values(value, depth + 1)
    elif isinstance(metadata, (list, tuple)):
        for value in metadata:
            if isinstance(value, (dict, list, tuple)):
                yield from _metadata_date_values(value, depth + 1)


def extract_original_page_publication_date(markdown: str, metadata=None):
    for value in _metadata_date_values(metadata):
        found = _extract_date_value(value)
        if found:
            return found, "original_page_metadata"
    lines = [line.strip() for line in (markdown or "").splitlines()]
    for index, line in enumerate(lines):
        match = _PUBLICATION_LABEL.search(line)
        if not match:
            continue
        found = _extract_date_value(match.group(1))
        if found:
            return found, "original_page_text"
        for next_line in lines[index + 1:index + 3]:
            if not next_line:
                continue
            normalized = plain(next_line)
            if any(term in normalized for term in (
                "inscricoes ate", "prazo de inscricao", "encerramento das inscricoes",
                "candidaturas ate", "data limite",
            )):
                break
            found = _extract_date_value(next_line)
            if found:
                return found, "original_page_text"
    return None, "original_page_date_not_found"


def _state_mentioned(text: str, state: str) -> bool:
    uf = (state or "").strip().upper()
    if not re.fullmatch(r"[A-Z]{2}", uf):
        return False
    if re.search(rf"\b{re.escape(uf)}\b", text, re.I):
        return True
    full_name = plain(UF_NAMES.get(uf, ""))
    return bool(full_name and re.search(rf"\b{re.escape(full_name)}\b", plain(text)))


def extract_city_evidence(markdown, municipality, state, *, limit=5, max_line_distance=CITY_CONTEXT_LINE_DISTANCE):
    if not isinstance(markdown, str) or not municipality or not state:
        return []
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        return []
    if isinstance(max_line_distance, bool) or not isinstance(max_line_distance, int) or not 0 <= max_line_distance <= 4:
        return []
    city = plain(municipality)
    lines = [line.strip() for line in markdown.splitlines()]
    city_positions = [i for i, line in enumerate(lines) if line and re.search(rf"\b{re.escape(city)}\b", plain(line))]
    evidence, seen = [], set()
    for city_i in city_positions:
        for state_i in range(max(0, city_i-max_line_distance), min(len(lines), city_i+max_line_distance+1)):
            if not lines[state_i] or not _state_mentioned(lines[state_i], state):
                continue
            low, high = sorted((city_i, state_i))
            if any(not lines[i] for i in range(low+1, high)):
                continue
            item = " | ".join(lines[low:high+1])[:500]
            key = plain(item)
            if key not in seen:
                seen.add(key)
                evidence.append(item)
            break
        if len(evidence) >= limit:
            break
    return evidence


def has_vacancy_signals(markdown: str) -> bool:
    normalized = plain(markdown or "")
    vacancy = any(term in normalized for term in (
        "vaga", "vagas", "oportunidade", "oportunidades", "processo seletivo", "estamos contratando",
    ))
    application = any(term in normalized for term in (
        "candidate-se", "candidatar", "curriculo", "requisitos", "salario",
        "beneficios", "experiencia", "inscricoes", "inscreva-se", "apply",
        "encaminhamento", "como se candidatar", "entrevista",
    ))
    return vacancy and application


def _looks_like_pdf(url: str, label: str = "", content_type: str = "") -> bool:
    try:
        parsed = urlsplit(url)
        path = parsed.path.lower()
        query = unquote(parsed.query).lower()
    except (TypeError, ValueError):
        return False
    label_norm = plain(label or "")
    return (
        path.endswith(".pdf") or ".pdf/" in path
        or "application/pdf" in (content_type or "").lower()
        or bool(re.search(r"\bpdf\b", label_norm))
        or bool(re.search(r"(?:filename|response-content-type|content-type)[^&]*(?:\.pdf|application/pdf|application%2fpdf)", query))
    )


def _html_anchor_candidates(raw_html: str):
    """Lê hrefs e rótulos do HTML bruto, incluindo link de botão PDF."""
    if not isinstance(raw_html, str) or not raw_html:
        return []
    pattern = re.compile(r"<a\b(?P<attrs>[^>]*)>(?P<body>.*?)</a\s*>", re.I | re.S)
    attr_pattern = re.compile(r'''([\w:-]+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))''', re.I)
    output = []
    for match in pattern.finditer(raw_html):
        attrs = {}
        for attr in attr_pattern.finditer(match.group("attrs") or ""):
            attrs[attr.group(1).casefold()] = unescape(attr.group(2) or attr.group(3) or attr.group(4) or "")
        href = attrs.get("href")
        if not href:
            continue
        body = re.sub(r"<[^>]+>", " ", match.group("body") or "")
        body = re.sub(r"\s+", " ", unescape(body)).strip()
        nearby = raw_html[max(0, match.start()-350):min(len(raw_html), match.end()+350)]
        nearby = re.sub(r"<[^>]+>", " ", nearby)
        nearby = re.sub(r"\s+", " ", unescape(nearby)).strip()
        label = " ".join(x for x in (body, attrs.get("title", ""), attrs.get("aria-label", ""), attrs.get("download", ""), nearby) if x)
        output.append({"url": href, "text": label[:1200], "contentType": attrs.get("type", "")})
    return output


def extract_official_pdf_links(markdown, links, base_url, *, limit=1, raw_html=None):
    if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
        return []
    candidates = []

    def add(raw_url, label="", content_type=""):
        if not isinstance(raw_url, str) or not raw_url.strip():
            return
        try:
            normalized = normalize_search_url(urljoin(base_url, unescape(raw_url.strip())))
        except (TypeError, ValueError):
            return
        if not is_official_employment_url(normalized) or not _looks_like_pdf(normalized, label, content_type):
            return
        rank_text = plain(f"{label} {normalized}")
        priority = 0 if any(x in rank_text for x in ("painel", "vagas", "emprego", "oportunidade", "sine", "fgtas")) else 1
        candidates.append((priority, normalized))

    if isinstance(links, dict):
        nested = links.get("links")
        links = nested if isinstance(nested, list) else [links]
    if isinstance(links, list):
        for item in links:
            if isinstance(item, str):
                add(item)
            elif isinstance(item, dict):
                add(item.get("url") or item.get("href") or item.get("link"), item.get("text") or item.get("title") or item.get("name") or "", item.get("contentType") or item.get("type") or "")
    if isinstance(markdown, str):
        for match in _MARKDOWN_LINK.finditer(markdown):
            add(match.group(2), match.group(1))
    for item in _html_anchor_candidates(raw_html or ""):
        add(item["url"], item.get("text", ""), item.get("contentType", ""))

    output, seen = [], set()
    for _, url in sorted(candidates, key=lambda x: x[0]):
        if url not in seen:
            seen.add(url)
            output.append(url)
            if len(output) >= limit:
                break
    return output


def extract_employment_article_links(markdown, links, base_url, municipality, *, limit=1, raw_html=None):
    """Busca matéria de vagas vinculada, mantendo-se estritamente no mesmo host."""
    if isinstance(limit, bool) or not isinstance(limit, int) or not 0 < limit <= 2:
        return []
    try:
        base = urlsplit(base_url)
        base_url_normalized = normalize_search_url(base_url)
    except (TypeError, ValueError):
        return []
    base_host = (base.hostname or "").lower().rstrip(".")
    if base.scheme.lower() != "https" or not base_host:
        return []
    city = plain(municipality or "")
    cues = ("vaga", "vagas", "emprego", "empregos", "sine", "fgtas", "contrata", "selecao", "oportunidade")
    candidates = []

    def add(raw_url, label=""):
        if not isinstance(raw_url, str) or not raw_url.strip():
            return
        try:
            normalized = normalize_search_url(urljoin(base_url, unescape(raw_url.strip())))
            parsed = urlsplit(normalized)
        except (TypeError, ValueError):
            return
        host = (parsed.hostname or "").lower().rstrip(".")
        if (parsed.scheme.lower() != "https" or host != base_host or parsed.username or parsed.password
                or parsed.port not in (None, 443) or normalized == base_url_normalized
                or _looks_like_pdf(normalized)):
            return
        text = plain(f"{label} {parsed.path}")
        if not any(cue in text for cue in cues) or (city and city not in text):
            return
        priority = 0 if re.search(r"\b(auxiliar|assistente|analista|operador|motorista|vendedor|atendente|tecnico|gerente)\b", text) else 1
        candidates.append((priority, normalized))

    if isinstance(links, dict):
        nested = links.get("links")
        links = nested if isinstance(nested, list) else [links]
    if isinstance(links, list):
        for item in links:
            if isinstance(item, str):
                add(item)
            elif isinstance(item, dict):
                add(item.get("url") or item.get("href") or item.get("link"), item.get("text") or item.get("title") or item.get("name") or "")
    if isinstance(markdown, str):
        for match in _MARKDOWN_LINK.finditer(markdown):
            add(match.group(2), match.group(1))
    for item in _html_anchor_candidates(raw_html or ""):
        add(item["url"], item.get("text", ""))

    output, seen = [], set()
    for _, url in sorted(candidates, key=lambda x: x[0]):
        if url not in seen:
            seen.add(url)
            output.append(url)
            if len(output) >= limit:
                break
    return output


class OriginalPageVerifier:
    """Firecrawl Scrape com orçamento rígido; nenhuma escrita de dados."""
    def __init__(self, api_key=None, *, max_pages=DEFAULT_MAX_PAGES, min_interval_seconds=DEFAULT_MIN_INTERVAL_SECONDS,
                 timeout=25.0, client_factory=None, sleep_fn=None):
        import os
        self.api_key = (api_key if api_key is not None else os.getenv("FIRECRAWL_API_KEY", "")).strip()
        if isinstance(max_pages, bool) or not isinstance(max_pages, int) or not 0 <= max_pages <= DEFAULT_MAX_PAGES:
            raise ValueError(f"max_pages deve ficar entre 0 e {DEFAULT_MAX_PAGES}.")
        if isinstance(min_interval_seconds, bool) or not isinstance(min_interval_seconds, (int, float)) or min_interval_seconds < 0:
            raise ValueError("min_interval_seconds deve ser não negativo.")
        self.max_pages = max_pages
        self.min_interval_seconds = float(min_interval_seconds)
        self.timeout = float(timeout)
        self.client_factory = client_factory or httpx.Client
        self.sleep_fn = sleep_fn or time.sleep
        self.calls_made = 0
        self.pdf_documents_read = 0
        self.linked_article_pages_read = 0
        self.quota_exhausted = False
        self.disabled_reason = None
        self._last_call_at = None

    @property
    def usage(self):
        return {
            "calls_made": self.calls_made,
            "max_pages": self.max_pages,
            "pdf_documents_read": self.pdf_documents_read,
            "linked_article_pages_read": self.linked_article_pages_read,
            "pdf_max_pages_per_document": PDF_MAX_PAGES,
            "quota_exhausted": self.quota_exhausted,
            "disabled_reason": self.disabled_reason,
        }

    def _scrape(self, url, *, is_pdf=False):
        if self.calls_made >= self.max_pages:
            return {"status": "skipped_page_limit", "error": None}
        if self._last_call_at is not None and self.min_interval_seconds:
            remaining = self.min_interval_seconds - (time.monotonic() - self._last_call_at)
            if remaining > 0:
                self.sleep_fn(remaining)
        self.calls_made += 1
        self._last_call_at = time.monotonic()
        try:
            with self.client_factory(timeout=self.timeout, follow_redirects=False, trust_env=False) as client:
                response = client.post(
                    FIRECRAWL_SCRAPE_ENDPOINT,
                    headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
                    json={
                        "url": url,
                        "formats": ["markdown"] if is_pdf or _looks_like_pdf(url) else ["markdown", "links", "rawHtml"],
                        "onlyMainContent": True,
                        "timeout": 15000,
                        "parsers": [{"type": "pdf", "mode": "auto", "maxPages": PDF_MAX_PAGES}],
                    },
                )
        except httpx.TimeoutException:
            return {"status": "unavailable", "error": "timeout"}
        except httpx.RequestError:
            return {"status": "unavailable", "error": "request_error"}
        status = getattr(response, "status_code", 0)
        if status in (402, 429):
            self.quota_exhausted = True
            self.disabled_reason = f"HTTP_{status}"
            return {"status": "unavailable", "error": self.disabled_reason}
        if status in (401, 403):
            self.disabled_reason = f"HTTP_{status}"
            return {"status": "unavailable", "error": self.disabled_reason}
        if status < 200 or status >= 300:
            return {"status": "unavailable", "error": f"HTTP_{status}"}
        try:
            payload = response.json()
        except (TypeError, ValueError):
            return {"status": "unavailable", "error": "invalid_json"}
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict) or payload.get("success") is False:
            return {"status": "unavailable", "error": "invalid_response"}
        markdown = data.get("markdown")
        if not isinstance(markdown, str) or not markdown.strip():
            return {"status": "unavailable", "error": "empty_page"}
        metadata = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
        return {
            "status": "fetched", "markdown": markdown, "metadata": metadata,
            "links": data.get("links"), "raw_html": data.get("rawHtml") or data.get("html") or "",
            "page_title": metadata.get("title") or data.get("title"),
            "source_http_status": metadata.get("statusCode"),
        }

    def verify(self, url, *, purpose, municipality, state):
        result = {
            "status": "skipped", "purpose": purpose, "url": url,
            "page_title": None, "source_http_status": None,
            "publication_date": None, "publication_date_source": "original_page_not_checked",
            "vacancy_signals": False, "city_evidence": [],
            "pdf_documents_checked": [], "linked_article_pages_checked": [],
            "page_text": "", "error": None,
        }
        if not self.api_key:
            result["status"] = "skipped_no_api_key"
            return result
        if self.disabled_reason:
            result.update(status="skipped_provider_unavailable", error=self.disabled_reason)
            return result
        if self.calls_made >= self.max_pages:
            result["status"] = "skipped_page_limit"
            return result
        try:
            normalized_url = normalize_search_url(url)
            parsed = urlsplit(normalized_url)
            if parsed.scheme.lower() != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.port not in (None, 443):
                raise ValueError("URL HTTPS pública inválida")
        except (TypeError, ValueError):
            result.update(status="skipped_invalid_url", error="URL HTTPS pública inválida.")
            return result

        page = self._scrape(normalized_url)
        if page.get("status") != "fetched":
            result.update(status=page.get("status", "unavailable"), error=page.get("error"))
            return result
        main_markdown = page["markdown"][:MAX_MARKDOWN_CHARS]
        combined_parts = [main_markdown]
        metadata_sources = [page.get("metadata") or {}]
        pdf_documents, article_pages = [], []

        page_is_pdf = _looks_like_pdf(normalized_url, content_type=str((page.get("metadata") or {}).get("contentType") or ""))
        if purpose == "official_employment_source" and not page_is_pdf:
            pdf_urls = extract_official_pdf_links(
                main_markdown, page.get("links"), normalized_url,
                limit=MAX_PDF_DOCUMENTS_PER_OFFICIAL_PAGE, raw_html=page.get("raw_html"),
            )
            for pdf_url in pdf_urls:
                if self.calls_made >= self.max_pages or self.disabled_reason:
                    break
                pdf_page = self._scrape(pdf_url, is_pdf=True)
                if pdf_page.get("status") != "fetched":
                    pdf_documents.append({"url": pdf_url, "status": pdf_page.get("status", "unavailable"), "error": pdf_page.get("error")})
                    continue
                pdf_text = (pdf_page.get("markdown") or "")[:MAX_PDF_MARKDOWN_CHARS]
                if not pdf_text.strip():
                    pdf_documents.append({"url": pdf_url, "status": "empty_page", "error": "empty_page"})
                    continue
                self.pdf_documents_read += 1
                combined_parts.append("\n\n# Documento PDF oficial: " + str(pdf_page.get("page_title") or pdf_url) + "\n\n" + pdf_text)
                if pdf_page.get("metadata"):
                    metadata_sources.append(pdf_page["metadata"])
                pdf_documents.append({"url": pdf_url, "status": "fetched", "page_title": pdf_page.get("page_title")})

        if purpose == "employment_roundup":
            article_urls = extract_employment_article_links(
                main_markdown, page.get("links"), normalized_url, municipality,
                limit=MAX_ARTICLE_PAGES_PER_ROUNDUP, raw_html=page.get("raw_html"),
            )
            for article_url in article_urls:
                if self.calls_made >= self.max_pages or self.disabled_reason:
                    break
                article = self._scrape(article_url)
                if article.get("status") != "fetched":
                    article_pages.append({"url": article_url, "status": article.get("status", "unavailable"), "error": article.get("error")})
                    continue
                article_text = (article.get("markdown") or "")[:MAX_PDF_MARKDOWN_CHARS]
                if not article_text.strip():
                    article_pages.append({"url": article_url, "status": "empty_page", "error": "empty_page"})
                    continue
                self.linked_article_pages_read += 1
                combined_parts.append("\n\n# Matéria de emprego vinculada: " + str(article.get("page_title") or article_url) + "\nURL: " + article_url + "\n\n" + article_text)
                if article.get("metadata"):
                    metadata_sources.append(article["metadata"])
                article_pages.append({"url": article_url, "status": "fetched", "page_title": article.get("page_title")})

        combined = "\n\n".join(combined_parts)[:MAX_MARKDOWN_CHARS + MAX_PDF_MARKDOWN_CHARS]
        published, date_source = extract_original_page_publication_date(combined, metadata_sources)
        result.update(
            status="fetched", page_title=page.get("page_title"),
            source_http_status=page.get("source_http_status"),
            publication_date=published.isoformat() if published else None,
            publication_date_source=date_source,
            vacancy_signals=has_vacancy_signals(combined),
            city_evidence=extract_city_evidence(combined, municipality, state),
            pdf_documents_checked=pdf_documents,
            linked_article_pages_checked=article_pages,
            page_text=combined, error=None,
        )
        return result
