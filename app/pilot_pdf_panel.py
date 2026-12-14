"""Leitura limitada de painéis oficiais de vagas em PDF (somente leitura).

Este módulo não grava em banco, fila ou candidatos. Registros extraídos ficam
sempre em revisão até que as evidências individuais sejam confirmadas.
"""
from __future__ import annotations

from datetime import date
from io import BytesIO
import re
from html import unescape
from urllib.parse import urljoin, urlsplit, urldefrag

import httpx

MAX_HTML_BYTES = 2_000_000
MAX_PDF_BYTES = 15_000_000
MAX_PDF_PAGES = 12
MAX_PDF_TEXT_CHARS = 50_000
MAX_RECORDS = 300
MAX_REDIRECTS = 3
MAX_PANEL_AGE_DAYS = 7
USER_AGENT = "BuscaVagasPilot/0.3"


def _is_official_https_url(url: str) -> bool:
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


def _normalise_url(base_url: str, raw_url: str) -> str | None:
    if not isinstance(raw_url, str) or not raw_url.strip():
        return None
    try:
        url = urldefrag(urljoin(base_url, unescape(raw_url.strip())))[0]
        parsed = urlsplit(url)
        if parsed.scheme.lower() != "https" or not parsed.hostname:
            return None
        if parsed.username or parsed.password or parsed.port not in (None, 443):
            return None
        return url
    except (TypeError, ValueError):
        return None


def _looks_like_pdf(url: str, label: str = "", content_type: str = "") -> bool:
    try:
        parsed = urlsplit(url)
    except (TypeError, ValueError):
        return False
    text = unescape(label or "").casefold()
    query = (parsed.query or "").casefold()
    return (
        parsed.path.casefold().endswith(".pdf")
        or "application/pdf" in (content_type or "").casefold()
        or bool(re.search(r"\bpdf\b", text))
        or bool(re.search(r"(?:filename|content-type)[^&]*(?:\.pdf|application/pdf)", query))
    )


def _anchor_links(raw_html: str) -> list[dict]:
    if not isinstance(raw_html, str) or not raw_html:
        return []
    anchor_re = re.compile(r"<a\b(?P<attrs>[^>]*)>(?P<body>.*?)</a\s*>", re.I | re.S)
    attr_re = re.compile(r'''([\w:-]+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))''', re.I)
    found = []
    for match in anchor_re.finditer(raw_html):
        attrs = {}
        for item in attr_re.finditer(match.group("attrs") or ""):
            attrs[item.group(1).casefold()] = unescape(
                item.group(2) or item.group(3) or item.group(4) or ""
            )
        href = attrs.get("href")
        if not href:
            continue
        body = re.sub(r"<[^>]+>", " ", match.group("body") or "")
        body = re.sub(r"\s+", " ", unescape(body)).strip()
        nearby = raw_html[max(0, match.start() - 250):min(len(raw_html), match.end() + 250)]
        nearby = re.sub(r"<[^>]+>", " ", nearby)
        nearby = re.sub(r"\s+", " ", unescape(nearby)).strip()
        label = " ".join(
            item for item in (
                body, attrs.get("title", ""), attrs.get("aria-label", ""),
                attrs.get("download", ""), nearby,
            ) if item
        )
        found.append({
            "url": href,
            "label": label[:1400],
            "content_type": attrs.get("type", ""),
        })
    return found


