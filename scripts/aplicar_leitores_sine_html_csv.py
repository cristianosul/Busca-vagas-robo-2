"""Aplica a integração SineBahia HTML + SETADES/ES CSV ao Robô 2.

Execute na raiz de um clone atualizado de cristianosul/Busca-vagas-robo-2:
    python scripts/aplicar_leitores_sine_html_csv.py

O script valida todos os pontos de encaixe antes de escrever qualquer arquivo.
Se a versão do repositório não corresponder exatamente à versão-base esperada,
interrompe sem alterar nada.
"""
from __future__ import annotations

from pathlib import Path
import os
import sys

ROOT = Path.cwd()


def replace_exact(text: str, old: str, new: str, filename: str) -> str:
    count = text.count(old)
    if count != 1:
        raise RuntimeError(
            f"{filename}: esperado encontrar exatamente 1 bloco de integração; encontrado(s): {count}. "
            "Nenhum arquivo foi alterado. Atualize o repositório ou revise a integração manualmente."
        )
    return text.replace(old, new, 1)


def patch_registry(text: str) -> str:
    if '"source_id": "sinebahia_ba_vagas"' in text or '"source_id": "setades_es_vagas"' in text:
        raise RuntimeError("Cadastro SINE parcialmente ou previamente alterado; não será sobrescrito automaticamente.")
    anchor = "\n)\n\n\ndef _https_host_path"
    additions = '''
    {
        "source_id": "sinebahia_ba_vagas",
        "source_hosts": (
            ("ba.gov.br", "/trabalho/280/vagas-do-dia-sinebahia"),
            ("www.ba.gov.br", "/trabalho/280/vagas-do-dia-sinebahia"),
        ),
        "document_hosts": ("ba.gov.br", "www.ba.gov.br"),
        "document_paths": ("/trabalho/280/vagas-do-dia-sinebahia",),
    },
    {
        "source_id": "setades_es_vagas",
        "source_hosts": (("dados.es.gov.br", "/dataset/vagas-de-emprego"),),
        "document_hosts": ("dados.es.gov.br",),
        "document_paths": ("/dataset/c43d6653-634a-4e6e-bd66-c9ca3f6ee106/resource",),
    },
)\n\n\ndef _https_host_path'''
    text = replace_exact(text, anchor, additions, "app/official_sine_sources.py")
    matcher_old = '''    source_host, source_path = source
    document_host, _document_path = document
    for entry in VERIFIED_SINE_SOURCES:
        source_matches = any(
            source_host == host
            and (
                source_path.rstrip("/") == prefix.rstrip("/")
                or source_path.rstrip("/").startswith(prefix.rstrip("/") + "/")
            )
            for host, prefix in entry["source_hosts"]
        )
        if source_matches and document_host in entry["document_hosts"]:
            return entry["source_id"]
'''
    matcher_new = '''    source_host, source_path = source
    document_host, document_path = document
    for entry in VERIFIED_SINE_SOURCES:
        source_matches = any(
            source_host == host
            and (
                source_path.rstrip("/") == prefix.rstrip("/")
                or source_path.rstrip("/").startswith(prefix.rstrip("/") + "/")
            )
            for host, prefix in entry["source_hosts"]
        )
        allowed_document_paths = entry.get("document_paths")
        document_path_matches = (
            not allowed_document_paths
            or any(
                document_path.rstrip("/") == prefix.rstrip("/")
                or document_path.rstrip("/").startswith(prefix.rstrip("/") + "/")
                for prefix in allowed_document_paths
            )
        )
        if (
            source_matches
            and document_host in entry["document_hosts"]
            and document_path_matches
        ):
            return entry["source_id"]
'''
    return replace_exact(text, matcher_old, matcher_new, "app/official_sine_sources.py")


