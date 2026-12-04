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
    # Campos adicionais preservados no payload para listas com estrutura SINE.
    details: str | None = None
    special_category: str | None = None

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
            details=None,
            special_category=None,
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


def _sine_page_fragments(page) -> list[tuple[float, float, str]]:
    """Extrai fragmentos com coordenadas para reconstruir tabelas SINE de 5 colunas."""
    fragments: list[tuple[float, float, str]] = []

    def visitor(text, cm, tm, font_dict, font_size):
        if not isinstance(text, str) or not text.strip():
            return
        try:
            x = float(tm[4])
            y = float(tm[5])
        except (TypeError, ValueError, IndexError):
            return
        cleaned = re.sub(r"\s+", " ", text).strip()
        if cleaned:
            fragments.append((y, x, cleaned))

    page.extract_text(visitor_text=visitor)
    return fragments


def _sine_lines(fragments: list[tuple[float, float, str]]) -> list[list[tuple[float, str]]]:
    """Agrupa fragmentos pela linha visual, tolerando pequenas diferenças de baseline."""
    ordered = sorted(fragments, key=lambda item: (-item[0], item[1]))
    groups: list[list[tuple[float, str]]] = []
    group_y: list[float] = []
    for y, x, text in ordered:
        if not groups or abs(y - (sum(group_y) / len(group_y))) > 4.0:
            groups.append([])
            group_y = []
        groups[-1].append((x, text))
        group_y.append(y)
    return groups


def _sine_header_positions(fragments: list[tuple[float, float, str]]) -> dict[str, float]:
    positions: dict[str, float] = {}
    for _y, x, text in fragments:
        folded = _fold(text).strip(" .:")
        if folded == "qt" and "quantity" not in positions:
            positions["quantity"] = x
        elif folded == "escolaridade" and "education" not in positions:
            positions["education"] = x
        elif folded == "experiencia" and "experience" not in positions:
            positions["experience"] = x
        elif folded == "detalhes" and "details" not in positions:
            positions["details"] = x
    return positions


def _normalize_sine_visual_text(line: str) -> str:
    """Recompõe palavras cujas letras iniciais foram separadas pelo PDF."""
    tokens = _fold(line).split()
    result: list[str] = []
    index = 0
    while index < len(tokens):
        if len(tokens[index]) == 1 and index + 1 < len(tokens):
            result.append(tokens[index] + tokens[index + 1])
            index += 2
        else:
            result.append(tokens[index])
            index += 1
    return " ".join(result)


def _sine_city_heading(line: str) -> str | None:
    folded = _normalize_sine_visual_text(line)
    if "vagas" not in folded or "disponiveis" not in folded:
        return None
    match = re.search(
        r"vagas\s+disponiveis\s*[-–]\s*(?:sine\s+)?(.+?)\s*[-–]\s*pi\b",
        folded,
    )
    if not match:
        return None
    city = re.sub(r"^sine\s+", "", match.group(1)).strip(" -–")
    city = re.sub(r"\s+", " ", city)
    if not city or len(city) > 80:
        return None
    return city.title()


def _repair_pdf_cell_text(value: str) -> str:
    """Une letras iniciais que o extrator PDF separa visualmente do restante."""
    value = re.sub(
        r"\b([A-ZÀ-Ý])\s+([a-zà-ÿ]{3,})\b",
        lambda match: match.group(1) + match.group(2),
        value,
    )
    value = re.sub(
        r"\b([a-zà-ÿ]{3,})\s+([A-ZÀ-Ý]{2,})\b",
        lambda match: match.group(1) + match.group(2).lower(),
        value,
    )
    value = re.sub(r"\s+([),.;:])", r"\1", value)
    value = re.sub(r"\(\s+", "(", value)
    return re.sub(r"\s+", " ", value).strip()


