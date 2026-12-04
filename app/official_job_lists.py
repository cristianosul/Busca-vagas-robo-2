"""Leitura conservadora de listas públicas de vagas em PDFs oficiais.

Este módulo apenas interpreta documentos já obtidos por um leitor HTTPS seguro.
Não acessa redes sociais, não cria candidatas e não confirma empregadores ou links
individuais de candidatura. Cada registro mantém a URL do documento de origem.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date
import hashlib
import io
import re
import unicodedata
from typing import Any
from urllib.parse import urlsplit

MAX_PDF_BYTES = 8 * 1024 * 1024
MAX_PDF_PAGES = 40
MAX_EXTRACTED_TEXT_CHARS = 2_000_000
MAX_LISTINGS_PER_DOCUMENT = 5_000

_MONTHS = {
    "janeiro": 1, "fevereiro": 2, "marco": 3, "abril": 4,
    "maio": 5, "junho": 6, "julho": 7, "agosto": 8,
    "setembro": 9, "outubro": 10, "novembro": 11, "dezembro": 12,
}


@dataclass(frozen=True)
class OfficialVacancyListing:
    municipality_name: str
    state: str
    title: str
    quantity: int
    workplace: str | None
    contract_type: str | None
    salary: str | None
    education: str | None
    experience: str | None
    publication_date: str | None
    source_name: str
    source_url: str
    document_url: str
    status: str
    warnings: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _fold(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", str(value).casefold())
    return "".join(char for char in normalized if not unicodedata.combining(char))


def _publication_date(text: str, url: str) -> date | None:
    folded = _fold(text)
    match = re.search(
        r"\b(?:para o dia|dia)\s+(\d{1,2})\s+de\s+([a-z]+)\s+de\s+(20\d{2})\b",
        folded,
    )
    if match and match.group(2) in _MONTHS:
        try:
            return date(int(match.group(3)), _MONTHS[match.group(2)], int(match.group(1)))
        except ValueError:
            pass

    match = re.search(r"(?<!\d)(\d{2})[._/-](\d{2})[._/-](20\d{2})(?!\d)", url)
    if match:
        try:
            return date(int(match.group(3)), int(match.group(2)), int(match.group(1)))
        except ValueError:
            pass
    match = re.search(r"(?<!\d)(20\d{2})[._/-](\d{2})[._/-](\d{2})(?!\d)", text)
    if match:
        try:
            return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        except ValueError:
            pass
    match = re.search(r"(?<!\d)(\d{2})[./-](\d{2})[./-](20\d{2})(?!\d)", text)
    if match:
        try:
            return date(int(match.group(3)), int(match.group(2)), int(match.group(1)))
        except ValueError:
            pass
    return None


def _split_cells(line: str) -> list[str]:
    line = line.strip()
    if not line:
        return []
    if "|" in line:
        return [part.strip().strip("*") for part in line.strip("| ").split("|")]
    if "\t" in line:
        return [part.strip() for part in line.split("\t")]
    # Layout extraction keeps table columns separated by larger horizontal gaps.
    return [part.strip() for part in re.split(r"\s{2,}", line) if part.strip()]


def _header_mode(line: str) -> str | None:
    folded = _fold(line)
    if "municipios" in folded and "vagas" in folded and "descricao" in folded:
        return "city_quantity_title_workplace"
    if folded.lstrip("| ").startswith("quantidade") and "municipio" in folded and ("cargo" in folded or "ocupacao" in folded):
        return "quantity_title_city"
    if "municipio" in folded and "quantidade" in folded and ("cargo" in folded or "descricao" in folded):
        return "city_quantity_title"
    return None


def _clean_cell(value: str | None) -> str | None:
    if value is None:
        return None
    value = re.sub(r"\s+", " ", value).strip(" |*\t")
    if not value or value in {"-", "—", "–"}:
        return None
    return value[:500]


def _listing_from_cells(cells: list[str], mode: str, current_city: str | None):
    if mode == "city_quantity_title_workplace":
        if len(cells) == 8:
            city, qty, title, workplace, contract, salary, education, experience = cells
            if not re.fullmatch(r"\d{1,4}", qty.strip()):
                return None, current_city
            current_city = _clean_cell(city) or current_city
        elif len(cells) == 7 and current_city:
            qty, title, workplace, contract, salary, education, experience = cells
            if not re.fullmatch(r"\d{1,4}", qty.strip()):
                return None, current_city
            city = current_city
        else:
            return None, current_city
    elif mode == "city_quantity_title":
        if len(cells) != 7:
            return None, current_city
        city, qty, title, contract, salary, education, experience = cells
        if not re.fullmatch(r"\d{1,4}", qty.strip()):
            return None, current_city
        current_city = _clean_cell(city) or current_city
        workplace = None
    elif mode == "quantity_title_city":
        if len(cells) != 7:
            return None, current_city
        qty, title, city, contract, salary, education, experience = cells
        if not re.fullmatch(r"\d{1,4}", qty.strip()):
            return None, current_city
        current_city = _clean_cell(city) or current_city
        workplace = None
    else:
        return None, current_city

    title = _clean_cell(title)
    city = _clean_cell(city) or current_city
    if not title or len(title) < 3 or not city:
        return None, current_city
    if _fold(title) in {"descricao", "cargo", "cargo / ocupacao", "experiencia"}:
        return None, current_city
    quantity = int(qty)
    if not 1 <= quantity <= 10_000:
        return None, current_city
    return {
        "municipality_name": city.title(),
        "title": title,
        "quantity": quantity,
        "workplace": _clean_cell(workplace),
        "contract_type": _clean_cell(contract),
        "salary": _clean_cell(salary),
        "education": _clean_cell(education),
        "experience": _clean_cell(experience),
    }, current_city


def parse_official_vacancy_text(
    text: str,
    *,
    source_url: str,
    document_url: str,
    state: str,
    source_name: str = "SINE / Agência pública de emprego",
    today: date | None = None,
    stale_after_days: int = 14,
) -> list[OfficialVacancyListing]:
    """Interpreta tabelas com colunas SINE/Agência do Trabalho em texto extraído.

    A função aceita tanto linhas de tabela com separador `|` quanto o texto
    com colunas alinhadas produzido pelo modo layout do pypdf. Linhas partidas,
    sem município ou sem quantidade são ignoradas em vez de adivinhar campos.
    """
    if not isinstance(text, str) or not text.strip():
        raise ValueError("O documento oficial não contém texto extraível.")
    if len(text) > MAX_EXTRACTED_TEXT_CHARS:
        raise ValueError("Texto do documento excede o limite permitido.")
    if not re.fullmatch(r"[A-Za-z]{2}", state or ""):
        raise ValueError("UF da fonte oficial inválida.")
    if isinstance(stale_after_days, bool) or not isinstance(stale_after_days, int) or stale_after_days < 1:
        raise ValueError("stale_after_days deve ser inteiro positivo.")

    parsed_date = _publication_date(text, document_url) or _publication_date(text, source_url)
    reference = today or date.today()
    stale = bool(
        parsed_date is not None
        and parsed_date <= reference
        and (reference - parsed_date).days > stale_after_days
    )
    document_status = "stale" if stale else "review"

    lines = text.replace("\r", "\n").split("\n")
    mode = None
    current_city = None
    records: list[OfficialVacancyListing] = []
    seen: set[str] = set()

    for line in lines:
        header = _header_mode(line)
        if header:
            mode = header
            current_city = None
            continue
        if not mode:
            continue
        cells = _split_cells(line)
        if not cells:
            continue
        row, current_city = _listing_from_cells(cells, mode, current_city)
        if not row:
            continue
        canonical = "|".join([
            _fold(row["municipality_name"]), _fold(row["title"]), str(row["quantity"]),
            _fold(row.get("workplace") or ""), _fold(row.get("contract_type") or ""),
            _fold(row.get("salary") or ""), _fold(row.get("education") or ""),
            _fold(row.get("experience") or ""),
        ])
        if canonical in seen:
            continue
        seen.add(canonical)
        warnings = [
            "O documento oficial não identifica necessariamente a empresa contratante.",
            "O documento não fornece link individual de candidatura; consulte a unidade SINE/Agência do Trabalho.",
            "Registro mantido em revisão; não é uma candidata aprovada nem uma publicação.",
        ]
        if parsed_date is None:
            warnings.append("Data de publicação não identificada no documento; atualidade não confirmada.")
        elif parsed_date > reference:
            warnings.append("Data do documento está no futuro; conferir a publicação original.")
        elif document_status == "stale":
            warnings.append("Documento fora da janela de atualidade configurada; conferir lista mais recente.")
        record = OfficialVacancyListing(
            municipality_name=row["municipality_name"],
            state=state.upper(),
            title=row["title"],
            quantity=row["quantity"],
            workplace=row["workplace"],
            contract_type=row["contract_type"],
            salary=row["salary"],
            education=row["education"],
            experience=row["experience"],
            publication_date=parsed_date.isoformat() if parsed_date else None,
            source_name=(source_name.strip()[:150] if isinstance(source_name, str) and source_name.strip() else "SINE / Agência pública de emprego"),
            source_url=source_url,
            document_url=document_url,
            status=document_status,
            warnings=tuple(warnings),
        )
        records.append(record)
        if len(records) >= MAX_LISTINGS_PER_DOCUMENT:
            break
    return records


def _pdf_page_layout_lines(page, inherited_columns=None):
    """Reconstrói linhas/células usando a posição X dos fragmentos do PDF.

    O modo layout do pypdf pode colar colunas vizinhas quando não existe espaço
    suficiente entre elas. O visitor_text conserva a coordenada X de cada célula;
    agrupamos os fragmentos pelos inícios das colunas identificadas no cabeçalho.
    """
    fragments: dict[float, list[tuple[float, str]]] = {}

    def visitor(text, cm, tm, font_dict, font_size):
        if not isinstance(text, str) or not text.strip():
            return
        try:
            x = float(tm[4])
            y = round(float(tm[5]), 1)
        except (TypeError, ValueError, IndexError):
            return
        cleaned = re.sub(r"\s+", " ", text).strip()
        if cleaned:
            fragments.setdefault(y, []).append((x, cleaned))

    page.extract_text(visitor_text=visitor)
    if not fragments:
        fallback = page.extract_text(extraction_mode="layout") or ""
        return fallback.splitlines(), inherited_columns

    rows = []
    columns = list(inherited_columns or [])
    for y in sorted(fragments, reverse=True):
        parts = sorted(fragments[y], key=lambda item: item[0])
        labels = []
        for x, text in parts:
            folded = _fold(text)
            label = None
            if "municipio" in folded:
                label = "municipio"
            elif folded in {"vagas", "quantidade"}:
                label = "quantidade"
            elif "descricao" in folded or "cargo" in folded or "ocupacao" in folded:
                label = "cargo"
            elif "local de trabalho" in folded or "local trabalho" in folded:
                label = "workplace"
            elif "contrato" in folded:
                label = "contract"
            elif "salario" in folded:
                label = "salary"
            elif "escolaridade" in folded:
                label = "education"
            elif "experiencia" in folded:
                label = "experience"
            if label:
                labels.append((label, x))
        if labels and {label for label, _ in labels}.issuperset({"municipio", "quantidade", "cargo"}):
            columns = [x for _label, x in sorted(labels, key=lambda item: item[1])]
            header_texts = [text for _x, text in parts]
            rows.append("    ".join(header_texts))
            continue

        if not columns:
            rows.append("    ".join(text for _x, text in parts))
            continue
        cells: list[list[str]] = [[] for _ in columns]
        for x, text in parts:
            index = 0
            for candidate, start in enumerate(columns):
                if x >= start:
                    index = candidate
                else:
                    break
            cells[index].append(text)
        # Pipe delimiter preserves blank cells; collapsing whitespace here
        # would shift later columns whenever salary/workplace is empty.
        rows.append(" | ".join(" ".join(cell) for cell in cells))
    return rows, columns


def _pdf_tables_to_text(tables_by_page: list[list[list[list[str | None]]]]) -> tuple[str, int]:
    """Converte tabelas PDF de oito colunas em linhas tabuladas estáveis.

    A primeira coluna pode estar mesclada verticalmente pelo município. Nesses
    casos, preservamos o último município explícito, inclusive entre páginas.
    Cabeçalhos repetidos e linhas de total são descartados.
    """
    normalized_rows = [
        "Municípios | Vagas | Descrição | Local de Trabalho | Contrato | Salário | Escolaridade | Experiência"
    ]
    current_city: str | None = None
    extracted_count = 0

    for page_tables in tables_by_page:
        for table in page_tables or []:
            for raw_row in table or []:
                if not raw_row or len(raw_row) < 8:
                    continue
                cells = [
                    re.sub(r"\s+", " ", str(value or "")).strip()
                    for value in raw_row[:8]
                ]
                folded_cells = [_fold(value) for value in cells]
                if (
                    "municipios" in folded_cells[0]
                    or "vagas" in folded_cells[1]
                    or "descricao" in folded_cells[2]
                ):
                    continue
                qty = cells[1]
                if not re.fullmatch(r"\d{1,4}", qty):
                    continue
                title = cells[2]
                if not title or _fold(title) in {"total", "descricao"}:
                    continue
                city_cell = _clean_cell(cells[0])
                if city_cell:
                    current_city = city_cell
                if not current_city:
                    # Não atribui município apenas com base no local de trabalho.
                    continue
                normalized_rows.append(" | ".join([
                    current_city, qty, title, cells[3], cells[4],
                    cells[5], cells[6], cells[7],
                ]))
                extracted_count += 1
                if extracted_count > MAX_LISTINGS_PER_DOCUMENT:
                    raise ValueError("PDF excede o limite de registros por documento.")

    return "\n".join(normalized_rows), extracted_count


def parse_official_vacancy_pdf(
    pdf_bytes: bytes,
    *,
    source_url: str,
    document_url: str,
    state: str,
    source_name: str = "SINE / Agência pública de emprego",
    today: date | None = None,
    stale_after_days: int = 14,
) -> list[OfficialVacancyListing]:
    """Extrai tabelas estruturadas de PDFs oficiais pesquisáveis.

    pdfplumber preserva as células das tabelas, inclusive municípios em células
    mescladas. A validação de tamanho, páginas, assinatura e texto permanece.
    OCR não é executado automaticamente.
    """
    if not isinstance(pdf_bytes, bytes) or not pdf_bytes:
        raise ValueError("Conteúdo PDF ausente.")
    if len(pdf_bytes) > MAX_PDF_BYTES:
        raise ValueError("PDF excede o limite de tamanho permitido.")
    if not pdf_bytes.startswith(b"%PDF-"):
        raise ValueError("O conteúdo recebido não possui assinatura PDF válida.")

    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise RuntimeError("Dependência pypdf ausente; instale os requisitos do Robô 2.") from exc
    try:
        import pdfplumber
    except ImportError as exc:
        raise RuntimeError("Dependência pdfplumber ausente; instale os requisitos do Robô 2.") from exc

    reader = PdfReader(io.BytesIO(pdf_bytes), strict=False)
    if reader.is_encrypted:
        raise ValueError("PDF protegido por senha não será processado.")
    if len(reader.pages) > MAX_PDF_PAGES:
        raise ValueError(f"PDF excede o limite de {MAX_PDF_PAGES} páginas.")

    text_parts: list[str] = []
    total_chars = 0
    for page in reader.pages:
        page_text = page.extract_text() or ""
        total_chars += len(page_text)
        if total_chars > MAX_EXTRACTED_TEXT_CHARS:
            raise ValueError("Texto extraído do PDF excede o limite permitido.")
        text_parts.append(page_text)
    full_text = "\n".join(text_parts)
    if not full_text.strip():
        raise ValueError("PDF sem texto pesquisável; OCR não é executado automaticamente.")

    try:
        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            if len(pdf.pages) > MAX_PDF_PAGES:
                raise ValueError(f"PDF excede o limite de {MAX_PDF_PAGES} páginas.")
            tables_by_page = [page.extract_tables() or [] for page in pdf.pages]
        table_text, extracted_count = _pdf_tables_to_text(tables_by_page)
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(
            f"Não foi possível reconstruir as tabelas do PDF: {str(exc)[:200]}"
        ) from exc

    if not extracted_count:
        raise ValueError("PDF pesquisável, mas nenhuma linha tabular compatível foi identificada.")

    return parse_official_vacancy_text(
        full_text + "\n" + table_text,
        source_url=source_url,
        document_url=document_url,
        state=state,
        source_name=source_name,
        today=today,
        stale_after_days=stale_after_days,
    )


def listing_key(listing: OfficialVacancyListing | dict[str, Any]) -> str:
    """Chave idempotente por documento e conteúdo da linha, sem criar URL falsa."""
    payload = listing.to_dict() if isinstance(listing, OfficialVacancyListing) else dict(listing)
    stable = {
        key: payload.get(key)
        for key in (
            "document_url", "publication_date", "municipality_name", "state",
            "title", "quantity", "workplace", "contract_type", "salary",
            "education", "experience",
        )
    }
    digest = hashlib.sha256(
        repr(sorted(stable.items())).encode("utf-8")
    ).hexdigest()
    return digest


def official_source_host(url: str) -> str | None:
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower().rstrip(".")
    except (TypeError, ValueError):
        return None
    if parsed.scheme.lower() != "https" or not host or parsed.username or parsed.password:
        return None
    if host == "gov.br" or host.endswith(".gov.br"):
        return host
    return None


__all__ = [
    "OfficialVacancyListing",
    "listing_key",
    "official_source_host",
    "parse_official_vacancy_pdf",
    "parse_official_vacancy_text",
]