def extract_gov_pdf_links(
    markdown: str, links, base_url: str, *, raw_html: str = "", limit: int = 1
) -> list[str]:
    """Extrai links PDF governamentais de Markdown, links do scraper e HTML bruto."""
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        return []
    candidates = []

    def add(raw_url, label="", content_type=""):
        url = _normalise_url(base_url, raw_url)
        if not url or not _is_official_https_url(url) or not _looks_like_pdf(url, label, content_type):
            return
        ranking_text = f"{label} {url}".casefold()
        priority = 0 if any(
            term in ranking_text for term in ("painel", "vagas", "emprego", "sine", "fgtas")
        ) else 1
        candidates.append((priority, url))

    if isinstance(links, dict):
        links = links.get("links") if isinstance(links.get("links"), list) else [links]
    if isinstance(links, list):
        for item in links:
            if isinstance(item, str):
                add(item)
            elif isinstance(item, dict):
                add(
                    item.get("url") or item.get("href") or item.get("link"),
                    item.get("text") or item.get("title") or item.get("name") or "",
                    item.get("contentType") or item.get("type") or "",
                )
    if isinstance(markdown, str):
        for match in re.finditer(
            r"\[([^\]]{0,500})\]\((https?://[^)\s]+|/[^)\s]+)\)", markdown
        ):
            add(match.group(2), match.group(1))
    for item in _anchor_links(raw_html):
        add(item["url"], item.get("label", ""), item.get("content_type", ""))

    result, seen = [], set()
    for _, url in sorted(candidates, key=lambda item: item[0]):
        if url not in seen:
            seen.add(url)
            result.append(url)
            if len(result) >= limit:
                break
    return result


def _get_limited_bytes(
    url: str, *, max_bytes: int, timeout: float = 20.0, client_factory=None
) -> dict:
    """Baixa conteúdo .gov.br com limites de tamanho e redirecionamento seguro."""
    if not _is_official_https_url(url):
        return {
            "status": "rejected_url", "content": b"", "error": "non_official_host",
            "final_url": None, "redirects_followed": 0,
        }
    factory = client_factory or httpx.Client
    current_url = url
    redirects_followed = 0
    try:
        with factory(timeout=timeout, follow_redirects=False, trust_env=False) as client:
            for redirect_number in range(MAX_REDIRECTS + 1):
                with client.stream(
                    "GET", current_url,
                    headers={"User-Agent": USER_AGENT, "Accept": "*/*"},
                ) as response:
                    status = getattr(response, "status_code", 0)
                    if status in {301, 302, 303, 307, 308}:
                        location = (getattr(response, "headers", {}) or {}).get("location")
                        if not location:
                            return {
                                "status": "unavailable", "content": b"",
                                "error": "redirect_without_location",
                                "final_url": current_url,
                                "redirects_followed": redirects_followed,
                            }
                        if redirect_number >= MAX_REDIRECTS:
                            return {
                                "status": "unavailable", "content": b"",
                                "error": "redirect_limit",
                                "final_url": current_url,
                                "redirects_followed": redirects_followed,
                            }
                        target = _normalise_url(current_url, location)
                        if not target or not _is_official_https_url(target):
                            return {
                                "status": "rejected_redirect", "content": b"",
                                "error": "redirect_to_non_official_host",
                                "final_url": current_url,
                                "redirects_followed": redirects_followed,
                            }
                        current_url = target
                        redirects_followed += 1
                        continue

                    if status != 200:
                        return {
                            "status": "unavailable", "content": b"",
                            "error": f"HTTP_{status}", "final_url": current_url,
                            "redirects_followed": redirects_followed,
                        }
                    headers = getattr(response, "headers", {}) or {}
                    length = headers.get("content-length")
                    if length:
                        try:
                            if int(length) > max_bytes:
                                return {
                                    "status": "too_large", "content": b"",
                                    "error": "content_length_limit", "final_url": current_url,
                                    "redirects_followed": redirects_followed,
                                }
                        except (TypeError, ValueError):
                            pass
                    body = bytearray()
                    for chunk in response.iter_bytes():
                        body.extend(chunk)
                        if len(body) > max_bytes:
                            return {
                                "status": "too_large", "content": b"",
                                "error": "stream_size_limit", "final_url": current_url,
                                "redirects_followed": redirects_followed,
                            }
                    return {
                        "status": "fetched", "content": bytes(body), "error": None,
                        "final_url": current_url,
                        "redirects_followed": redirects_followed,
                    }
    except httpx.TimeoutException:
        return {
            "status": "unavailable", "content": b"", "error": "timeout",
            "final_url": current_url, "redirects_followed": redirects_followed,
        }
    except Exception:
        return {
            "status": "unavailable", "content": b"", "error": "request_error",
            "final_url": current_url, "redirects_followed": redirects_followed,
        }
    return {
        "status": "unavailable", "content": b"", "error": "request_error",
        "final_url": current_url, "redirects_followed": redirects_followed,
    }