def patch_fetcher(text: str) -> str:
    if "class FetchedJobCSV" in text or "def fetch_job_csv(" in text:
        raise RuntimeError("Leitor CSV já existe ou arquivo está parcialmente alterado; sem alterações.")
    text = replace_exact(
        text,
        "MAX_PDF_BYTES = 8_000_000\n",
        "MAX_PDF_BYTES = 8_000_000\nMAX_CSV_BYTES = 2_000_000\n",
        "app/job_page_fetcher.py",
    )
    dataclass_anchor = "@dataclass(frozen=True)\nclass FetchedJobPage:"
    csv_dataclass = '''@dataclass(frozen=True)
class FetchedJobCSV:
    """CSV público obtido com HTTPS, DNS/IP validado, robots.txt e limite de bytes."""

    requested_url: str
    final_url: str
    status_code: int
    content_type: str
    content: bytes
    redirects: tuple[str, ...]
    robots_checked: bool


@dataclass(frozen=True)
class FetchedJobPage:'''
    text = replace_exact(text, dataclass_anchor, csv_dataclass, "app/job_page_fetcher.py")

    csv_function = r'''def fetch_job_csv(
    url: str, *, max_bytes: int = MAX_CSV_BYTES
) -> FetchedJobCSV:
    """Obtém CSV público com os mesmos controles HTTPS, DNS, redirects e robots.

    O redirecionamento precisa permanecer no mesmo hostname do recurso original.
    O conteúdo não é executado nem interpretado nesta camada; apenas devolvido
    após validação de tipo, limite de tamanho e rejeição de resposta HTML/PDF.
    """
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or not 1 <= max_bytes <= MAX_SECURE_RESPONSE_BYTES:
        raise JobPageFetchError("Limite de resposta inválido.", code="invalid_size_limit")
    original = _check_url(url)
    original_host = _canonical_hostname(original.hostname)
    deadline = monotonic() + MAX_TOTAL_SECONDS
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/csv,application/csv,application/vnd.ms-excel,text/plain,application/octet-stream;q=0.8",
        "Accept-Encoding": "gzip, deflate",
        "Connection": "close",
    }
    redirects: list[str] = []
    current_url = url

    try:
        with httpx.Client(
            timeout=REQUEST_TIMEOUT_SECONDS,
            follow_redirects=False,
            headers=headers,
            trust_env=False,
            verify=True,
        ) as client:
            for redirect_number in range(MAX_REDIRECTS + 1):
                _remaining_time(deadline)
                parsed = _check_url(current_url)
                if _canonical_hostname(parsed.hostname) != original_host:
                    raise JobPageFetchError(
                        "Redirecionamento do CSV para outro host foi bloqueado.",
                        code="cross_host_redirect",
                    )
                allowed, crawl_interval = _robots_allows(client, current_url, deadline)
                if not allowed:
                    raise JobPageFetchError(
                        "A regra de robots.txt não permite acessar este CSV.",
                        code="robots_disallowed",
                    )
                status, response_headers, body, _ = _request_once(
                    client,
                    current_url,
                    deadline,
                    max_bytes=max_bytes,
                    minimum_interval=crawl_interval,
                )
                if status in REDIRECT_STATUSES:
                    if redirect_number >= MAX_REDIRECTS:
                        raise JobPageFetchError(
                            "Limite de redirecionamentos excedido.",
                            code="too_many_redirects",
                        )
                    location = response_headers.get("location")
                    if not location:
                        raise JobPageFetchError(
                            "Redirecionamento sem endereço de destino.",
                            code="invalid_redirect",
                        )
                    next_url = urljoin(current_url, location)
                    parsed_next = _check_url(next_url)
                    if _canonical_hostname(parsed_next.hostname) != original_host:
                        raise JobPageFetchError(
                            "Redirecionamento do CSV para outro host foi bloqueado.",
                            code="cross_host_redirect",
                        )
                    redirects.append(next_url)
                    current_url = next_url
                    continue
                if status < 200 or status >= 300:
                    raise JobPageFetchError(
                        f"O CSV retornou HTTP {status}.",
                        code=f"http_{status}" if status in (403, 429) else "http_status",
                    )
                content_type = response_headers.get("content-type", "").lower()
                allowed_types = (
                    "text/csv", "application/csv", "application/vnd.ms-excel",
                    "text/plain", "application/octet-stream",
                )
                if content_type and not any(marker in content_type for marker in allowed_types):
                    raise JobPageFetchError(
                        "O endereço não retornou um tipo de conteúdo CSV permitido.",
                        code="invalid_content_type",
                    )
                stripped = body.lstrip()
                if not body or stripped.startswith(b"<") or body.startswith(b"%PDF-"):
                    raise JobPageFetchError(
                        "A resposta não parece ser um CSV válido.",
                        code="invalid_csv",
                    )
                _remaining_time(deadline)
                return FetchedJobCSV(
                    requested_url=url,
                    final_url=current_url,
                    status_code=status,
                    content_type=content_type or "text/csv",
                    content=body,
                    redirects=tuple(redirects),
                    robots_checked=True,
                )
    except JobPageFetchError:
        raise
    except (httpx.HTTPError, TimeoutError) as exc:
        raise JobPageFetchError(
            "A leitura do CSV falhou ou excedeu o prazo.",
            code="network_or_timeout",
        ) from exc

    raise JobPageFetchError("Não foi possível obter o CSV.", code="fetch_error")


'''
    text = replace_exact(text, "__all__ = [\n", csv_function + "__all__ = [\n", "app/job_page_fetcher.py")
    text = replace_exact(
        text,
        '    "FetchedJobPDF",\n',
        '    "FetchedJobCSV",\n    "FetchedJobPDF",\n',
        "app/job_page_fetcher.py",
    )
    text = replace_exact(
        text,
        '    "fetch_job_page",\n',
        '    "fetch_job_csv",\n    "fetch_job_page",\n',
        "app/job_page_fetcher.py",
    )
    return text


