"""Leitores conservadores das fontes oficiais SineBahia (HTML) e SETADES/ES (CSV).

Este módulo não faz rede nem grava dados. Ele recebe conteúdo já obtido pelo
leitor HTTPS seguro e devolve OfficialVacancyListing em status review/stale.
Não cria candidatas, não confirma empresa ou candidatura individual e não publica.
"""
from __future__ import annotations

import csv
from dataclasses import dataclass, replace
from datetime import date, datetime
from html.parser import HTMLParser
import io
import re
import unicodedata
from urllib.parse import urljoin, urlsplit

from app.official_job_lists import OfficialVacancyListing


@dataclass(frozen=True)
class SineBahiaVacancyListing(OfficialVacancyListing):
    """Registro SineBahia com datas e ocorrência explicitamente tipadas."""
    source_published_date: str | None = None
    source_updated_date: str | None = None
    source_updated_at: str | None = None
    service_date: str | None = None
    source_row_occurrence: int | None = None
    section_municipality_name: str | None = None
    service_unit: str | None = None
    workplace_evidence: tuple[str, ...] = ()


SINEBAHIA_SOURCE_PATH = "/trabalho/280/vagas-do-dia-sinebahia"
SETADES_ES_SOURCE_PATH = "/dataset/vagas-de-emprego"
SETADES_ES_PACKAGE_ID = "c43d6653-634a-4e6e-bd66-c9ca3f6ee106"
MAX_SINEBAHIA_HTML_CHARS = 2_000_000
MAX_SETADES_CSV_BYTES = 2_000_000
MAX_SETADES_ROWS = 5_000