def _sine_row_cells(
    line: list[tuple[float, str]],
    positions: dict[str, float],
) -> list[str]:
    """Classifica fragmentos em quantidade, cargo, escolaridade, experiência e detalhes."""
    if not all(key in positions for key in ("quantity", "education", "experience", "details")):
        return []
    qx = positions["quantity"]
    education_start = positions["education"] - 18.0
    experience_start = positions["experience"] - 18.0
    details_start = positions["experience"] + 65.0
    quantity_limit = qx + max(20.0, min(38.0, (positions["education"] - qx) * 0.14))
    cells: list[list[str]] = [[] for _ in range(5)]
    for x, text in sorted(line, key=lambda item: item[0]):
        piece = text.strip()
        if not piece:
            continue
        if x < education_start and x <= quantity_limit and re.fullmatch(r"\d{1,4}", piece):
            cells[0].append(piece)
        elif x < education_start:
            cells[1].append(piece)
        elif x < experience_start:
            cells[2].append(piece)
        elif x < details_start:
            cells[3].append(piece)
        else:
            cells[4].append(piece)
    return [re.sub(r"\s+", " ", " ".join(cell)).strip() for cell in cells]


def _explicit_city_state(details: str | None) -> tuple[str, str] | None:
    """Reconhece local de trabalho escrito explicitamente como Município (UF)."""
    if not details:
        return None
    states = "AC|AL|AP|AM|BA|CE|DF|ES|GO|MA|MT|MS|MG|PA|PB|PR|PE|PI|RJ|RN|RS|RO|RR|SC|SP|SE|TO"
    match = re.search(
        rf"([A-Za-zÀ-ÿ][A-Za-zÀ-ÿ ]{{2,50}}?)\s*\(\s*({states})\s*\)",
        details,
        flags=re.IGNORECASE,
    )
    if not match:
        return None
    raw_city = match.group(1).strip(" ,;:-")
    folded_raw = _fold(raw_city)
    for connector in ("trabalhar em", "localizada em", "localizado em", "em"):
        index = folded_raw.rfind(connector)
        if index >= 0:
            raw_city = raw_city[index + len(connector):].strip()
            break
    # Alguns PDFs juntam "em" e o nome da cidade sem espaço ("emalto").
    raw_city = re.sub(r"^em(?=[A-Za-zÀ-ÿ])", "", raw_city, flags=re.IGNORECASE).strip()
    raw_city = re.sub(r"\s+", " ", raw_city)
    if len(raw_city) < 3:
        return None
    return raw_city.title(), match.group(2).upper()


