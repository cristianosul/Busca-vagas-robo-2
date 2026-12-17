"""Leitura limitada de painéis oficiais de vagas em PDF (somente leitura).

Este módulo não grava em banco, fila ou candidatos. Registros extraídos ficam
sempre em revisão até que as evidências individuais sejam confirmadas.
"""
from __future__ import annotations

from datetime import date
from functools import lru_cache
from io import BytesIO
import json
from pathlib import Path
import re
import unicodedata
from html import unescape
from urllib.parse import urljoin, urlsplit, urldefrag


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


def _get_limited_bytes(url: str, *, max_bytes: int, is_pdf: bool | None = None) -> dict:
    """Obtém HTML/PDF oficial pela camada segura compartilhada do projeto.

    A função mantém o formato de retorno histórico do piloto, mas não realiza
    mais requisições HTTP próprias: DNS/IP público, robots.txt, redirects,
    timeout e limites são aplicados por app.job_page_fetcher.
    """
    if not _is_official_https_url(url):
        return {
            "status": "rejected_url", "content": b"", "error": "non_official_host",
            "final_url": None, "redirects_followed": 0,
        }

    from app.job_page_fetcher import JobPageFetchError, fetch_job_page, fetch_job_pdf

    try:
        use_pdf_reader = is_pdf if is_pdf is not None else urlsplit(url).path.casefold().endswith(".pdf")
        if use_pdf_reader:
            fetched = fetch_job_pdf(url, max_bytes=max_bytes)
            content = fetched.content
            final_url = fetched.final_url
            redirects = fetched.redirects
        else:
            fetched = fetch_job_page(url, max_bytes=max_bytes)
            content = fetched.html.encode("utf-8")
            final_url = fetched.final_url
            redirects = fetched.redirects
        return {
            "status": "fetched", "content": content, "error": None,
            "final_url": final_url, "redirects_followed": len(redirects),
            "robots_checked": True,
        }
    except JobPageFetchError as exc:
        error = f"HTTP_{exc.code[5:]}" if exc.code.startswith("http_") else exc.code
        status = "too_large" if exc.code == "response_too_large" else "unavailable"
        return {
            "status": status, "content": b"", "error": error,
            "final_url": None, "redirects_followed": 0,
            "robots_checked": exc.code != "unsafe_url",
        }