def fetch_official_html(url: str, *, timeout: float = 20.0, client_factory=None) -> str:
    """Busca HTML .gov.br limitado, com redirecionamentos apenas para .gov.br."""
    response = _get_limited_bytes(
        url, max_bytes=MAX_HTML_BYTES, timeout=timeout, client_factory=client_factory
    )
    body = response.get("content") or b""
    if response.get("status") != "fetched" or not body or body.startswith(b"%PDF-"):
        return ""
    return body.decode("utf-8", errors="replace")


def _parse_date(text: str) -> date | None:
    if not isinstance(text, str):
        return None
    match = re.search(r"\b(\d{1,2})/(\d{1,2})/(20\d{2})\b", text)
    if match:
        try:
            return date(int(match.group(3)), int(match.group(2)), int(match.group(1)))
        except ValueError:
            return None
    months = {
        "janeiro": 1, "fevereiro": 2, "março": 3, "marco": 3, "abril": 4,
        "maio": 5, "junho": 6, "julho": 7, "agosto": 8, "setembro": 9,
        "outubro": 10, "novembro": 11, "dezembro": 12,
    }
    match = re.search(
        r"\b(\d{1,2})\s+de\s+([a-zç]+)\s+de\s+(20\d{2})\b",
        text.casefold(),
    )
    if match and match.group(2) in months:
        try:
            return date(int(match.group(3)), months[match.group(2)], int(match.group(1)))
        except ValueError:
            return None
    return None


def extract_panel_reference_date(text: str) -> str | None:
    """Obtém a data de validade do painel, não a data de publicação da página."""
    head = (text or "")[:7000]
    patterns = (
        r"\bvagas?\b.{0,140}?\b(?:para|do\s+dia)\s+(?:o\s+dia\s+)?"
        r"(\d{1,2}/\d{1,2}/20\d{2}|\d{1,2}\s+de\s+[a-zç]+\s+de\s+20\d{2})",
        r"^\s*(\d{1,2}/\d{1,2}/20\d{2})\b",
    )
    for pattern in patterns:
        match = re.search(pattern, head, re.I | re.M | re.S)
        if match:
            found = _parse_date(match.group(1))
            if found:
                return found.isoformat()
    return None


def assess_panel_reference_date(
    panel_date: str | None, *, today: date | None = None,
    max_age_days: int = MAX_PANEL_AGE_DAYS,
) -> tuple[str, int | None]:
    """Marca painéis antigos/futuros sem promover vagas automaticamente."""
    if not panel_date:
        return "unknown", None
    try:
        parsed = date.fromisoformat(panel_date)
    except (TypeError, ValueError):
        return "unknown", None
    reference = today or date.today()
    age = (reference - parsed).days
    if age < -1:
        return "future", age
    if age > max_age_days:
        return "stale", age
    return "current", age


def extract_pdf_text(content: bytes) -> dict:
    """Usa pypdf e pdfplumber como fallback; não usa OCR."""
    if not isinstance(content, (bytes, bytearray)) or not bytes(content).startswith(b"%PDF-"):
        return {"text": "", "parser": None, "pages_read": 0}
    data = bytes(content)
    pieces, parser, pages_read = [], None, 0
    try:
        from pypdf import PdfReader
        reader = PdfReader(BytesIO(data), strict=False)
        for page in reader.pages[:MAX_PDF_PAGES]:
            value = page.extract_text() or ""
            if value.strip():
                pieces.append(value)
            pages_read += 1
        if pieces:
            parser = "pypdf"
    except Exception:
        pieces, pages_read = [], 0
    if not pieces:
        try:
            import pdfplumber
            with pdfplumber.open(BytesIO(data)) as pdf:
                for page in pdf.pages[:MAX_PDF_PAGES]:
                    value = page.extract_text() or ""
                    if value.strip():
                        pieces.append(value)
                    pages_read += 1
            if pieces:
                parser = "pdfplumber"
        except Exception:
            pieces, pages_read = [], 0
    return {
        "text": "\n\n".join(pieces)[:MAX_PDF_TEXT_CHARS],
        "parser": parser,
        "pages_read": pages_read,
    }