def _parse_sine_five_column_pdf(
    pages,
    *,
    source_url: str,
    document_url: str,
    state: str,
    source_name: str,
    parsed_date: date | None,
    today: date | None,
    stale_after_days: int,
) -> list[OfficialVacancyListing]:
    """Lê quadros SINE com colunas Qt./Vagas/Escolaridade/Experiência/Detalhes.

    O município vem do título da seção/unidade. Linhas sem quantidade são
    deliberadamente ignoradas; a seção PCD é preservada separadamente.
    """
    reference = today or date.today()
    stale = bool(
        parsed_date is not None
        and parsed_date <= reference
        and (reference - parsed_date).days > stale_after_days
    )
    document_status = "stale" if stale else "review"
    current_city: str | None = None
    special_category: str | None = None
    inherited_positions: dict[str, float] = {}
    active: dict[str, str] | None = None
    records: list[OfficialVacancyListing] = []

    def save_active() -> None:
        nonlocal active
        if not active:
            return
        title = _clean_cell(_repair_pdf_cell_text(active.get("title", "")))
        if title and title.count("(") > title.count(")"):
            title += ")" * (title.count("(") - title.count(")"))
        qty = active.get("quantity", "")
        if not title or not re.fullmatch(r"\d{1,4}", qty):
            active = None
            return
        quantity = int(qty)
        if not 1 <= quantity <= 10_000 or not current_city:
            active = None
            return
        details = _clean_cell(_repair_pdf_cell_text(active.get("details", "")))
        row_state = state.upper()
        row_city = current_city
        explicit_location = _explicit_city_state(details)
        if explicit_location:
            row_city, row_state = explicit_location
        warnings = [
            "O documento oficial não identifica necessariamente a empresa contratante.",
            "O documento não fornece link individual de candidatura; consulte a unidade SINE indicada.",
            "Registro mantido em revisão; não é uma candidata aprovada nem uma publicação.",
        ]
        if parsed_date is None:
            warnings.append("Data de publicação não identificada no documento; atualidade não confirmada.")
        elif parsed_date > reference:
            warnings.append("Data do documento está no futuro; conferir a publicação original.")
        elif document_status == "stale":
            warnings.append("Documento fora da janela de atualidade configurada; conferir lista mais recente.")
        if special_category == "PCD":
            warnings.append("O documento identifica esta linha como exclusiva para pessoas com deficiência (PCD).")
        records.append(OfficialVacancyListing(
            municipality_name=row_city,
            state=row_state,
            title=title,
            quantity=quantity,
            workplace=None,
            contract_type=None,
            salary=None,
            education=_clean_cell(_repair_pdf_cell_text(active.get("education", ""))),
            experience=_clean_cell(_repair_pdf_cell_text(active.get("experience", ""))),
            publication_date=parsed_date.isoformat() if parsed_date else None,
            source_name=(source_name.strip()[:150] if source_name and source_name.strip() else "SINE / Agência pública de emprego"),
            source_url=source_url,
            document_url=document_url,
            status=document_status,
            warnings=tuple(warnings),
            details=details,
            special_category=special_category,
        ))
        active = None

    for page in pages:
        fragments = _sine_page_fragments(page)
        if not fragments:
            continue
        positions = _sine_header_positions(fragments)
        if all(key in positions for key in ("quantity", "education", "experience", "details")):
            inherited_positions = positions
        elif inherited_positions:
            positions = inherited_positions
        else:
            continue

        for line in _sine_lines(fragments):
            line_text = " ".join(text for _x, text in sorted(line, key=lambda item: item[0]))
            folded_line = _normalize_sine_visual_text(line_text)
            if "exclusivas para pessoas com deficiencia" in folded_line or (
                "pessoas com deficiencia" in folded_line and "pcd" in folded_line
            ):
                save_active()
                special_category = "PCD"
                continue
            heading_city = _sine_city_heading(line_text)
            if heading_city:
                save_active()
                current_city = heading_city
                special_category = None
                continue
            if (
                "escolaridade" in folded_line
                or "experiencia" in folded_line and "detalhes" in folded_line
                or folded_line.strip().startswith("qt")
                or "vagas disponiveis" in folded_line
                or "vagas disponivel" in folded_line
            ):
                continue

            cells = _sine_row_cells(line, positions)
            if not cells:
                continue
            quantity, title, education, experience, details = cells
            if re.fullmatch(r"\d{1,4}", quantity or "") and title:
                save_active()
                active = {
                    "quantity": quantity,
                    "title": title,
                    "education": education,
                    "experience": experience,
                    "details": details,
                }
                continue

            if title:
                # Títulos entre parênteses ou linhas sem quantidade podem ser
                # continuação de um cargo quebrado em duas linhas. Não criamos
                # registro quando a quantidade está ausente.
                if active and not education and not experience:
                    active["title"] = f"{active.get('title', '')} {title}".strip()
                    if details:
                        active["details"] = f"{active.get('details', '')} {details}".strip()
                else:
                    save_active()
                continue

            if active:
                for key, value in (
                    ("education", education),
                    ("experience", experience),
                    ("details", details),
                ):
                    if value:
                        active[key] = f"{active.get(key, '')} {value}".strip()

            if len(records) >= MAX_LISTINGS_PER_DOCUMENT:
                raise ValueError("PDF excede o limite de registros por documento.")

    save_active()
    return records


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
        sine_listings = _parse_sine_five_column_pdf(
            reader.pages,
            source_url=source_url,
            document_url=document_url,
            state=state,
            source_name=source_name,
            parsed_date=_publication_date(full_text, document_url) or _publication_date(full_text, source_url),
            today=today,
            stale_after_days=stale_after_days,
        )
        if sine_listings:
            return sine_listings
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
    # Mantém as chaves antigas das listas de 8 colunas: campos novos só
    # entram no hash quando realmente possuem conteúdo (ex.: detalhes/PCD).
    for key in ("details", "special_category"):
        if payload.get(key) is not None:
            stable[key] = payload[key]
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
