"""Leitura limitada e somente leitura de páginas originais do piloto municipal.

Usa a API Firecrawl Scrape v2. Melhora a leitura de datas brasileiras, reúne
provas de cidade/UF em linhas próximas e lê até um PDF oficial vinculado a cada
página oficial de emprego. Não grava dados nem segue links fora de domínios
oficiais permitidos; todas as leituras consomem o limite por execução.
"""

from __future__ import annotations

import re
import time
from urllib.parse import urljoin, urlsplit

import httpx

from app.discovery_quality import UF_NAMES, extract_publication_date, plain
from app.search_engine import normalize_search_url

FIRECRAWL_SCRAPE_ENDPOINT = "https://api.firecrawl.dev/v2/scrape"
DEFAULT_MAX_PAGES = 10
DEFAULT_MIN_INTERVAL_SECONDS = 6.2
MAX_MARKDOWN_CHARS = 40000
MAX_PDF_MARKDOWN_CHARS = 30000
PDF_MAX_PAGES = 6
MAX_PDF_DOCUMENTS_PER_OFFICIAL_PAGE = 1
CITY_CONTEXT_LINE_DISTANCE = 2

# Datas só são aceitas quando aparecem associadas a um rótulo explícito de
# publicação/divulgação/atualização. Prazos de inscrição não viram publicação.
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

_MONTH_ABBREVIATIONS = {
    "jan": 1, "janeiro": 1,
    "fev": 2, "fevereiro": 2,
    "mar": 3, "marco": 3,
    "abr": 4, "abril": 4,
    "mai": 5, "maio": 5,
    "jun": 6, "junho": 6,
    "jul": 7, "julho": 7,
    "ago": 8, "agosto": 8,
    "set": 9, "setembro": 9,
    "out": 10, "outubro": 10,
    "nov": 11, "novembro": 11,
    "dez": 12, "dezembro": 12,
}

_METADATA_PUBLICATION_KEYS = {
    "dateposted",
    "datepublished",
    "publishedtime",
    "published_time",
    "publishedat",
    "published_at",
    "published_date",
    "article:published_time",
    "og:published_time",
}

_MARKDOWN_LINK = re.compile(r"\[([^\]]{0,240})\]\((https?://[^)\s]+|/[^)\s]+)\)")


def is_official_employment_url(url: str) -> bool:
    """Aceita somente URLs HTTPS de domínios governamentais brasileiros."""
    try:
        normalized = normalize_search_url(url)
        parsed = urlsplit(normalized)
        host = (parsed.hostname or "").lower().rstrip(".")
        if parsed.scheme.lower() != "https" or parsed.username or parsed.password:
            return False
        if parsed.port not in (None, 443):
            return False
    except (TypeError, ValueError):
        return False
    return host == "gov.br" or host.endswith(".gov.br")


def _extract_date_value(value: str):
    """Reconhece ISO, DD/MM/AAAA, DD-MM-AAAA e mês abreviado em português."""
    if not isinstance(value, str) or not value.strip():
        return None
    found = extract_publication_date(value)
    if found:
        return found

    normalized = plain(value).replace(".", " ")
    month_names = "|".join(
        re.escape(name) for name in sorted(_MONTH_ABBREVIATIONS, key=len, reverse=True)
    )
    match = re.search(
        rf"\b(\d{{1,2}})\s+(?:de\s+)?({month_names})\s+(?:de\s+)?(20\d{{2}})\b",
        normalized,
    )
    if match:
        from datetime import date

        try:
            return date(int(match.group(3)), _MONTH_ABBREVIATIONS[match.group(2)], int(match.group(1)))
        except ValueError:
            return None

    # O parser compartilhado aceita barra e ponto, mas não hífen no formato
    # brasileiro. Não interpretar datas curtas sem ano completo.
    match = re.search(r"\b(\d{1,2})-(\d{1,2})-(20\d{2})\b", value)
    if match:
        from datetime import date

        try:
            return date(int(match.group(3)), int(match.group(2)), int(match.group(1)))
        except ValueError:
            return None
    return None