def _city_state_evidence_text(block: str, municipality: str, state: str) -> str | None:
    city = re.sub(r"\s+", " ", municipality or "").strip()
    uf = (state or "").strip().upper()
    lines = [line.strip() for line in (block or "").splitlines() if line.strip()]
    for index, line in enumerate(lines):
        if city and re.search(rf"\b{re.escape(city)}\b", line, re.I):
            context_lines = lines[max(0, index - 1):min(len(lines), index + 2)]
            context = " | ".join(context_lines)
            if re.search(rf"\b{re.escape(uf)}\b", context, re.I):
                return context[:350]
    return None


def _city_state_evidence(block: str, municipality: str, state: str) -> bool:
    return _city_state_evidence_text(block, municipality, state) is not None


def _panel_header_evidence(text: str, municipality: str, state: str) -> str | None:
    """Localidade do cabeçalho pode valer para as linhas sem endereço próprio."""
    first_code = re.search(r"(?<!\d)\d{7}\s*[-–—]\s*", text or "")
    header = (text or "")[:first_code.start() if first_code else 3500]
    return _city_state_evidence_text(header, municipality, state)


def _other_location(block: str) -> str | None:
    other = re.search(
        r"\b(?:TRABALHAR|ATUAR|LOCAL\s+DE\s+TRABALHO|VAGA)\s+"
        r"(?:EM|NO\s+MUNIC[IÍ]PIO\s+DE|NA\s+CIDADE\s+DE)\s+"
        r"([A-ZÀ-Ú][A-ZÀ-Ú ]{2,55}?)(?=[,.;:\n]|\s+(?:NO\s+BAIRRO|HOR[AÁ]RIO|SAL[AÁ]RIO|DAS?\s+\d)|$)",
        block or "", re.I,
    )
    if not other:
        return None
    return re.sub(r"\s+", " ", other.group(1)).strip()[:100] or None