def fetch_official_html(url: str, *, timeout: float = 20.0) -> str:
    """Busca HTML oficial com validação DNS/IP público e robots.txt.

    Falhas são lançadas como JobPageFetchError para que o piloto preserve o
    diagnóstico (HTTP_403, HTTP_429, timeout, DNS, robots.txt etc.).
    """
    from app.job_page_fetcher import JobPageFetchError

    response = _get_limited_bytes(url, max_bytes=MAX_HTML_BYTES)
    if response.get("status") != "fetched":
        raise JobPageFetchError(
            f"Falha ao ler HTML oficial: {response.get('error') or response.get('status')}",
            code=response.get("error") or "official_html_unavailable",
        )
    body = response.get("content") or b""
    if not body or body.startswith(b"%PDF-"):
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
    """Obtém a data de atualização/validade do painel."""
    head = (text or "")[:7000]
    patterns = (
        # Formato da Agência Brasília: "Vagas atualizadas em 10/12/2026".
        r"\bvagas?\s+atualizadas?\s+em\s+"
        r"(\d{1,2}/\d{1,2}/20\d{2}|\d{1,2}\s+de\s+[a-zç]+\s+de\s+20\d{2})",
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
    """Extrai texto normal e em layout; não usa OCR."""
    if not isinstance(content, (bytes, bytearray)) or not bytes(content).startswith(b"%PDF-"):
        return {"text": "", "layout_text": "", "parser": None, "pages_read": 0}
    data = bytes(content)
    pieces, layout_pieces, parser, pages_read = [], [], None, 0
    try:
        from pypdf import PdfReader
        reader = PdfReader(BytesIO(data), strict=False)
        for page in reader.pages[:MAX_PDF_PAGES]:
            value = page.extract_text() or ""
            if value.strip():
                pieces.append(value)
            try:
                layout_value = page.extract_text(extraction_mode="layout") or ""
            except (TypeError, ValueError, NotImplementedError):
                layout_value = ""
            if layout_value.strip():
                layout_pieces.append(layout_value)
            pages_read += 1
        if pieces:
            parser = "pypdf"
    except Exception:
        pieces, layout_pieces, pages_read = [], [], 0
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
            pieces, layout_pieces, pages_read = [], [], 0
    return {
        "text": "\n\n".join(pieces)[:MAX_PDF_TEXT_CHARS],
        "layout_text": "\n\n".join(layout_pieces)[:MAX_PDF_TEXT_CHARS],
        "parser": parser,
        "pages_read": pages_read,
    }


def _city_state_evidence_text(block: str, municipality: str, state: str) -> str | None:
    """Localiza cidade e UF tolerando diferenças de caixa e acentuação."""
    city = _normalise_city_name(municipality or "")
    uf = _normalise_city_name(state or "")
    lines = [line.strip() for line in (block or "").splitlines() if line.strip()]
    if not city or not uf:
        return None

    normalized_lines = [_normalise_city_name(line) for line in lines]

    for index, normalized_line in enumerate(normalized_lines):
        if re.search(rf"(?<!\w){re.escape(city)}(?!\w)", normalized_line):
            context_lines = lines[max(0, index - 1):min(len(lines), index + 2)]
            normalized_context = " | ".join(
                normalized_lines[max(0, index - 1):min(len(lines), index + 2)]
            )
            if re.search(rf"\b{re.escape(uf)}\b", normalized_context):
                return " | ".join(context_lines)[:350]

    return None


def _city_state_evidence(block: str, municipality: str, state: str) -> bool:
    return _city_state_evidence_text(block, municipality, state) is not None


def _panel_header_evidence(text: str, municipality: str, state: str) -> str | None:
    """Localidade do cabeçalho pode valer para as linhas sem endereço próprio."""
    first_code = re.search(r"(?<!\d)\d{7}\s*[-–—]\s*", text or "")
    header = (text or "")[:first_code.start() if first_code else 3500]
    return _city_state_evidence_text(header, municipality, state)


def _normalise_city_name(value: str) -> str:
    """Normaliza acentos, caixa e espaços para comparar nomes oficiais."""
    value = unicodedata.normalize("NFKD", str(value or ""))
    value = "".join(char for char in value if not unicodedata.combining(char))
    return re.sub(r"\s+", " ", value).strip().casefold()


@lru_cache(maxsize=1)
def _ibge_municipality_names() -> frozenset[str]:
    """Carrega nomes da lista IBGE versionada no próprio repositório."""
    path = Path(__file__).resolve().parents[1] / "data" / "ibge" / "municipios.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return frozenset()

    rows = payload.get("municipios", []) if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        return frozenset()

    names = set()
    for row in rows:
        if isinstance(row, dict):
            name = row.get("municipio") or row.get("nome")
            if isinstance(name, str) and name.strip():
                names.add(_normalise_city_name(name))
        elif isinstance(row, str) and row.strip():
            names.add(_normalise_city_name(row))
    return frozenset(names)


def _other_location(block: str) -> str | None:
    """Retorna outra cidade somente quando o nome consta na lista oficial IBGE.

    A expressão textual pode capturar descrições de função, bairros ou termos
    genéricos. A validação exata contra a lista de municípios evita tratá-los
    como cidades diferentes.
    """
    other = re.search(
        r"\b(?:TRABALHAR|ATUAR|LOCAL\s+DE\s+TRABALHO|VAGA)\s+"
        r"(?:EM|NO\s+MUNIC[IÍ]PIO\s+DE|NA\s+CIDADE\s+DE)\s+"
        r"([A-ZÀ-Ú][A-ZÀ-Ú ]{2,55}?)(?=[,.;:\n]|\s+(?:NO\s+BAIRRO|HOR[AÁ]RIO|SAL[AÁ]RIO|DAS?\s+\d)|$)",
        block or "", re.I,
    )
    if not other:
        return None
    candidate = re.sub(r"\s+", " ", other.group(1)).strip()[:100]
    if _normalise_city_name(candidate) not in _ibge_municipality_names():
        return None
    return candidate


def _clean_table_cell(value: str) -> str:
    value = unescape(str(value or ""))
    value = value.replace("\u00a0", " ").replace("\u200b", "")
    return re.sub(r"\s+", " ", value).strip(" \t|;:")


def _is_table_heading_line(line: str) -> bool:
    normal = _normalise_city_name(line)
    if not normal:
        return True
    if "vagas atualizadas em" in normal or "secretaria de desenvolvimento" in normal:
        return True
    if "total de vagas" in normal or normal in {"vaga", "vagas", "cargo", "cidade", "quantidade", "salario", "beneficios", "escolaridade", "experiencia comprovada", "pcd"}:
        return True
    return False


def _make_brasilia_table_record(
    *, row_number: int, title: str, location: str, quantity: str,
    salary: str, benefits: str, qualifier: str, education: str,
    qualifier_label: str, municipality: str, state: str, source_url: str,
    source_publication_date: str | None, panel_date: str | None,
) -> dict | None:
    title = _clean_table_cell(title)
    location = _clean_table_cell(location)
    quantity = _clean_table_cell(quantity)
    salary = _clean_table_cell(salary)
    benefits = _clean_table_cell(benefits)
    qualifier = _clean_table_cell(qualifier).upper().replace("Ã", "A")
    education = _clean_table_cell(education)
    quantity_match = re.fullmatch(r"\d{1,4}", quantity)
    salary_match = re.search(r"R\$\s*[\d.]+,\d{2}", salary, re.I)
    if not title or not location or not quantity_match or not salary_match:
        return None
    quantity_value = int(quantity)
    if quantity_value <= 0 or quantity_value > 10000:
        return None
    if qualifier not in {"SIM", "NAO"}:
        qualifier = ""

    flags = [
        "panel_record_not_individually_published",
        "employer_not_proven_in_panel_record",
        "individual_application_link_not_found",
        "source_scope_state_confirmed",
        "row_locality_is_not_municipality_confirmation",
        "source_row_id_is_synthetic_not_official_vacancy_code",
    ]
    if not qualifier:
        flags.append("experience_or_pcd_value_not_extracted")
    if not education:
        flags.append("education_value_not_extracted")

    record = {
        "code": None,
        "source_row_id": f"DF-ROW-{row_number:03d}",
        "source_row_number": row_number,
        "title": title[:180],
        "source_url": source_url,
        "source_type": "official_employment_panel_pdf_table",
        "source_publication_date": source_publication_date,
        "panel_reference_date": panel_date,
        "job_publication_date": None,
        "municipality": municipality,
        "state": state,
        "municipality_status": "not_confirmed",
        "municipality_evidence": None,
        "location_inherited_from_panel_header": False,
        "other_municipality_named": None,
        "job_location": location[:180],
        "quantity": quantity_value,
        "salary_text": salary_match.group(0),
        "benefits": benefits or None,
        "experience_or_pcd_flag": qualifier or None,
        "experience_or_pcd_label": qualifier_label or "EXPERIENCIA_OU_PCD_NAO_CONFIRMADO",
        "education": education[:180] or None,
        "excerpt": f"{title} | {location} | {quantity_value} | {salary_match.group(0)} | {benefits} | {qualifier} | {education}"[:650],
        "application_url": None,
        "decision": "review",
        "flags": flags,
    }
    if qualifier_label == "EXPERIENCIA COMPROVADA":
        record["experience_required"] = qualifier == "SIM" if qualifier else None
    elif qualifier_label == "PCD":
        record["pcd_only"] = qualifier == "SIM" if qualifier else None
    return record


def _qualifier_label_from_context(text: str) -> str:
    normal = _normalise_city_name(text)
    if re.search(r"\bpcd\b", normal):
        return "PCD"
    if "experiencia comprovada" in normal:
        return "EXPERIENCIA COMPROVADA"
    return "EXPERIENCIA_OU_PCD_NAO_CONFIRMADO"


def _parse_brasilia_pipe_rows(
    text: str, municipality: str, state: str, source_url: str,
    source_publication_date: str | None, panel_date: str | None,
) -> list[dict]:
    records = []
    row_number = 0
    qualifier_label = "EXPERIENCIA_OU_PCD_NAO_CONFIRMADO"
    for line in (text or "").splitlines():
        if "|" not in line:
            if "PCD" in line.upper():
                qualifier_label = "PCD"
            elif "EXPERIÊNCIA COMPROVADA" in line.upper() or "EXPERIENCIA COMPROVADA" in line.upper():
                qualifier_label = "EXPERIENCIA COMPROVADA"
            continue
        cells = [_clean_table_cell(part) for part in line.strip().strip("|").split("|")]
        cells = [cell for cell in cells if cell]
        if len(cells) < 7:
            continue
        joined = _normalise_city_name(" ".join(cells[:7]))
        if "vaga" in joined or "cargo" in joined or set(joined.replace(" ", "")) <= {"-", ":"}:
            if "pcd" in joined:
                qualifier_label = "PCD"
            elif "experiencia comprovada" in joined:
                qualifier_label = "EXPERIENCIA COMPROVADA"
            continue
        # As sete colunas são cargo, local, quantidade, salário, benefícios,
        # experiência/PCD e escolaridade. O conteúdo original é preservado.
        record = _make_brasilia_table_record(
            row_number=row_number + 1,
            title=cells[0], location=cells[1], quantity=cells[2],
            salary=cells[3], benefits=cells[4], qualifier=cells[5],
            education=cells[6], qualifier_label=qualifier_label,
            municipality=municipality, state=state, source_url=source_url,
            source_publication_date=source_publication_date, panel_date=panel_date,
        )
        if record:
            row_number += 1
            record["source_row_number"] = row_number
            record["source_row_id"] = f"DF-ROW-{row_number:03d}"
            records.append(record)
        if len(records) >= MAX_RECORDS:
            break
    return records


def _parse_brasilia_spaced_rows(
    text: str, municipality: str, state: str, source_url: str,
    source_publication_date: str | None, panel_date: str | None,
) -> list[dict]:
    records = []
    qualifier_label = "EXPERIENCIA_OU_PCD_NAO_CONFIRMADO"
    for line in (text or "").splitlines():
        # Divide antes de normalizar espaços: no modo layout do pypdf, as
        # colunas são separadas por blocos de espaços alinhados.
        normal = _normalise_city_name(line)
        if "pcd" in normal:
            qualifier_label = "PCD"
        elif "experiencia comprovada" in normal:
            qualifier_label = "EXPERIENCIA COMPROVADA"
        parts = [
            _clean_table_cell(part)
            for part in re.split(r"\s{2,}", line.strip())
            if _clean_table_cell(part)
        ]
        if len(parts) < 7:
            continue
        record = _make_brasilia_table_record(
            row_number=len(records) + 1,
            title=parts[0], location=parts[1], quantity=parts[2],
            salary=parts[3], benefits=parts[4], qualifier=parts[5],
            education=parts[6], qualifier_label=qualifier_label,
            municipality=municipality, state=state, source_url=source_url,
            source_publication_date=source_publication_date, panel_date=panel_date,
        )
        if record:
            records.append(record)
        if len(records) >= MAX_RECORDS:
            break
    return records


_DF_LOCALITY_SUFFIXES = (
    "LOCAL DE TRABALHO NÃO FIXO.",
    "PONTE ALTA NORTE (GAMA)",
    "NOVA COLINA (SOBRADINHO)",
    "REGIAO DOS LAGOS (SOBRADINH",
    "SETOR DE POSTOS E MOTEIS NO",
    "SETOR HABITACIONAL MESTRE D",
    "SETOR HABITACIONAL VICENTE",
    "SETOR RESIDENCIAL MESTRE D",
    "SETOR DE HABITACOES INDIVID",
    "AREA DE DESENVOLVIMENTO ECO",
    "ZONA INDUSTRIAL (GUARA)",
    "RECANTO DAS EMAS",
    "TAGUATINGA NORTE",
    "TAGUATINGA SUL",
    "CEILANDIA NORTE",
    "CEILANDIA SUL",
    "RIACHO FUNDO II",
    "CRUZEIRO VELHO",
    "SAMAMBAIA SUL",
    "ASA NORTE",
    "ASA SUL",
    "PLANALTINA",
    "SOBRADINHO",
    "TAGUATINGA",
    "AREAL",
    "AREA OCTOGONAL",
)


def _parse_brasilia_compact_rows(
    text: str, municipality: str, state: str, source_url: str,
    source_publication_date: str | None, panel_date: str | None,
) -> list[dict]:
    """Fallback para extração de PDF que concatena as células de cada linha."""
    records = []
    qualifier_label = "EXPERIENCIA_OU_PCD_NAO_CONFIRMADO"
    locations = sorted(_DF_LOCALITY_SUFFIXES, key=len, reverse=True)
    for line in (text or "").splitlines():
        normal_line = _normalise_city_name(line)
        if "pcd" in normal_line:
            qualifier_label = "PCD"
        elif "experiencia comprovada" in normal_line:
            qualifier_label = "EXPERIENCIA COMPROVADA"
        clean = _clean_table_cell(line)
        salary_match = re.search(r"R\$\s*[\d.]+,\d{2}", clean, re.I)
        if not salary_match:
            continue
        prefix = clean[:salary_match.start()].strip()
        suffix = clean[salary_match.end():].strip()
        quantity_match = re.search(r"\b(\d{1,4})\s*$", prefix)
        if not quantity_match:
            continue
        title_and_location = prefix[:quantity_match.start()].strip()
        title = location = None
        for candidate in locations:
            match = re.search(re.escape(candidate) + r"\s*$", title_and_location, re.I)
            if match:
                title = title_and_location[:match.start()].strip()
                location = title_and_location[match.start():].strip()
                break
        if not title or not location:
            continue
        tail_match = re.match(
            r"^(?P<benefits>\+?\s*BENEF[IÍ]CIOS?)?\s*"
            r"(?P<qualifier>SIM|NÃO|NAO)\s+(?P<education>.+)$",
            suffix, re.I,
        )
        if not tail_match:
            continue
        record = _make_brasilia_table_record(
            row_number=len(records) + 1,
            title=title,
            location=location,
            quantity=quantity_match.group(1),
            salary=salary_match.group(0),
            benefits=tail_match.group("benefits") or "",
            qualifier=tail_match.group("qualifier"),
            education=tail_match.group("education"),
            qualifier_label=qualifier_label,
            municipality=municipality,
            state=state,
            source_url=source_url,
            source_publication_date=source_publication_date,
            panel_date=panel_date,
        )
        if record:
            records.append(record)
        if len(records) >= MAX_RECORDS:
            break
    return records


def _parse_brasilia_vertical_cells(
    text: str, municipality: str, state: str, source_url: str,
    source_publication_date: str | None, panel_date: str | None,
) -> list[dict]:
    """Lê PDFs em que o extrator entrega uma célula da tabela por linha."""
    lines = [_clean_table_cell(line) for line in (text or "").splitlines()]
    lines = [line for line in lines if line]
    salary_indexes = [
        index for index, line in enumerate(lines)
        if re.search(r"^R\$\s*[\d.]+,\d{2}$", line, re.I)
    ]
    records = []
    previous_row_end = 0
    for salary_index in salary_indexes[:MAX_RECORDS]:
        quantity_index = None
        for candidate in range(salary_index - 1, max(previous_row_end - 1, salary_index - 5), -1):
            if re.fullmatch(r"\d{1,4}", lines[candidate]):
                quantity_index = candidate
                break
        if quantity_index is None:
            continue

        qualifier_index = None
        for candidate in range(salary_index + 1, min(len(lines), salary_index + 5)):
            if lines[candidate].upper().replace("Ã", "A") in {"SIM", "NAO", "NÃO"}:
                qualifier_index = candidate
                break
        if qualifier_index is None:
            continue
        education_index = qualifier_index + 1
        while education_index < len(lines) and _is_table_heading_line(lines[education_index]):
            education_index += 1
        if education_index >= len(lines):
            continue

        before = [
            line for line in lines[previous_row_end:quantity_index]
            if not _is_table_heading_line(line)
        ]
        if len(before) < 2:
            previous_row_end = education_index + 1
            continue
        title = " ".join(before[:-1])
        location = before[-1]
        benefit_parts = [
            line for line in lines[salary_index + 1:qualifier_index]
            if "benef" in _normalise_city_name(line)
        ]
        benefits = " ".join(benefit_parts)
        label_context = " ".join(lines[max(0, quantity_index - 20):quantity_index])
        qualifier_label = _qualifier_label_from_context(label_context)
        record = _make_brasilia_table_record(
            row_number=len(records) + 1,
            title=title, location=location, quantity=lines[quantity_index],
            salary=lines[salary_index], benefits=benefits,
            qualifier=lines[qualifier_index], education=lines[education_index],
            qualifier_label=qualifier_label, municipality=municipality,
            state=state, source_url=source_url,
            source_publication_date=source_publication_date, panel_date=panel_date,
        )
        if record:
            records.append(record)
        previous_row_end = education_index + 1
        if len(records) >= MAX_RECORDS:
            break
    return records


def _extract_brasilia_table_records(
    text: str, municipality: str, state: str, source_url: str, *,
    source_publication_date: str | None = None,
) -> list[dict]:
    """Extrai linhas da tabela oficial da Agência Brasília sem inventar código.

    O PDF não fornece código individual por vaga. Cada linha recebe apenas um
    identificador interno sintético e permanece em revisão. Os nomes da coluna
    CIDADE são localidades/regiões de trabalho, não confirmação de município.
    """
    if not isinstance(text, str) or not text.strip():
        return []
    normal = _normalise_city_name(text)
    if "vagas atualizadas em" not in normal or not (
        "quantidade" in normal and "salario" in normal and
        ("cidade" in normal or "local de trabalho" in normal)
    ):
        return []
    panel_date = extract_panel_reference_date(text)
    parsers = (
        _parse_brasilia_pipe_rows,
        _parse_brasilia_spaced_rows,
        _parse_brasilia_compact_rows,
        _parse_brasilia_vertical_cells,
    )
    best = []
    for parser in parsers:
        records = parser(
            text, municipality, state, source_url,
            source_publication_date, panel_date,
        )
        if len(records) > len(best):
            best = records
        if len(best) >= MAX_RECORDS:
            break
    # PDFs desta fonte não trazem códigos, então o número da linha é apenas local.
    for index, record in enumerate(best, start=1):
        record["source_row_number"] = index
        record["source_row_id"] = f"DF-ROW-{index:03d}"
    return best


def extract_panel_vacancy_records(
    text: str, municipality: str, state: str, source_url: str, *,
    source_publication_date: str | None = None,
) -> list[dict]:
    """Extrai registros de painéis por código (FGTAS) ou por tabela (DF)."""
    if not isinstance(text, str) or not text.strip():
        return []
    matches = list(re.finditer(r"(?<!\d)(\d{7})\s*[-–—]\s*", text))
    if not matches:
        return _extract_brasilia_table_records(
            text, municipality, state, source_url,
            source_publication_date=source_publication_date,
        )

    records, seen = [], set()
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
        other_city_differs = (
            other_city is not None
            and _normalise_city_name(other_city) != _normalise_city_name(municipality)
        )
        # Uma indicação explícita de outro município como local de trabalho
        # prevalece sobre menções incidentais à cidade do cabeçalho no texto.
        if other_city_differs:
            municipality_status = "other_location_named"
            location_evidence = f"Local de trabalho indicado no registro: {other_city}"
            location_inherited = False
        elif local_evidence:
            municipality_status = "confirmed_for_municipality"
            location_evidence = local_evidence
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
    today: date | None = None,
) -> dict:
    """Baixa um PDF oficial limitado e devolve texto + registros em revisão."""
    if not _is_official_https_url(url):
        return {
            "status": "rejected_url", "url": url,
            "error": "non_official_host", "records": [],
        }
    fetched = _get_limited_bytes(url, max_bytes=MAX_PDF_BYTES, is_pdf=True)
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

    source_url = fetched.get("final_url") or url
    normal_text = parsed["text"]
    records = extract_panel_vacancy_records(
        normal_text, municipality, state, source_url,
        source_publication_date=source_publication_date,
    )
    chosen_text = normal_text
    layout_text = parsed.get("layout_text") or ""
    if layout_text and layout_text != normal_text:
        layout_records = extract_panel_vacancy_records(
            layout_text, municipality, state, source_url,
            source_publication_date=source_publication_date,
        )
        if len(layout_records) > len(records):
            records = layout_records
            chosen_text = layout_text

    panel_date = extract_panel_reference_date(chosen_text)
    panel_date_status, panel_age = assess_panel_reference_date(panel_date, today=today)
    return {
        "status": "fetched",
        "extraction_status": "fetched_with_records" if records else "fetched_zero_records",
        "url": url,
        "final_url": source_url,
        "redirects_followed": fetched.get("redirects_followed", 0),
        "parser": parsed.get("parser"),
        "pages_read": parsed.get("pages_read"),
        "text_mode": "layout" if chosen_text == layout_text and layout_text else "plain",
        "source_publication_date": source_publication_date,
        "panel_reference_date": panel_date,
        "panel_reference_date_status": panel_date_status,
        "panel_reference_date_age_days": panel_age,
        "vacancy_records_count": len(records),
        "vacancy_records_sample": records[:5],
        "records": records,
        "text": chosen_text,
    }