def _metadata_date_values(metadata, *, depth=0):
    """Percorre metadados Firecrawl/JSON-LD sem aceitar campos genéricos de data."""
    if depth > 4:
        return
    if isinstance(metadata, dict):
        for key, value in metadata.items():
            key_normalized = str(key).strip().casefold()
            if key_normalized in _METADATA_PUBLICATION_KEYS:
                if isinstance(value, str) and value.strip() and len(value.strip()) <= 100:
                    yield value.strip()
            if isinstance(value, (dict, list, tuple)):
                yield from _metadata_date_values(value, depth=depth + 1)
    elif isinstance(metadata, (list, tuple)):
        for value in metadata:
            if isinstance(value, (dict, list, tuple)):
                yield from _metadata_date_values(value, depth=depth + 1)


def extract_original_page_publication_date(markdown: str, metadata: dict | list | None = None):
    """Extrai data declarada na própria página ou nos metadados originais."""
    for value in _metadata_date_values(metadata):
        found = _extract_date_value(value)
        if found:
            return found, "original_page_metadata"

    text = markdown if isinstance(markdown, str) else ""
    lines = [line.strip() for line in text.splitlines()]
    for index, line in enumerate(lines):
        match = _PUBLICATION_LABEL.search(line)
        if not match:
            continue
        found = _extract_date_value(match.group(1))
        if found:
            return found, "original_page_text"

        # Alguns painéis e páginas oficiais deixam o rótulo numa linha e a
        # data na seguinte. Procurar somente nas duas linhas imediatamente
        # posteriores; não varrer o restante da página e capturar prazo de vaga.
        for next_line in lines[index + 1:index + 3]:
            if not next_line:
                continue
            normalized_next = plain(next_line)
            if any(term in normalized_next for term in (
                "inscricoes ate", "prazo de inscricao", "encerramento das inscricoes",
                "candidaturas ate", "data limite",
            )):
                break
            found = _extract_date_value(next_line)
            if found:
                return found, "original_page_text"
    return None, "original_page_date_not_found"


def _state_mentioned(text: str, state: str) -> bool:
    normalized = plain(text)
    uf = (state or "").strip().upper()
    if not re.fullmatch(r"[A-Z]{2}", uf):
        return False
    if re.search(rf"\b{re.escape(uf)}\b", text, re.IGNORECASE):
        return True
    full_name = plain(UF_NAMES.get(uf, ""))
    return bool(full_name and re.search(rf"\b{re.escape(full_name)}\b", normalized))


def extract_city_evidence(
    markdown: str,
    municipality: str,
    state: str,
    *,
    limit: int = 5,
    max_line_distance: int = CITY_CONTEXT_LINE_DISTANCE,
):
    """Retorna contexto curto quando cidade e UF aparecem na mesma região.

    Aceita tabela/PDF que separem município e UF em linhas consecutivas, mas
    não combina menções distantes no documento inteiro.
    """
    if not isinstance(markdown, str) or not municipality or not state:
        return []
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        return []
    if (
        isinstance(max_line_distance, bool)
        or not isinstance(max_line_distance, int)
        or not 0 <= max_line_distance <= 4
    ):
        return []

    city_token = plain(municipality)
    # Preservar linhas vazias como separadores de parágrafo/seção. Assim uma
    # menção à cidade no início da página não é combinada com a UF no rodapé.
    lines = [line.strip() for line in markdown.splitlines()]
    city_positions = [
        index for index, line in enumerate(lines)
        if line and re.search(rf"\b{re.escape(city_token)}\b", plain(line))
    ]
    if not city_positions:
        return []

    evidence = []
    seen = set()
    for city_index in city_positions:
        start = max(0, city_index - max_line_distance)
        end = min(len(lines), city_index + max_line_distance + 1)
        for state_index in range(start, end):
            if not lines[state_index] or not _state_mentioned(lines[state_index], state):
                continue
            low, high = sorted((city_index, state_index))
            if any(not lines[position] for position in range(low + 1, high)):
                continue
            context = " | ".join(lines[low:high + 1])
            item = context[:500]
            key = plain(item)
            if key in seen:
                continue
            seen.add(key)
            evidence.append(item)
            break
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
        "inscreva-se", "apply", "encaminhamento",
    ))
    return vacancy and application