def extract_panel_vacancy_records(
    text: str, municipality: str, state: str, source_url: str, *,
    source_publication_date: str | None = None,
) -> list[dict]:
    """Separa códigos de sete dígitos e aplica contexto de localidade do painel.

    Quando o cabeçalho identifica explicitamente município/UF, a evidência é
    herdada pelas vagas sem cidade própria. Um município divergente citado no
    corpo da vaga prevalece e não é classificado como vaga da cidade do painel.
    """
    if not isinstance(text, str) or not text.strip():
        return []
    matches = list(re.finditer(r"(?<!\d)(\d{7})\s*[-–—]\s*", text))
    if not matches:
        return []
    records, seen = [], set()
    city_normalized = re.sub(r"\s+", " ", (municipality or "").casefold()).strip()
    panel_date = extract_panel_reference_date(text)
    header_evidence = _panel_header_evidence(text, municipality, state)

    for index, match in enumerate(matches[:MAX_RECORDS]):
        code = match.group(1)
        if code in seen:
            continue
        seen.add(code)
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        block = text[match.end():min(end, match.end() + 2200)]
        heading = re.sub(
            r"\s+", " ", block.splitlines()[0] if block.splitlines() else block
        ).strip()
        title_part = re.split(
            r"\b(?:OBRIGAT[ÓO]RIO|REQUISITOS?|ENSINO|EXPERI[ÊE]NCIA|TRABALHAR)\b",
            heading, maxsplit=1, flags=re.I,
        )[0]
        title = re.sub(r"^[\s\-–—:•▪]+|[\s\-–—:;,.]+$", "", title_part).strip()
        if len(title) < 2 or not re.search(r"[A-Za-zÀ-ÿ]", title):
            continue

        local_evidence = _city_state_evidence_text(block, municipality, state)
        other_city = _other_location(block)
        if local_evidence:
            municipality_status = "confirmed_for_municipality"
            location_evidence = local_evidence
            location_inherited = False
        elif other_city and other_city.casefold() != city_normalized:
            municipality_status = "other_location_named"
            location_evidence = f"Local de trabalho indicado no registro: {other_city}"
            location_inherited = False
        elif header_evidence:
            municipality_status = "confirmed_for_municipality"
            location_evidence = f"Cabeçalho do painel: {header_evidence}"
            location_inherited = True
        else:
            municipality_status = "not_confirmed"
            location_evidence = None
            location_inherited = False

        salary = re.search(r"\bR\$\s*[\d.]+(?:,\d{2})?", block, re.I)
        flags = [
            "panel_record_not_individually_published",
            "employer_not_proven_in_panel_record",
            "individual_application_link_not_found",
        ]
        if location_inherited:
            flags.append("municipality_inherited_from_explicit_panel_header")
        if municipality_status != "confirmed_for_municipality":
            flags.append("municipality_not_confirmed_for_this_record")
        if other_city and municipality_status == "other_location_named":
            flags.append("different_work_municipality_explicitly_named")

        records.append({
            "code": code,
            "title": title[:140],
            "source_url": source_url,
            "source_type": "official_employment_panel_pdf",
            "source_publication_date": source_publication_date,
            "panel_reference_date": panel_date,
            "job_publication_date": None,
            "municipality": municipality,
            "state": state,
            "municipality_status": municipality_status,
            "municipality_evidence": location_evidence,
            "location_inherited_from_panel_header": location_inherited,
            "other_municipality_named": other_city,
            "salary_text": salary.group(0) if salary else None,
            "excerpt": re.sub(r"\s+", " ", block).strip()[:650],
            "application_url": None,
            "decision": "review",
            "flags": flags,
        })
    return records


def read_official_panel_pdf(
    url: str, municipality: str, state: str, *,
    source_publication_date: str | None = None, timeout: float = 20.0,
    client_factory=None, today: date | None = None,
) -> dict:
    """Baixa um PDF oficial limitado e devolve texto + registros em revisão."""
    if not _is_official_https_url(url):
        return {
            "status": "rejected_url", "url": url,
            "error": "non_official_host", "records": [],
        }
    fetched = _get_limited_bytes(
        url, max_bytes=MAX_PDF_BYTES, timeout=timeout,
        client_factory=client_factory,
    )
    if fetched.get("status") != "fetched":
        return {
            "status": fetched.get("status", "unavailable"),
            "url": url, "final_url": fetched.get("final_url"),
            "redirects_followed": fetched.get("redirects_followed", 0),
            "error": fetched.get("error"), "records": [],
        }
    content = fetched.get("content") or b""
    parsed = extract_pdf_text(content)
    if not parsed.get("text"):
        return {
            "status": "unavailable", "url": url,
            "final_url": fetched.get("final_url"),
            "error": "pdf_text_not_extracted", "records": [],
        }
    records = extract_panel_vacancy_records(
        parsed["text"], municipality, state, fetched.get("final_url") or url,
        source_publication_date=source_publication_date,
    )
    panel_date = extract_panel_reference_date(parsed["text"])
    panel_date_status, panel_age = assess_panel_reference_date(panel_date, today=today)
    return {
        "status": "fetched",
        "extraction_status": "fetched_with_records" if records else "fetched_zero_records",
        "url": url,
        "final_url": fetched.get("final_url"),
        "redirects_followed": fetched.get("redirects_followed", 0),
        "parser": parsed.get("parser"),
        "pages_read": parsed.get("pages_read"),
        "source_publication_date": source_publication_date,
        "panel_reference_date": panel_date,
        "panel_reference_date_status": panel_date_status,
        "panel_reference_date_age_days": panel_age,
        "vacancy_records_count": len(records),
        "vacancy_records_sample": records[:5],
        "records": records,
        "text": parsed["text"],
    }