def _fold(value: object) -> str:
    normalized = unicodedata.normalize("NFKD", str(value or "").casefold())
    plain = "".join(ch for ch in normalized if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", plain).strip()


def _trusted_exact_url(url: str, *, hosts: set[str], path: str) -> bool:
    if not isinstance(url, str) or not url or len(url) > 2048:
        return False
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower().rstrip(".")
        return (
            parsed.scheme.lower() == "https"
            and host in hosts
            and parsed.port in (None, 443)
            and parsed.username is None
            and parsed.password is None
            and (parsed.path.rstrip("/") or "/") == path.rstrip("/")
        )
    except (TypeError, ValueError):
        return False


def is_sinebahia_source(url: str) -> bool:
    """True somente para a página institucional exata de vagas do SineBahia."""
    return _trusted_exact_url(
        url,
        hosts={"ba.gov.br", "www.ba.gov.br"},
        path=SINEBAHIA_SOURCE_PATH,
    )


def is_setades_es_source(url: str) -> bool:
    """True somente para o conjunto oficial de vagas da SETADES/ES."""
    return _trusted_exact_url(
        url,
        hosts={"dados.es.gov.br"},
        path=SETADES_ES_SOURCE_PATH,
    )


def _parse_br_date(value: str | None) -> date | None:
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return parsed.date()
    except ValueError:
        pass
    for pattern in (r"(?<!\d)(\d{2})/(\d{2})/(20\d{2})(?!\d)",
                    r"(?<!\d)(\d{2})[.-](\d{2})[.-](20\d{2})(?!\d)"):
        match = re.search(pattern, raw)
        if match:
            try:
                return date(int(match.group(3)), int(match.group(2)), int(match.group(1)))
            except ValueError:
                return None
    return None


def _status_and_warnings(
    parsed_date: date | None,
    *,
    today: date,
    stale_after_days: int,
    source_label: str,
) -> tuple[str, tuple[str, ...]]:
    if isinstance(stale_after_days, bool) or not isinstance(stale_after_days, int) or not 1 <= stale_after_days <= 365:
        raise ValueError("stale_after_days deve ficar entre 1 e 365.")
    stale = bool(
        parsed_date is not None
        and parsed_date <= today
        and (today - parsed_date).days > stale_after_days
    )
    status = "stale" if stale else "review"
    warnings = [
        f"Origem identificada na fonte oficial {source_label}; isso confirma a origem da lista, não a disponibilidade da vaga.",
        "A lista não confirma necessariamente a empresa contratante nem fornece link individual de candidatura.",
        "Registro mantido em revisão; não é candidata aprovada e não pode ser publicado automaticamente.",
        "Disponibilidade atual da vaga individual não confirmada.",
    ]
    if parsed_date is None:
        warnings.append("Última atualização da página não identificada; atualidade não confirmada.")
    elif parsed_date > today:
        warnings.append("Data da última atualização indicada está no futuro; conferir a página original.")
    elif stale:
        warnings.append("Página fora da janela de atualidade configurada; consultar uma versão mais recente.")
    return status, tuple(warnings)


class _VisibleTextParser(HTMLParser):
    """Extrai texto em linhas, descartando elementos não visíveis de navegação."""
    _SKIP = {"script", "style", "noscript", "nav", "header", "footer", "aside"}
    _BLOCK = {
        "address", "article", "blockquote", "br", "dd", "div", "dl", "dt",
        "h1", "h2", "h3", "h4", "h5", "h6", "li", "main", "ol", "p",
        "section", "table", "td", "th", "tr", "ul",
    }

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip_depth = 0

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if self.skip_depth:
            if tag in self._SKIP:
                self.skip_depth += 1
            return
        if tag in self._SKIP:
            self.skip_depth = 1
            return
        self.parts.append("\n" if tag in self._BLOCK else " ")

    def handle_endtag(self, tag):
        tag = tag.lower()
        if self.skip_depth:
            if tag in self._SKIP:
                self.skip_depth -= 1
            return
        if tag in self._BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip_depth:
            self.parts.append(data)

    def lines(self) -> list[str]:
        raw = "".join(self.parts)
        output = []
        for line in raw.replace("\r", "\n").split("\n"):
            cleaned = re.sub(r"\s+", " ", line).strip(" \t\u00a0#")
            if cleaned:
                output.append(cleaned)
        return output


def _sinebahia_section(line: str) -> tuple[str, date, str | None] | None:
    cleaned = re.sub(r"^#+\s*", "", line).strip()
    # A página publica cabeçalhos nos dois formatos: com "DIA" e apenas
    # com a data ao final. A âncora impede que uma data dentro da descrição
    # de uma vaga seja confundida com uma nova seção municipal.
    match = re.match(
        r"^vagas?\s+para\s+(.+?)\s+(?:dia\s+)?(\d{2}/\d{2}/20\d{2})$",
        _fold(cleaned),
    )
    if not match:
        return None
    raw_location = cleaned[cleaned.casefold().find("para") + 4:]
    raw_location = re.sub(
        r"\s+(?:dia\s+)?\d{2}/\d{2}/20\d{2}\s*$",
        "",
        raw_location,
        flags=re.IGNORECASE,
    ).strip(" -")
    parsed_date = _parse_br_date(match.group(2))
    if not parsed_date:
        return None

    folded_location = _fold(raw_location)
    if folded_location == "sinebahia capaz - shopping barra":
        return "Salvador", parsed_date, "SineBahia Capaz - Shopping Barra"

    workplace = None
    sac = re.search(r"\s*/\s*sac\s*$", raw_location, flags=re.IGNORECASE)
    if sac:
        raw_location = raw_location[:sac.start()].strip()
        workplace = "SAC"
    city = re.sub(r"\s+", " ", raw_location).strip(" -/")
    if not city or len(city) > 100:
        return None
    return city.title(), parsed_date, workplace


def _is_job_title(line: str) -> bool:
    value = re.sub(r"^#+\s*", "", line).strip()
    folded = _fold(value)
    if not value or len(value) > 130:
        return False
    if re.search(r"\b\d{1,4}\s+vagas?\b", folded):
        return False
    exclusions = (
        "vagas para ", "vaga para ", "exclusivas para ", "exclusiva para ",
        "pessoas com deficiencia", "salario", "beneficios", "ensino ",
        "superior ", "curso tecnico", "experiencia ", "sem experiencia",
        "nao exige experiencia", "atividade:", "desejavel:", "obrigatorio:",
        "possuir ", "jornada de trabalho:", "faixa etaria:", "referencias anteriores",
    )
    if any(folded.startswith(prefix) for prefix in exclusions):
        return False
    letters = [char for char in value if char.isalpha()]
    if len(letters) < 7:
        return False
    uppercase_ratio = sum(char.isupper() for char in letters) / len(letters)
    if uppercase_ratio < 0.82:
        return False
    if value.count(".") > 1:
        return False
    return True


def _sinebahia_page_dates(
    lines: list[str],
) -> tuple[date | None, date | None, str | None, str | None]:
    """Retorna data de publicação inicial, última atualização e horário textual.

    A data do cabeçalho 'VAGAS PARA ... DIA' é a data de atendimento, não a
    data da última atualização da página. Esta função mantém os conceitos separados.
    """
    text = _fold("\n".join(lines))
    published_match = re.search(
        r"\bpublicado\s*:\s*(\d{2}/\d{2}/20\d{2})", text
    )
    updated_match = re.search(
        r"\bultima atualizacao\s*:\s*(\d{2}/\d{2}/20\d{2})(?:\s+as\s+(\d{2}:\d{2}))?",
        text,
    )
    published_date = _parse_br_date(published_match.group(1)) if published_match else None
    updated_date = _parse_br_date(updated_match.group(1)) if updated_match else None
    updated_clock = updated_match.group(2) if updated_match else None
    updated_text = (
        f"{updated_date.strftime('%d/%m/%Y')} às {updated_clock}"
        if updated_date and updated_clock
        else (updated_date.strftime("%d/%m/%Y") if updated_date else None)
    )
    updated_at = (
        f"{updated_date.isoformat()}T{updated_clock}"
        if updated_date and updated_clock
        else (updated_date.isoformat() if updated_date else None)
    )
    return published_date, updated_date, updated_text, updated_at


def _clean_workplace_candidate(value: str) -> str | None:
    """Remove contexto de requisito/atividade que não representa município."""
    place = re.sub(r"\s+", " ", str(value or "")).strip(" \t\r\n.,;:-")
    place = re.sub(r"^(?:em)\s+", "", place, flags=re.IGNORECASE).strip()
    if not place:
        return None

    # Em linhas como "trabalhar em Lauro e Habilitação (B)", a expressão
    # depois de "e" é requisito de CNH, não parte do município.
    trailing_requirement = re.search(
        r"\s+e\s+(?:habilita[cç][aã]o|cnh|conhecimentos?\b|experi[eê]ncia\b|"
        r"carteira\b|sal[aá]rio\b|benef[ií]cios?\b)\b.*$",
        place,
        flags=re.IGNORECASE,
    )
    if trailing_requirement:
        place = place[:trailing_requirement.start()].strip()

    folded = _fold(place)
    non_place_patterns = (
        r"^(?:sob\s+regime|em\s+regime|regime\s+de\s+escala)\b",
        r"^(?:(?:na|em)\s+)?produ[cç][aã]o\b",
        r"^(?:na|no)\s+(?:atividade|fun[cç][aã]o|escala)\b",
        r"^(?:escala|turno|hor[aá]rio)\b",
        r"^(?:habilita[cç][aã]o|cnh|conhecimentos?)\b",
    )
    if any(re.search(pattern, folded) for pattern in non_place_patterns):
        return None
    return place or None


def _explicit_workplace_evidence(lines: list[str]) -> list[str]:
    """Extrai somente indícios nominais de local de trabalho.

    Não usa "residir em" como local de trabalho. O nome extraído continua sendo
    apenas evidência: a confirmação do município depende da validação IBGE.
    Expressões de escala, produção e requisitos de habilitação são descartadas.
    """
    evidence: list[str] = []
    patterns = (
        # Mantém a inicial maiúscula do nome próprio como um filtro conservador.
        # "em" é opcional porque a página também usa "trabalhar Lauro de Freitas".
        r"(?i:\b(?:disponibilidade\s+para\s+)?trabalhar)\s+(?:(?i:em)\s+)?"
        r"([A-ZÀ-Ü][A-Za-zÀ-ÿ'’\-]*(?:\s+(?:(?:de|da|do|das|dos|e)\s+)?"
        r"[A-ZÀ-Ü][A-Za-zÀ-ÿ'’\-]*){0,5})",
        r"(?i:\b(?:cidade|localidade|local|munic[ií]pio)\s+de\s+trabalho)\s*:\s*([^.;]+)",
    )
    for line in lines:
        folded = _fold(line)
        if "residir em" in folded or "residencia" in folded:
            continue
        for pattern in patterns:
            match = re.search(pattern, line)
            if not match:
                continue
            place = _clean_workplace_candidate(match.group(1))
            if place:
                normalized = f"Trabalhar em {place}"
                if _fold(normalized) not in {_fold(item) for item in evidence}:
                    evidence.append(normalized)
            break
    return evidence


def _parse_sinebahia_job(
    title: str,
    lines: list[str],
    *,
    city: str,
    workplace: str | None,
    service_date: date,
    source_published_date: date | None,
    source_updated_date: date | None,
    source_updated_text: str | None,
    source_updated_at: str | None,
    source_url: str,
    today: date,
    stale_after_days: int,
) -> SineBahiaVacancyListing | None:
    quantity = None
    retained: list[str] = []
    for line in lines:
        match = re.search(r"(?<!\d)(\d{1,4})\s+vagas?\b", _fold(line))
        if match:
            candidate = int(match.group(1))
            if 1 <= candidate <= 10_000:
                quantity = candidate
            continue
        retained.append(line)
    if quantity is None:
        return None

    education = None
    experience = None
    salary = None
    for line in retained:
        folded = _fold(line)
        if education is None and (
            folded.startswith(("ensino ", "superior ", "curso tecnico", "fundamental ", "medio "))
        ):
            education = line[:500]
        if experience is None and (
            "experiencia" in folded
            or "sem experiencia" in folded
            or "nao exige experiencia" in folded
        ):
            experience = line[:300]
        if salary is None and ("r$" in folded or folded.startswith("salario")):
            salary = re.sub(r"^sal[aá]rio\s*:\s*", "", line, flags=re.IGNORECASE)[:200]

    pcd = any(
        " pcd" in f" {_fold(line)} " or "pessoa com deficiencia" in _fold(line)
        for line in retained
    ) or "pcd" in _fold(title)
    workplace_evidence = _explicit_workplace_evidence(retained)
    details_parts = []
    # O worker municipal limita a inferência a evidências explícitas próximas
    # ao início dos detalhes; por isso preservamos essas frases primeiro.
    details_parts.extend(workplace_evidence)
    if source_updated_text:
        details_parts.append(f"Última atualização informada pela página: {source_updated_text}")
    if source_published_date:
        details_parts.append(
            f"Publicação inicial informada pela página: {source_published_date.strftime('%d/%m/%Y')}"
        )
    details_parts.append(f"Data de atendimento indicada na seção: {service_date.strftime('%d/%m/%Y')}")
    details_parts.extend(retained)
    details = "\n".join(details_parts)[:4000] or None

    status, warnings = _status_and_warnings(
        source_updated_date,
        today=today,
        stale_after_days=stale_after_days,
        source_label="SineBahia",
    )
    if source_updated_date and service_date > today:
        warnings = (*warnings, "A lista é destinada a uma data futura de atendimento; isso não significa que a página foi atualizada no futuro.")
    warnings = (*warnings, "O município do cabeçalho identifica a seção de atendimento; não confirma, por si só, o município onde a vaga será exercida.")
    if workplace:
        warnings = (*warnings, "A seção identifica uma unidade de atendimento; ela não deve ser confundida com o local de trabalho da vaga.")
    if workplace_evidence:
        warnings = (*warnings, "Há indicação textual de local de trabalho; a cidade só será atribuída após validação pelo catálogo IBGE.")
    if pcd:
        warnings = (*warnings, "A descrição identifica uma oportunidade destinada ou acessível a pessoas com deficiência (PCD).")
    return SineBahiaVacancyListing(
        municipality_name=city,
        state="BA",
        title=title[:500],
        quantity=quantity,
        # A seção/unidade não é o local de trabalho; preservamos em service_unit.
        workplace=None,
        contract_type=None,
        salary=salary,
        education=education,
        experience=experience,
        # publication_date representa a última atualização da página, não o dia de atendimento.
        publication_date=source_updated_date.isoformat() if source_updated_date else None,
        source_name="SineBahia - Vagas do Dia",
        source_url=source_url,
        document_url=source_url,
        status=status,
        warnings=tuple(warnings),
        details=details,
        special_category="PCD" if pcd else None,
        source_published_date=source_published_date.isoformat() if source_published_date else None,
        source_updated_date=source_updated_date.isoformat() if source_updated_date else None,
        source_updated_at=source_updated_at,
        service_date=service_date.isoformat(),
        section_municipality_name=city,
        service_unit=workplace,
        workplace_evidence=tuple(workplace_evidence),
    )


def _preserve_repeated_sinebahia_rows(
    records: list[OfficialVacancyListing],
) -> list[OfficialVacancyListing]:
    """Dá identidade local a linhas idênticas repetidas no mesmo documento.

    A ocorrência é acrescentada aos detalhes somente quando há duplicidade
    exata, fazendo a chave de conteúdo persistente diferenciar cada linha.
    """
    def fingerprint(item: OfficialVacancyListing) -> tuple:
        return (
            item.document_url, item.publication_date, item.municipality_name,
            item.state, item.title, item.quantity, item.workplace,
            item.contract_type, item.salary, item.education, item.experience,
            item.details, item.special_category,
        )

    totals: dict[tuple, int] = {}
    for item in records:
        key = fingerprint(item)
        totals[key] = totals.get(key, 0) + 1
    seen: dict[tuple, int] = {}
    output: list[OfficialVacancyListing] = []
    for item in records:
        key = fingerprint(item)
        seen[key] = seen.get(key, 0) + 1
        total = totals[key]
        if total > 1:
            marker = f"Ocorrência repetida no documento: {seen[key]}/{total}"
            details = f"{item.details or ''}\n{marker}".strip()
            item = replace(
                item,
                details=details,
                source_row_occurrence=seen[key],
            )
        output.append(item)
    return output


def parse_sinebahia_html(
    html: str,
    *,
    source_url: str,
    today: date | None = None,
    stale_after_days: int = 14,
) -> list[OfficialVacancyListing]:
    """Interpreta a página oficial sem confundir atualização e dia da lista.

    A data da seção 'VAGAS PARA ... DIA' vai para os detalhes como data de
    atendimento. A última atualização da página alimenta publication_date e
    a classificação de atualidade. Linhas idênticas repetidas são preservadas.
    Todos os registros permanecem em review ou stale.
    """
    if not is_sinebahia_source(source_url):
        raise ValueError("URL de origem não corresponde à página oficial de vagas do SineBahia.")
    if not isinstance(html, str) or not html.strip():
        raise ValueError("HTML do SineBahia está vazio.")
    if len(html) > MAX_SINEBAHIA_HTML_CHARS:
        raise ValueError("HTML do SineBahia excede o limite permitido.")
    parser = _VisibleTextParser()
    parser.feed(html)
    lines = parser.lines()
    (
        source_published_date,
        source_updated_date,
        source_updated_text,
        source_updated_at,
    ) = _sinebahia_page_dates(lines)
    reference = today or date.today()
    city = None
    section_date = None
    section_workplace = None
    active_title = None
    active_lines: list[str] = []
    records: list[OfficialVacancyListing] = []

    def flush():
        nonlocal active_title, active_lines
        if active_title and city and section_date:
            listing = _parse_sinebahia_job(
                active_title,
                active_lines,
                city=city,
                workplace=section_workplace,
                service_date=section_date,
                source_published_date=source_published_date,
                source_updated_date=source_updated_date,
                source_updated_text=source_updated_text,
                source_updated_at=source_updated_at,
                source_url=source_url,
                today=reference,
                stale_after_days=stale_after_days,
            )
            if listing:
                records.append(listing)
                if len(records) > MAX_SETADES_ROWS:
                    raise ValueError("Página SineBahia excede o limite de registros por documento.")
        active_title = None
        active_lines = []

    for line in lines:
        heading = _sinebahia_section(line)
        if heading:
            flush()
            city, section_date, section_workplace = heading
            continue
        if _is_job_title(line):
            flush()
            active_title = re.sub(r"^#+\s*", "", line).strip()[:500]
            continue
        if active_title:
            active_lines.append(line)
    flush()
    return _preserve_repeated_sinebahia_rows(records)


class _ResourceLinkParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links: list[str] = []
        self.href: str | None = None

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "a":
            values = {key.lower(): value or "" for key, value in attrs}
            self.href = values.get("href") or None

    def handle_endtag(self, tag):
        if tag.lower() == "a":
            self.href = None

    def handle_data(self, data):
        if self.href and data.strip():
            self.links.append(self.href)


def discover_setades_csv_resources(
    html: str,
    page_url: str,
    es_municipality_names: list[str] | tuple[str, ...] | set[str],
) -> list[tuple[str, str]]:
    """Localiza apenas CSVs de recursos do dataset oficial e resolve a cidade pelo IBGE.

    O nome do arquivo deve corresponder exatamente ao nome normalizado de um
    município do ES (ex.: vagas_nova_venecia.csv). URLs externas, recursos de
    outro dataset e municípios não reconhecidos são descartados.
    """
    if not is_setades_es_source(page_url):
        raise ValueError("Página de origem não corresponde ao dataset oficial da SETADES/ES.")
    if not isinstance(html, str) or not html.strip() or len(html) > MAX_SINEBAHIA_HTML_CHARS:
        raise ValueError("HTML do dataset SETADES/ES vazio ou acima do limite.")
    city_by_slug = {
        re.sub(r"[^a-z0-9]+", "_", _fold(name)).strip("_"): str(name)
        for name in es_municipality_names
        if isinstance(name, str) and name.strip()
    }
    parser = _ResourceLinkParser()
    parser.feed(html)
    found: list[tuple[str, str]] = []
    seen: set[str] = set()
    for href in parser.links:
        absolute = urljoin(page_url, href)
        try:
            parsed = urlsplit(absolute)
            host = (parsed.hostname or "").lower().rstrip(".")
            match = re.fullmatch(
                rf"/dataset/{re.escape(SETADES_ES_PACKAGE_ID)}/resource/[0-9a-fA-F-]{{36}}/download/vagas_([a-z0-9_]+)\.csv",
                parsed.path,
                flags=re.IGNORECASE,
            )
        except (TypeError, ValueError):
            continue
        if (
            parsed.scheme.lower() != "https"
            or host != "dados.es.gov.br"
            or parsed.port not in (None, 443)
            or parsed.username is not None
            or parsed.password is not None
            or not match
        ):
            continue
        slug = match.group(1).lower()
        city = city_by_slug.get(slug)
        normalized_url = absolute.split("#", 1)[0]
        if not city or normalized_url in seen:
            continue
        seen.add(normalized_url)
        found.append((normalized_url, city))
    return found


def _normalize_csv_header(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", _fold(value)).strip()


def _parse_quantity(value: object) -> int | None:
    raw = str(value or "").strip().replace(",", ".")
    if not re.fullmatch(r"\d+(?:\.0+)?", raw):
        return None
    try:
        result = int(float(raw))
    except (TypeError, ValueError, OverflowError):
        return None
    return result if 1 <= result <= 10_000 else None


def parse_setades_es_csv(
    content: bytes | str,
    *,
    municipality_name: str,
    source_url: str,
    document_url: str,
    source_name: str = "SETADES/ES - Agências Estaduais do Trabalhador",
    today: date | None = None,
    stale_after_days: int = 14,
) -> list[OfficialVacancyListing]:
    """Interpreta CSVs SETADES com os campos VAGA/QUANTIDADE/dataAtualizacao/posto."""
    if not is_setades_es_source(source_url):
        raise ValueError("URL de origem não corresponde ao dataset oficial da SETADES/ES.")
    try:
        document = urlsplit(document_url)
        document_port = document.port
    except (TypeError, ValueError) as exc:
        raise ValueError("URL do CSV SETADES/ES inválida ou não autorizada.") from exc
    if (
        document.scheme.lower() != "https"
        or (document.hostname or "").lower().rstrip(".") != "dados.es.gov.br"
        or document_port not in (None, 443)
        or document.username is not None
        or document.password is not None
        or not (resource_match := re.fullmatch(
            rf"/dataset/{re.escape(SETADES_ES_PACKAGE_ID)}/resource/[0-9a-fA-F-]{{36}}/download/vagas_([a-z0-9_]+)\.csv",
            document.path,
            flags=re.IGNORECASE,
        ))
    ):
        raise ValueError("CSV fora do recurso oficial autorizado do dataset SETADES/ES.")
    if not isinstance(municipality_name, str) or not municipality_name.strip() or len(municipality_name) > 100:
        raise ValueError("Município ES não identificado no catálogo do IBGE.")
    expected_city_slug = re.sub(r"[^a-z0-9]+", "_", _fold(municipality_name)).strip("_")
    if resource_match.group(1).lower() != expected_city_slug:
        raise ValueError("Município do CSV não corresponde ao recurso identificado no catálogo IBGE.")

    if isinstance(content, bytes):
        if not content or len(content) > MAX_SETADES_CSV_BYTES:
            raise ValueError("CSV ausente ou acima do limite de tamanho permitido.")
        try:
            text = content.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = content.decode("cp1252")
    elif isinstance(content, str):
        if not content.strip() or len(content.encode("utf-8")) > MAX_SETADES_CSV_BYTES:
            raise ValueError("CSV ausente ou acima do limite de tamanho permitido.")
        text = content.lstrip("\ufeff")
    else:
        raise ValueError("Conteúdo CSV deve ser bytes ou texto.")

    sample = text[:8192]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(text, newline=""), dialect=dialect)
    if not reader.fieldnames:
        raise ValueError("CSV SETADES sem cabeçalho.")
    columns = {_normalize_csv_header(name): name for name in reader.fieldnames if name}

    def find_column(*names: str) -> str | None:
        for name in names:
            key = _normalize_csv_header(name)
            if key in columns:
                return columns[key]
        return None

    col_title = find_column("VAGA")
    col_quantity = find_column("QUANTIDADE")
    col_updated = find_column("dataAtualizacao", "data atualizacao")
    col_post = find_column("posto")
    if not all((col_title, col_quantity, col_updated, col_post)):
        raise ValueError("CSV SETADES não contém os campos obrigatórios VAGA, QUANTIDADE, dataAtualizacao e posto.")

    col_code = find_column("CODIGO DA VAGA", "CODIGO")
    col_description = find_column("DESCRICAO DA VAGA", "DESCRICAO")
    col_qualification = find_column("EXIGENCIA DE QUALIFICACAO", "QUALIFICACAO")
    col_education = find_column("EXIGENCIA DE ESCOLARIZACAO", "ESCOLARIZACAO", "ESCOLARIDADE")

    reference = today or date.today()
    records: list[OfficialVacancyListing] = []
    seen: set[tuple[str, str, str]] = set()
    for index, row in enumerate(reader, start=1):
        if index > MAX_SETADES_ROWS:
            raise ValueError("CSV SETADES excede o limite de linhas por recurso.")
        title = re.sub(r"\s+", " ", str(row.get(col_title) or "")).strip()
        quantity = _parse_quantity(row.get(col_quantity))
        if not title or len(title) < 3 or not quantity:
            continue
        code = str(row.get(col_code) or "").strip() if col_code else ""
        updated_value = str(row.get(col_updated) or "").strip()
        parsed_date = _parse_br_date(updated_value)
        post = re.sub(r"\s+", " ", str(row.get(col_post) or "")).strip() or None
        description = str(row.get(col_description) or "").strip() if col_description else ""
        qualification = str(row.get(col_qualification) or "").strip() if col_qualification else ""
        education = str(row.get(col_education) or "").strip() if col_education else ""
        # O código oficial é a chave preferencial. Sem código, preservamos a
        # linha pela posição no CSV para não fundir duas vagas legítimas com o
        # mesmo cargo e data em postos diferentes.
        unique_key = ("code", code) if code else ("row", str(index))
        if unique_key in seen:
            continue
        seen.add(unique_key)

        status, warnings = _status_and_warnings(
            parsed_date,
            today=reference,
            stale_after_days=stale_after_days,
            source_label="SETADES/ES",
        )
        details_parts = []
        if code:
            details_parts.append(f"Código da vaga: {code}")
        if description:
            details_parts.append(f"Descrição da vaga: {description}")
        if qualification:
            details_parts.append(f"Exigência de qualificação: {qualification}")
        details = "\n".join(details_parts)[:4000] or None
        folded_all = _fold(" ".join((title, description, qualification)))
        pcd = "pcd" in folded_all or "pessoa com deficiencia" in folded_all
        if pcd:
            warnings = (*warnings, "A linha contém indicação explícita de PCD; confirmar os critérios da oportunidade na fonte original.")
        records.append(OfficialVacancyListing(
            municipality_name=municipality_name.strip().title(),
            state="ES",
            title=title[:500],
            quantity=quantity,
            workplace=post[:500] if post else None,
            contract_type=None,
            salary=None,
            education=education[:500] if education else None,
            experience=None,
            publication_date=parsed_date.isoformat() if parsed_date else None,
            source_name=source_name[:150],
            source_url=source_url,
            document_url=document_url,
            status=status,
            warnings=warnings,
            details=details,
            special_category="PCD" if pcd else None,
        ))
    return records


__all__ = [
    "discover_setades_csv_resources",
    "is_setades_es_source",
    "is_sinebahia_source",
    "parse_setades_es_csv",
    "parse_sinebahia_html",
]