def _looks_like_pdf(url: str, label: str = "", content_type: str = "") -> bool:
    try:
        path = urlsplit(url).path.lower()
    except (TypeError, ValueError):
        return False
    return (
        path.endswith(".pdf")
        or ".pdf/" in path
        or "application/pdf" in (content_type or "").lower()
        or bool(re.search(r"\bpdf\b", plain(label)))
    )


def extract_official_pdf_links(markdown: str, links, base_url: str, *, limit: int = 1):
    """Extrai poucos PDFs explicitamente ligados por uma página oficial."""
    if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
        return []
    candidates = []

    def add_candidate(raw_url, label="", content_type=""):
        if not isinstance(raw_url, str) or not raw_url.strip():
            return
        absolute = urljoin(base_url, raw_url.strip())
        try:
            normalized = normalize_search_url(absolute)
        except (TypeError, ValueError):
            return
        if not is_official_employment_url(normalized):
            return
        if not _looks_like_pdf(normalized, label, content_type):
            return
        ranking_text = plain(f"{label} {normalized}")
        priority = 0 if any(term in ranking_text for term in (
            "painel", "vagas", "emprego", "oportunidade", "sine", "fgtas",
        )) else 1
        candidates.append((priority, normalized))

    if isinstance(links, list):
        for item in links:
            if isinstance(item, str):
                add_candidate(item)
            elif isinstance(item, dict):
                raw_url = item.get("url") or item.get("href") or item.get("link")
                label = item.get("text") or item.get("title") or item.get("name") or ""
                content_type = item.get("contentType") or item.get("type") or ""
                add_candidate(raw_url, str(label), str(content_type))

    if isinstance(markdown, str):
        for match in _MARKDOWN_LINK.finditer(markdown):
            add_candidate(match.group(2), match.group(1))

    unique = []
    seen = set()
    for _, url in sorted(candidates, key=lambda item: item[0]):
        if url in seen:
            continue
        seen.add(url)
        unique.append(url)
        if len(unique) >= max(0, limit):
            break
    return unique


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
        self.pdf_documents_read = 0
        self.quota_exhausted = False
        self.disabled_reason = None
        self._last_call_at = None

    @property
    def usage(self):
        return {
            "calls_made": self.calls_made,
            "max_pages": self.max_pages,
            "pdf_documents_read": self.pdf_documents_read,
            "pdf_max_pages_per_document": PDF_MAX_PAGES,
            "quota_exhausted": self.quota_exhausted,
            "disabled_reason": self.disabled_reason,
        }

    def _scrape(self, url: str) -> dict:
        """Faz uma chamada Firecrawl e devolve conteúdo sem expor credenciais."""
        if self.calls_made >= self.max_pages:
            return {"status": "skipped_page_limit", "error": None}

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
                        "url": url,
                        "formats": ["markdown", "links"],
                        "onlyMainContent": True,
                        "timeout": 15000,
                        "parsers": [{
                            "type": "pdf",
                            "mode": "auto",
                            "maxPages": PDF_MAX_PAGES,
                        }],
                    },
                )
        except httpx.TimeoutException:
            return {"status": "unavailable", "error": "timeout"}
        except httpx.RequestError:
            return {"status": "unavailable", "error": "request_error"}

        status_code = getattr(response, "status_code", 0)
        if status_code in (402, 429):
            self.quota_exhausted = True
            self.disabled_reason = f"HTTP_{status_code}"
            return {"status": "unavailable", "error": self.disabled_reason}
        if status_code in (401, 403):
            self.disabled_reason = f"HTTP_{status_code}"
            return {"status": "unavailable", "error": self.disabled_reason}
        if status_code < 200 or status_code >= 300:
            return {"status": "unavailable", "error": f"HTTP_{status_code}"}

        try:
            payload = response.json()
        except (TypeError, ValueError):
            return {"status": "unavailable", "error": "invalid_json"}
        if not isinstance(payload, dict) or payload.get("success") is False:
            return {"status": "unavailable", "error": "invalid_response"}

        data = payload.get("data")
        if not isinstance(data, dict):
            return {"status": "unavailable", "error": "missing_data"}
        markdown = data.get("markdown")
        if not isinstance(markdown, str) or not markdown.strip():
            return {"status": "unavailable", "error": "empty_page"}

        metadata = data.get("metadata")
        if not isinstance(metadata, dict):
            metadata = {}
        return {
            "status": "fetched",
            "markdown": markdown,
            "metadata": metadata,
            "links": data.get("links"),
            "page_title": metadata.get("title") or data.get("title"),
            "source_http_status": metadata.get("statusCode"),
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
            "pdf_documents_checked": [],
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
            parsed = urlsplit(normalized_url)
            if parsed.scheme.lower() != "https" or not parsed.hostname:
                raise ValueError("URL não HTTPS")
        except (TypeError, ValueError):
            result["status"] = "skipped_invalid_url"
            result["error"] = "URL HTTPS pública inválida."
            return result

        page = self._scrape(normalized_url)
        if page.get("status") != "fetched":
            result.update(status=page.get("status", "unavailable"), error=page.get("error"))
            return result

        main_markdown = (page.get("markdown") or "")[:MAX_MARKDOWN_CHARS]
        combined_parts = [main_markdown]
        metadata_sources = [page.get("metadata") or {}]
        pdf_documents = []

        # O PDF é aberto apenas quando a origem consultada é um serviço oficial
        # de emprego. O alvo também precisa ser HTTPS e terminar em domínio gov.br.
        page_is_pdf = _looks_like_pdf(
            normalized_url,
            content_type=str((page.get("metadata") or {}).get("contentType") or ""),
        )
        if purpose == "official_employment_source" and not page_is_pdf:
            pdf_urls = extract_official_pdf_links(
                main_markdown,
                page.get("links"),
                normalized_url,
                limit=MAX_PDF_DOCUMENTS_PER_OFFICIAL_PAGE,
            )
            for pdf_url in pdf_urls:
                if self.calls_made >= self.max_pages or self.disabled_reason:
                    break
                pdf_page = self._scrape(pdf_url)
                if pdf_page.get("status") != "fetched":
                    pdf_documents.append({
                        "url": pdf_url,
                        "status": pdf_page.get("status", "unavailable"),
                        "error": pdf_page.get("error"),
                    })
                    continue
                pdf_markdown = (pdf_page.get("markdown") or "")[:MAX_PDF_MARKDOWN_CHARS]
                if not pdf_markdown.strip():
                    continue
                self.pdf_documents_read += 1
                combined_parts.append(
                    "\n\n# Documento PDF oficial: "
                    + str(pdf_page.get("page_title") or pdf_url)
                    + "\n\n"
                    + pdf_markdown
                )
                if pdf_page.get("metadata"):
                    metadata_sources.append(pdf_page["metadata"])
                pdf_documents.append({
                    "url": pdf_url,
                    "status": "fetched",
                    "page_title": pdf_page.get("page_title"),
                })

        combined_markdown = "\n\n".join(combined_parts)[:MAX_MARKDOWN_CHARS + MAX_PDF_MARKDOWN_CHARS]
        published, date_source = extract_original_page_publication_date(
            combined_markdown,
            metadata_sources,
        )
        result.update(
            status="fetched",
            page_title=page.get("page_title"),
            source_http_status=page.get("source_http_status"),
            publication_date=published.isoformat() if published else None,
            publication_date_source=date_source,
            vacancy_signals=has_vacancy_signals(combined_markdown),
            city_evidence=extract_city_evidence(combined_markdown, municipality, state),
            pdf_documents_checked=pdf_documents,
            page_text=combined_markdown,
            error=None,
        )
        return result