def patch_worker(text: str) -> str:
    if "app.official_sine_html_csv" in text or "sinebahia_html" in text:
        raise RuntimeError("Worker já contém integração especial ou está parcialmente alterado; sem alterações.")
    text = replace_exact(
        text,
        "from app.job_page_fetcher import fetch_job_page, fetch_job_pdf",
        "from app.job_page_fetcher import fetch_job_csv, fetch_job_page, fetch_job_pdf",
        "app/official_list_worker.py",
    )
    text = replace_exact(
        text,
        "from app.official_sine_sources import verified_sine_source_id\n",
        '''from app.official_sine_sources import verified_sine_source_id
from app.official_sine_html_csv import (
    discover_setades_csv_resources,
    is_setades_es_source,
    is_sinebahia_source,
    parse_setades_es_csv,
    parse_sinebahia_html,
)
''',
        "app/official_list_worker.py",
    )
    text = replace_exact(
        text,
        "DEFAULT_MAX_DOCUMENTS_PER_SOURCE = 2",
        "DEFAULT_MAX_DOCUMENTS_PER_SOURCE = 2\nMAX_SETADES_RESOURCES_PER_SOURCE = 12",
        "app/official_list_worker.py",
    )
    text = replace_exact(
        text,
        '''    state = str(source.get("state") or "").upper()
    if state not in UF_NAMES:
        return False
''',
        '''    state = str(source.get("state") or "").upper()
    # As duas páginas abaixo têm estrutura própria já verificada; a aceitação
    # continua limitada à URL exata e à UF correspondente.
    if is_sinebahia_source(url):
        return state == "BA"
    if is_setades_es_source(url):
        return state == "ES"
    if state not in UF_NAMES:
        return False
''',
        "app/official_list_worker.py",
    )

    documents_old = '''            documents = _source_documents(source, max_documents=max_documents_per_source)
            summary.documents_found += len(documents)
'''
    documents_new = '''            if is_sinebahia_source(source_url):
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
'''
    text = replace_exact(text, documents_old, documents_new, "app/official_list_worker.py")

    start_marker = "                fetched = fetch_job_pdf(document_url)\n"
    end_marker = "                summary.documents_processed += 1\n"
    start = text.find(start_marker)
    end = text.find(end_marker, start + len(start_marker)) if start >= 0 else -1
    if start < 0 or end < 0:
        raise RuntimeError("app/official_list_worker.py: bloco de processamento de documentos não encontrado; sem alterações.")
    new_processing = '''                source_name = (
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
'''
    text = text[:start] + new_processing + text[end:]
    text = replace_exact(
        text,
        """                        source_url,
                        fetched.final_url,
                        listing.publication_date,
""",
        """                        source_url,
                        document_final_url,
                        listing.publication_date,
""",
        "app/official_list_worker.py",
    )
    return text


