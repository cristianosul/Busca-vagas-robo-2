"""Worker manual para listas públicas oficiais de vagas em PDF.

A pesquisa de descobertas já ocorreu no worker municipal. Este módulo localiza
links PDF em páginas governamentais HTTPS, consulta somente páginas permitidas
por robots.txt, extrai linhas tabulares e persiste registros separados das
candidatas. Não acessa redes sociais e não cria candidatas.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from html.parser import HTMLParser
import logging
import os
import re
from urllib.parse import urljoin, urlsplit

from app.job_page_fetcher import fetch_job_csv, fetch_job_page, fetch_job_pdf
from app.discovery_quality import UF_NAMES
from app.national_discovery import load_brazilian_municipalities
from app.official_job_lists import (
    OfficialVacancyListing,
    listing_key,
    official_source_host,
    parse_official_vacancy_pdf,
)
from app.brasilia_pdf_text_fallback import parse_brasilia_six_column_text
from app.official_sine_sources import verified_sine_source_id
from app.official_sine_html_csv import (
    discover_setades_csv_resources,
    is_setades_es_source,
    is_sinebahia_source,
    parse_setades_es_csv,
    parse_sinebahia_html,
)
from app.repository import connect, execute, init_db, save_official_vacancy_listing

logger = logging.getLogger("official_list_worker")

DEFAULT_SOURCE_LIMIT = 5
DEFAULT_MAX_DOCUMENTS_PER_SOURCE = 2
MAX_SETADES_RESOURCES_PER_SOURCE = 12
DEFAULT_STALE_AFTER_DAYS = 14
MAX_DISCOVERY_SCAN = 2500


@dataclass
class WorkerSummary:
    sources_scanned: int = 0
    sources_eligible: int = 0
    documents_found: int = 0
    documents_processed: int = 0
    listings_saved: int = 0
    listings_stale: int = 0
    listings_location_mismatch: int = 0
    failed: int = 0
    errors: list[str] = field(default_factory=list)


class _AnchorParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.items: list[tuple[str, str]] = []
        self._href: str | None = None
        self._parts: list[str] = []
        self._attributes: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() != "a":
            return
        if self._href is not None:
            self._finish()
        values = {key.lower(): value or "" for key, value in attrs}
        self._href = values.get("href") or None
        self._parts = []
        self._attributes = [
            values.get("title", ""),
            values.get("aria-label", ""),
            values.get("download", ""),
        ]

    def handle_data(self, data):
        if self._href is not None and data.strip():
            self._parts.append(data.strip())

    def handle_endtag(self, tag):
        if tag.lower() == "a" and self._href is not None:
            self._finish()

    def close(self):
        super().close()
        if self._href is not None:
            self._finish()

    def _finish(self):
        label = " ".join([*self._attributes, *self._parts])
        if self._href:
            self.items.append((self._href, label[:500]))
        self._href = None
        self._parts = []
        self._attributes = []


def _is_official_list_discovery(source: dict) -> bool:
    if not isinstance(source, dict):
        return False
    category = source.get("category")
    if isinstance(category, str) and category.lower().startswith("social:"):
        return False
    url = source.get("normalized_url")
    if not isinstance(url, str) or not official_source_host(url):
        return False
    result = source.get("result") if isinstance(source.get("result"), dict) else {}
    text = " ".join(str(result.get(key) or "") for key in ("title", "snippet"))
    folded = _fold(text)
    state = str(source.get("state") or "").upper()
    # As duas páginas abaixo têm estrutura própria já verificada; a aceitação
    # continua limitada à URL exata e à UF correspondente.
    if is_sinebahia_source(url):
        return state == "BA"
    if is_setades_es_source(url):
        return state == "ES"
    if state not in UF_NAMES:
        return False
    host = official_source_host(url) or ""
    city = _fold(str(source.get("municipality_name") or ""))
    state_name = _fold(UF_NAMES[state])
    has_state_context = (
        state.lower() in host.split(".")
        or state_name in folded
        or bool(city and city in folded)
    )
    has_vacancy_terms = any(term in folded for term in ("vaga", "vagas", "oportunidade", "emprego"))
    strong_list_cues = (
        "quadro de vagas",
        "lista de vagas",
        "listas de vagas",
        "vagas de emprego fgtas",
        "fgtas/sine",
        "listas sao atualizadas diariamente",
        "listas atualizadas diariamente",
        "vagas atualizadas diariamente",
        "vagas por municipio",
        "painel de vagas",
        "baixar a lista de vagas",
        "download das vagas",
    )
    has_fgtas_sine_signal = "fgtas" in folded and "sine" in folded

    # Alguns portais oficiais publicam a tabela de vagas em um endpoint de
    # documento (ex.: /documents/d/guest/...) sem a extensão .pdf.
    # Só aceitamos esse formato quando o próprio snippet expõe os cabeçalhos
    # típicos da tabela; o domínio .gov.br, a UF e os termos de vagas continuam
    # sendo exigidos pelas verificações acima.
    document_path = (urlsplit(url).path or "").lower()
    has_official_vacancy_table = (
        (
            document_path.endswith(".pdf")
            or "/documents/d/guest/" in document_path
        )
        and all(term in folded for term in ("vaga", "cidade", "quantidade", "salario"))
    )

    return has_state_context and has_vacancy_terms and (
        any(cue in folded for cue in strong_list_cues)
        or has_fgtas_sine_signal
        or has_official_vacancy_table
    )


def _fold(value: str) -> str:
    import unicodedata
    normalized = unicodedata.normalize("NFKD", str(value).casefold())
    return "".join(char for char in normalized if not unicodedata.combining(char))


def _pdf_links(html: str, page_url: str) -> list[tuple[str, str]]:
    parser = _AnchorParser()
    parser.feed(html)
    parser.close()
    source_host = official_source_host(page_url)
    found = []
    seen = set()
    for href, label in parser.items:
        try:
            url = urljoin(page_url, href.strip())
            parsed = urlsplit(url)
            host = official_source_host(url)
        except (TypeError, ValueError):
            continue
        if not host or not source_host:
            continue
        # O documento precisa estar em domínio governamental HTTPS; não seguimos
        # links para encurtadores, armazenamento privado ou domínios comerciais.
        if not (
            host == source_host
            or host.endswith("." + source_host)
            or source_host.endswith("." + host)
        ) and not (host.endswith(".gov.br") and source_host.endswith(".gov.br")):
            continue
        path = (parsed.path or "").lower()
        label_folded = _fold(label)
        if not path.endswith(".pdf") and not any(
            term in label_folded for term in ("quadro de vagas", "lista de vagas", "vagas do dia")
        ):
            continue
        normalized = url.split("#", 1)[0]
        if normalized not in seen:
            seen.add(normalized)
            found.append((normalized, label))
    return found


def _date_hint(value: str) -> date:
    match = re.search(r"(?<!\d)(\d{2})[._/-](\d{2})[._/-](20\d{2})(?!\d)", value)
    if match:
        try:
            return date(int(match.group(3)), int(match.group(2)), int(match.group(1)))
        except ValueError:
            pass
    match = re.search(r"(?<!\d)(20\d{2})[._/-](\d{2})[._/-](\d{2})(?!\d)", value)
    if match:
        try:
            return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        except ValueError:
            pass
    return date.min


def _source_trust_metadata(
    source_url: str,
    document_url: str,
    publication_date: str | None,
    *,
    stale_after_days: int = DEFAULT_STALE_AFTER_DAYS,
    today: date | None = None,
) -> tuple[dict, list[str]]:
    """Classifica origem, atualidade documental e disponibilidade separadamente.

    Só classifica como origem governamental quando a página de origem e o PDF
    final usam HTTPS em domínio .gov.br. Isso não confirma vaga individual ativa.
    """
    official_origin = bool(
        official_source_host(source_url)
        and official_source_host(document_url)
    )
    verified_source_id = verified_sine_source_id(source_url, document_url)
    origin_status = (
        "official_government_domain" if official_origin else "unverified"
    )
    sine_verification_status = (
        "verified_official_sine_source" if verified_source_id else "not_in_verified_sine_registry"
    )

    reference = today or date.today()
    parsed_date = None
    if isinstance(publication_date, str) and publication_date.strip():
        try:
            parsed_date = date.fromisoformat(publication_date.strip()[:10])
        except ValueError:
            parsed_date = None

    if parsed_date is None:
        freshness_status = "unknown"
    elif parsed_date > reference:
        freshness_status = "future"
    elif (reference - parsed_date).days > stale_after_days:
        freshness_status = "stale"
    else:
        freshness_status = "current"

    metadata = {
        "source_origin_status": origin_status,
        "sine_source_verification_status": sine_verification_status,
        "verified_sine_source_id": verified_source_id,
        "document_freshness_status": freshness_status,
        "availability_status": "not_confirmed",
    }
    if verified_source_id:
        warnings = [
            f"Fonte oficial SINE verificada no cadastro institucional ({verified_source_id}); isso confirma a origem da lista, não a disponibilidade da vaga."
        ]
    elif official_origin:
        warnings = [
            "Domínio governamental HTTPS identificado, mas a página/documento não consta no cadastro de fontes oficiais SINE verificadas; manter confiança institucional não confirmada."
        ]
    else:
        warnings = [
            "Origem governamental não confirmada pelos endereços da página e do PDF final; validar a origem antes de elevar a confiança institucional."
        ]
    warnings.append(
        "Disponibilidade atual não confirmada: o documento informa a oportunidade na data indicada, mas não garante que a vaga continue aberta neste momento."
    )
    if freshness_status == "unknown":
        warnings.append("Data de publicação não identificada ou inválida; atualidade não confirmada.")
    elif freshness_status == "future":
        warnings.append("Data de publicação futura em relação à data da análise; conferir o documento original.")
    elif freshness_status == "stale":
        warnings.append("Documento fora da janela de atualidade configurada; consultar uma lista mais recente.")
    return metadata, warnings


def _load_discoveries(scan_limit: int) -> list[dict]:
    with connect() as conn:
        rows = execute(
            conn,
            """
            SELECT id, municipality_code, municipality_name, state, category,
                   query, normalized_url, result_json, last_seen_at
            FROM discovery_results
            WHERE category NOT LIKE 'social:%%'
            ORDER BY last_seen_at DESC, id DESC
            LIMIT ?
            """,
            (scan_limit,),
        ).fetchall()
    results = []
    seen_urls = set()
    for row in rows:
        item = dict(row)
        url = item.get("normalized_url")
        if not isinstance(url, str) or url in seen_urls:
            continue
        seen_urls.add(url)
        import json
        try:
            item["result"] = json.loads(item.pop("result_json") or "{}")
        except (TypeError, ValueError):
            continue
        results.append(item)
    return results


def _source_documents(source: dict, *, max_documents: int) -> list[tuple[str, str]]:
    source_url = source["normalized_url"]
    path = (urlsplit(source_url).path or "").lower()
    # Alguns portais (como a Agência Brasília) servem o PDF diretamente em
    # endpoints documentais sem extensão .pdf. Nesses casos, não tente ler
    # o endereço como HTML: use o leitor de PDF, que valida MIME e assinatura.
    is_direct_document_endpoint = "/documents/d/guest/" in path
    if path.endswith(".pdf") or is_direct_document_endpoint:
        return [(source_url, source.get("result", {}).get("title", "PDF oficial"))]
    page = fetch_job_page(source_url)
    links = _pdf_links(page.html, page.final_url)
    links.sort(key=lambda item: _date_hint(item[0] + " " + item[1]), reverse=True)
    return links[:max_documents]


def _parse_brasilia_six_column_pdf(
    pdf_bytes: bytes,
    *,
    source_url: str,
    document_url: str,
    state: str,
    source_name: str,
    stale_after_days: int,
) -> list[OfficialVacancyListing]:
    """Lê o formato oficial da Agência Brasília: vaga, cidade, quantidade,
    salário, experiência comprovada e escolaridade.

    A coluna CIDADE contém regiões administrativas/local de trabalho do DF,
    não municípios IBGE. Por isso o município permanece Brasília e a região
    é guardada em workplace. Só ativa com cabeçalho completo e linhas validadas.
    """
    if state.upper() != "DF" or not official_source_host(source_url) or not official_source_host(document_url):
        return []
    try:
        import io
        import pdfplumber
        from pypdf import PdfReader
        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            tables_by_page = [page.extract_tables() or [] for page in pdf.pages]
            pdfplumber_text = "\n".join(page.extract_text() or "" for page in pdf.pages)
        reader = PdfReader(io.BytesIO(pdf_bytes), strict=False)
        reader_text = "\n".join(page.extract_text() or "" for page in reader.pages)
        # A extração que contém os cabeçalhos é preferida. Em empate, usamos
        # aquela com maior quantidade de texto legível.
        full_text = max(
            (reader_text, pdfplumber_text),
            key=lambda value: (
                all(term in _fold(value) for term in ("vaga", "cidade", "quantidade", "salario", "escolaridade")),
                len(value.strip()),
            ),
        )
    except Exception as exc:
        logger.debug("Leitura da tabela DF não disponível: %s", str(exc)[:160])
        return []

    folded_header = ("vaga", "cidade", "quantidade", "salario", "experiencia comprovada", "escolaridade")
    header_found = False
    rows: list[tuple[str, str, int, str, str, str]] = []
    seen: set[tuple] = set()
    for page_tables in tables_by_page:
        for table in page_tables:
            for raw_row in table or []:
                cells = [re.sub(r"\s+", " ", str(value or "")).strip() for value in raw_row]
                folded = [_fold(value).strip(" :.") for value in cells]
                if len(cells) >= 6 and all(
                    any(expected in cell for cell in folded)
                    for expected in folded_header
                ):
                    header_found = True
                    continue
                if not header_found or len(cells) < 6:
                    continue
                title, workplace, quantity_raw, salary, experience, education = cells[:6]
                quantity_match = re.fullmatch(r"\s*(\d{1,4})\s*", quantity_raw)
                experience_folded = _fold(experience).strip()
                if (
                    not title or len(title) < 3 or not workplace
                    or not quantity_match or not re.search(r"R\$\s*[\d.]+,\d{2}", salary)
                    or experience_folded not in {"sim", "nao"}
                    or not education or len(education) < 3
                ):
                    continue
                quantity = int(quantity_match.group(1))
                if not 1 <= quantity <= 10_000:
                    continue
                key = (_fold(title), _fold(workplace), quantity, _fold(salary), experience_folded, _fold(education))
                if key in seen:
                    continue
                seen.add(key)
                rows.append((title, workplace, quantity, salary, experience, education))
                if len(rows) > 5000:
                    raise ValueError("PDF excede o limite de registros por documento.")

    # Alguns PDFs têm texto legível, mas não expõem uma tabela estruturada a
    # pdfplumber.extract_tables(). O fallback valida os seis campos e deduplica.
    text_rows = parse_brasilia_six_column_text(full_text)
    for title, workplace, quantity, salary, experience, education in text_rows:
        key = (
            _fold(title), _fold(workplace), quantity, _fold(salary),
            _fold(experience), _fold(education),
        )
        if key in seen:
            continue
        seen.add(key)
        rows.append((title, workplace, quantity, salary, experience, education))
        if len(rows) > 5000:
            raise ValueError("PDF excede o limite de registros por documento.")
    if text_rows:
        header_found = True

    if not header_found or not rows:
        return []

    publication = None
    date_match = re.search(r"vagas\s+atualizadas\s+em\s+(\d{2})/(\d{2})/(20\d{2})", _fold(full_text))
    if date_match:
        try:
            publication = date(int(date_match.group(3)), int(date_match.group(2)), int(date_match.group(1)))
        except ValueError:
            publication = None
    if publication is None:
        date_match = re.search(r"(?<!\d)(\d{2})[./-](\d{2})[./-](20\d{2})(?!\d)", document_url)
        if date_match:
            try:
                publication = date(int(date_match.group(3)), int(date_match.group(2)), int(date_match.group(1)))
            except ValueError:
                publication = None
    today = date.today()
    stale = bool(publication and publication <= today and (today - publication).days > stale_after_days)
    status = "stale" if stale else "review"
    output = []
    for title, workplace, quantity, salary, experience, education in rows:
        warnings = [
            "Origem em documento oficial do Governo do Distrito Federal.",
            "A coluna Cidade representa região administrativa/local de trabalho, não município IBGE.",
            "O documento não identifica necessariamente a empresa contratante nem fornece link individual de candidatura.",
            "Disponibilidade atual não confirmada; registro mantido em revisão, sem candidata ou publicação.",
        ]
        if publication is None:
            warnings.append("Data de atualização não identificada; atualidade não confirmada.")
        elif stale:
            warnings.append("Documento fora da janela de atualidade configurada; consultar lista mais recente.")
        output.append(OfficialVacancyListing(
            municipality_name="Brasília",
            state="DF",
            title=title[:500],
            quantity=quantity,
            workplace=workplace[:500],
            contract_type=None,
            salary=salary[:200],
            education=education[:200],
            experience=experience[:100],
            publication_date=publication.isoformat() if publication else None,
            source_name=(source_name or "Agência Brasília")[:150],
            source_url=source_url,
            document_url=document_url,
            status=status,
            warnings=tuple(warnings),
        ))
    return output


def _municipalities_by_state() -> dict[str, set[str]]:
    """Índice local do IBGE para impedir atribuição de UF por suposição."""
    index: dict[str, set[str]] = {}
    for municipality in load_brazilian_municipalities():
        key = _fold(municipality.name)
        index.setdefault(key, set()).add(municipality.state.upper())
    return index


def _infer_workplace_municipality(
    listing, municipality_index: dict[str, set[str]]
) -> tuple[str, str] | None:
    """Infere local explícito mencionado nos detalhes, sem substituir por suposição.

    Só considera município presente no catálogo IBGE, com UF única, citado logo
    após um marcador de local ou nome de unidade/empresa (ex.: "Subway Timon").
    """
    details = _fold(str(getattr(listing, "details", None) or ""))
    if not details:
        return None
    current_city = _fold(str(getattr(listing, "municipality_name", "")))
    candidates: set[tuple[str, str]] = set()
    for city_name, states in municipality_index.items():
        if city_name == current_city or len(city_name) < 4 or len(states) != 1:
            continue
        pattern = re.compile(rf"(?<![a-z]){re.escape(city_name)}(?![a-z])")
        for match in pattern.finditer(details):
            prefix = details[max(0, match.start() - 35):match.start()]
            if match.start() <= 120 and re.search(
                r"\b(?:trabalhar em|subway|unidade|loja|posto)\s+$", prefix
            ):
                candidates.add((city_name, next(iter(states))))
                break
    if len(candidates) != 1:
        return None
    city_name, target_state = next(iter(candidates))
    return city_name.title(), target_state.upper()


def run_worker(
    *,
    source_limit: int = DEFAULT_SOURCE_LIMIT,
    max_documents_per_source: int = DEFAULT_MAX_DOCUMENTS_PER_SOURCE,
    stale_after_days: int = DEFAULT_STALE_AFTER_DAYS,
) -> WorkerSummary:
    for value, name, maximum in (
        (source_limit, "source_limit", 100),
        (max_documents_per_source, "max_documents_per_source", 10),
        (stale_after_days, "stale_after_days", 365),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
            raise ValueError(f"{name} deve ser inteiro entre 1 e {maximum}.")
    if str(os.getenv("PUBLISHING_ENABLED", "false")).strip().lower() in {"1", "true", "yes", "on"}:
        raise RuntimeError("Worker interrompido: PUBLISHING_ENABLED deve permanecer false.")

    init_db()
    summary = WorkerSummary()
    discoveries = _load_discoveries(min(MAX_DISCOVERY_SCAN, max(source_limit * 50, 100)))
    municipality_index = _municipalities_by_state()
    for source in discoveries:
        if summary.sources_eligible >= source_limit:
            break
        summary.sources_scanned += 1
        if not _is_official_list_discovery(source):
            continue
        summary.sources_eligible += 1
        source_url = source["normalized_url"]
        state = str(source.get("state") or "").upper()
        if not re.fullmatch(r"[A-Z]{2}", state):
            summary.failed += 1
            summary.errors.append(f"Descoberta {source.get('id')}: UF ausente ou inválida.")
            continue
        try:
            if is_sinebahia_source(source_url):
                documents = [(source_url, "sinebahia_html")]
            elif is_setades_es_source(source_url):
                page = fetch_job_page(source_url)
                if not is_setades_es_source(page.final_url):
                    raise ValueError("Página SETADES redirecionou para endereço não cadastrado.")
                es_municipalities = sorted({
                    item.name for item in load_brazilian_municipalities()
                    if str(item.state).upper() == "ES"
                })
                resources = discover_setades_csv_resources(
                    page.html, page.final_url, es_municipalities
                )
                documents = [
                    (resource_url, f"setades_csv|{city}")
                    for resource_url, city in resources[:MAX_SETADES_RESOURCES_PER_SOURCE]
                ]
                if not documents:
                    raise ValueError("Nenhum CSV SETADES com município ES validado pelo catálogo IBGE foi encontrado.")
            else:
                documents = _source_documents(source, max_documents=max_documents_per_source)
            summary.documents_found += len(documents)
        except Exception as exc:
            summary.failed += 1
            message = f"Fonte {source_url}: {str(exc)[:300]}"
            summary.errors.append(message)
            logger.warning("%s", message)
            continue

        for document_url, _label in documents:
            try:
                source_name = (
                    source.get("result", {}).get("title")
                    if isinstance(source.get("result"), dict)
                    else None
                ) or (urlsplit(source_url).hostname or "Fonte oficial")
                if _label == "sinebahia_html":
                    fetched = fetch_job_page(document_url)
                    if not is_sinebahia_source(fetched.final_url):
                        raise ValueError("Página SineBahia redirecionou para endereço não cadastrado.")
                    listings = parse_sinebahia_html(
                        fetched.html,
                        source_url=fetched.final_url,
                        today=date.today(),
                        stale_after_days=stale_after_days,
                    )
                    document_final_url = fetched.final_url
                elif _label.startswith("setades_csv|"):
                    municipality_name = _label.split("|", 1)[1]
                    fetched = fetch_job_csv(document_url)
                    listings = parse_setades_es_csv(
                        fetched.content,
                        municipality_name=municipality_name,
                        source_url=source_url,
                        document_url=fetched.final_url,
                        source_name=source_name,
                        today=date.today(),
                        stale_after_days=stale_after_days,
                    )
                    document_final_url = fetched.final_url
                else:
                    fetched = fetch_job_pdf(document_url)
                    listings = _parse_brasilia_six_column_pdf(
                        fetched.content,
                        source_url=source_url,
                        document_url=fetched.final_url,
                        state=state,
                        source_name=source_name,
                        stale_after_days=stale_after_days,
                    )
                    if not listings:
                        listings = parse_official_vacancy_pdf(
                            fetched.content,
                            source_url=source_url,
                            document_url=fetched.final_url,
                            state=state,
                            source_name=source_name,
                            stale_after_days=stale_after_days,
                        )
                    document_final_url = fetched.final_url
                summary.documents_processed += 1
                for listing in listings:
                    inferred_location = _infer_workplace_municipality(listing, municipality_index)
                    target_city = listing.municipality_name
                    target_state = str(listing.state or state).upper()
                    if inferred_location:
                        target_city, target_state = inferred_location
                    valid_states = municipality_index.get(_fold(target_city), set())
                    if target_state not in valid_states:
                        summary.listings_location_mismatch += 1
                        logger.warning(
                            "Linha ignorada: município %s não foi confirmado na UF %s pelo catálogo IBGE (UF da fonte: %s).",
                            target_city,
                            target_state,
                            state,
                        )
                        continue
                    listing_payload = listing.to_dict()
                    trust_metadata, trust_warnings = _source_trust_metadata(
                        source_url,
                        document_final_url,
                        listing.publication_date,
                        stale_after_days=stale_after_days,
                    )
                    listing_payload.update(trust_metadata)
                    listing_payload["warnings"] = [
                        *(listing_payload.get("warnings") or []),
                        *trust_warnings,
                    ]
                    listing_payload["municipality_name"] = target_city
                    listing_payload["state"] = target_state
                    saved = save_official_vacancy_listing(
                        listing_payload,
                        source_key=listing_key(listing_payload),
                    )
                    summary.listings_saved += 1
                    if listing.status == "stale":
                        summary.listings_stale += 1
                logger.info(
                    "Lista oficial processada: fonte=%s, linhas=%d, data=%s",
                    source_url,
                    len(listings),
                    listings[0].publication_date if listings else "não identificada",
                )
            except Exception as exc:
                summary.failed += 1
                message = f"Documento {document_url}: {str(exc)[:300]}"
                summary.errors.append(message)
                logger.warning("%s", message)

    logger.info(
        "Listas oficiais: fontes_analisadas=%d elegíveis=%d documentos=%d "
        "processados=%d registros_salvos=%d antigos=%d falhas=%d",
        summary.sources_scanned, summary.sources_eligible, summary.documents_found,
        summary.documents_processed, summary.listings_saved,
        summary.listings_stale, summary.failed,
    )
    logger.info("Candidatas criadas: 0 | Aprovação automática: DESATIVADA | Publicação: DESATIVADA")
    return summary


def _build_parser():
    parser = argparse.ArgumentParser(
        description="Extrai linhas de listas públicas oficiais de vagas sem criar candidatas."
    )
    parser.add_argument("--source-limit", type=int, default=DEFAULT_SOURCE_LIMIT)
    parser.add_argument("--max-documents-per-source", type=int, default=DEFAULT_MAX_DOCUMENTS_PER_SOURCE)
    parser.add_argument("--stale-after-days", type=int, default=DEFAULT_STALE_AFTER_DAYS)
    parser.add_argument("--log-level", default="INFO")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    level = getattr(logging, str(args.log_level).upper(), None)
    if not isinstance(level, int):
        parser.error("--log-level inválido.")
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        summary = run_worker(
            source_limit=args.source_limit,
            max_documents_per_source=args.max_documents_per_source,
            stale_after_days=args.stale_after_days,
        )
    except (ValueError, RuntimeError) as exc:
        logger.error("Worker não executado: %s", exc)
        return 2
    print(
        "RESUMO DAS LISTAS OFICIAIS: "
        f"fontes={summary.sources_eligible}, documentos={summary.documents_processed}, "
        f"registros={summary.listings_saved}, antigos={summary.listings_stale}, "
        f"localidade_incompativel={summary.listings_location_mismatch}, "
        f"falhas={summary.failed}"
    )
    print("Candidatas criadas: 0")
    print("Aprovação automática: DESATIVADA")
    print("Publicação automática: DESATIVADA")
    return 1 if summary.failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