def main() -> int:
    required = [
        ROOT / "app" / "official_sine_sources.py",
        ROOT / "app" / "job_page_fetcher.py",
        ROOT / "app" / "official_list_worker.py",
    ]
    if any(not path.is_file() for path in required):
        print("ERRO: execute este script na raiz do repositório Busca-vagas-robo-2.", file=sys.stderr)
        return 2

    module_path = ROOT / "app" / "official_sine_html_csv.py"
    if not module_path.is_file():
        print("ERRO: copie primeiro app/official_sine_html_csv.py do pacote.", file=sys.stderr)
        return 2

    registry_path, fetcher_path, worker_path = required
    original = {
        registry_path: registry_path.read_text(encoding="utf-8"),
        fetcher_path: fetcher_path.read_text(encoding="utf-8"),
        worker_path: worker_path.read_text(encoding="utf-8"),
    }
    if (
        "sinebahia_ba_vagas" in original[registry_path]
        and "class FetchedJobCSV" in original[fetcher_path]
        and "app.official_sine_html_csv" in original[worker_path]
    ):
        print("Integração SineBahia HTML + SETADES/ES CSV já aplicada; nenhum arquivo alterado.")
        return 0
    if any(
        marker in content
        for content, marker in (
            (original[registry_path], "sinebahia_ba_vagas"),
            (original[fetcher_path], "class FetchedJobCSV"),
            (original[worker_path], "app.official_sine_html_csv"),
        )
    ):
        print("ERRO: integração parcial detectada. Nenhum arquivo foi alterado.", file=sys.stderr)
        return 2

    try:
        updated = {
            registry_path: patch_registry(original[registry_path]),
            fetcher_path: patch_fetcher(original[fetcher_path]),
            worker_path: patch_worker(original[worker_path]),
        }
    except RuntimeError as exc:
        print(f"ERRO: {exc}", file=sys.stderr)
        return 2

    # Todas as validações terminam antes da primeira gravação.
    temporary: dict[Path, Path] = {}
    try:
        for path, content in updated.items():
            tmp = path.with_suffix(path.suffix + ".sine-tmp")
            tmp.write_text(content, encoding="utf-8", newline="\n")
            temporary[path] = tmp
        for path, tmp in temporary.items():
            os.replace(tmp, path)
    except Exception as exc:
        for tmp in temporary.values():
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
        print(f"ERRO ao gravar integração: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2

    print("Integração aplicada:")
    print("- app/official_sine_sources.py: SineBahia e SETADES/ES cadastrados por caminho exato")
    print("- app/job_page_fetcher.py: leitor CSV HTTPS com DNS, robots, redirects e limite de 2 MB")
    print("- app/official_list_worker.py: processamento HTML/CSV sem alterar candidatas ou publicação")
    print("- SETADES: até 12 recursos CSV por conjunto, sem aumentar o limite geral de PDFs")
    print("Agora execute os testes antes de qualquer workflow de coleta.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
