"""Acesso controlado ao datastore CKAN da SETADES e repetição DNS do SineBahia.

Este módulo é usado somente pelo workflow de verificação sem gravação.
Os CSVs são obtidos pela API oficial do CKAN no mesmo host institucional,
sem seguir redirecionamentos para domínios externos. A camada de rede reutiliza
as validações HTTPS, DNS/IP público, robots.txt e limites do leitor do projeto.
"""
from __future__ import annotations

import csv
from dataclasses import dataclass
import io
import json
import re
from time import sleep
from typing import Any, Callable
from urllib.parse import urlencode, urlsplit, urlunsplit
from uuid import UUID
from types import SimpleNamespace

import httpx

from app import job_page_fetcher as fetcher
from app.job_page_fetcher import JobPageFetchError

SETADES_HOST = "dados.es.gov.br"
SETADES_PACKAGE_ID = "c43d6653-634a-4e6e-bd66-c9ca3f6ee106"
SETADES_CSV_PATH_RE = re.compile(
    rf"^/dataset/{re.escape(SETADES_PACKAGE_ID)}/resource/"
    r"(?P<resource_id>[0-9a-fA-F-]{36})/download/"
    r"vagas_[a-z0-9_]+\.csv$",
    re.IGNORECASE,
)
SETADES_DATASTORE_PATH = "/api/3/action/datastore_search"
MAX_DATASTORE_RECORDS = 5000
MAX_DATASTORE_JSON_BYTES = 2_000_000
SINEBAHIA_DNS_ATTEMPTS = 2
SINEBAHIA_DNS_RETRY_DELAY_SECONDS = 1.0


@dataclass(frozen=True)
class SetadesDatastoreCSV:
    """Conteúdo CSV criado a partir do datastore oficial, mantendo URL de origem."""

    requested_url: str
    final_url: str
    status_code: int
    content_type: str
    content: bytes
    redirects: tuple[str, ...]
    robots_checked: bool
    access_method: str = "CKAN datastore API same-host"


def _resource_identity(resource_url: str) -> str:
    """Aceita somente o caminho CSV do conjunto oficial de vagas da SETADES."""
    if not isinstance(resource_url, str) or len(resource_url) > 2048:
        raise JobPageFetchError("URL de recurso SETADES inválida.", code="invalid_url")
    try:
        parsed = urlsplit(resource_url)
        port = parsed.port
    except (TypeError, ValueError) as exc:
        raise JobPageFetchError("URL de recurso SETADES inválida.", code="invalid_url") from exc

    match = SETADES_CSV_PATH_RE.fullmatch(parsed.path)
    if (
        parsed.scheme.lower() != "https"
        or (parsed.hostname or "").lower().rstrip(".") != SETADES_HOST
        or port not in (None, 443)
        or parsed.username is not None
        or parsed.password is not None
        or not match
    ):
        raise JobPageFetchError(
            "Recurso não corresponde a um CSV cadastrado do dataset oficial SETADES/ES.",
            code="untrusted_setades_resource",
        )

    resource_id = match.group("resource_id")
    try:
        return str(UUID(resource_id))
    except ValueError as exc:
        raise JobPageFetchError("Identificador de recurso SETADES inválido.", code="invalid_resource_id") from exc


def _datastore_api_url(resource_id: str) -> str:
    query = urlencode({"resource_id": resource_id, "limit": MAX_DATASTORE_RECORDS})
    return urlunsplit(("https", SETADES_HOST, SETADES_DATASTORE_PATH, query, ""))


def _records_to_csv(records: list[dict[str, Any]]) -> bytes:
    if not records:
        return b""
    if any(not isinstance(record, dict) for record in records):
        raise JobPageFetchError("O datastore SETADES retornou registros em formato inesperado.", code="invalid_datastore_records")

    # A API CKAN retorna as mesmas colunas do recurso, podendo acrescentar
    # metadados como _id. Campos extras são preservados e ignorados pelo parser.
    fieldnames: list[str] = []
    for record in records:
        for key in record:
            if isinstance(key, str) and key not in fieldnames:
                fieldnames.append(key)
    if not fieldnames:
        raise JobPageFetchError("O datastore SETADES não informou colunas.", code="invalid_datastore_records")

    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=fieldnames, extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    writer.writerows(records)
    content = output.getvalue().encode("utf-8-sig")
    if len(content) > MAX_DATASTORE_JSON_BYTES:
        raise JobPageFetchError("CSV convertido excede o limite permitido.", code="response_too_large")
    return content


def fetch_setades_resource_via_datastore(resource_url: str) -> SetadesDatastoreCSV:
    """Obtém um recurso SETADES pelo endpoint CKAN no mesmo host, sem redirects.

    A URL recebida continua sendo a URL documental do CSV; o conteúdo vem do
    datastore CKAN do próprio portal, cuja ficha informa que contém todos os
    registros do arquivo original. Nenhum domínio externo é liberado.
    """
    resource_id = _resource_identity(resource_url)
    api_url = _datastore_api_url(resource_id)
    fetcher._check_url(api_url)
    deadline = fetcher.monotonic() + fetcher.MAX_TOTAL_SECONDS
    headers = {
        "User-Agent": fetcher.USER_AGENT,
        "Accept": "application/json",
        "Accept-Encoding": "gzip, deflate",
        "Connection": "close",
    }

    try:
        with httpx.Client(
            timeout=fetcher.REQUEST_TIMEOUT_SECONDS,
            follow_redirects=False,
            headers=headers,
            trust_env=False,
            verify=True,
        ) as client:
            allowed, crawl_interval = fetcher._robots_allows(client, api_url, deadline)
            if not allowed:
                raise JobPageFetchError(
                    "O robots.txt não permite consultar o datastore SETADES.",
                    code="robots_disallowed",
                )

            status, response_headers, body, _pinned_response_url = fetcher._request_once(
                client,
                api_url,
                deadline,
                max_bytes=MAX_DATASTORE_JSON_BYTES,
                minimum_interval=crawl_interval,
            )

            # API deve responder no endereço consultado. Não seguimos nem
            # aceitamos redirecionamentos, inclusive para outros hosts.
            if status in fetcher.REDIRECT_STATUSES:
                raise JobPageFetchError(
                    "Redirecionamento da API CKAN foi bloqueado; nenhum host externo foi autorizado.",
                    code="redirect_blocked",
                )
            if status < 200 or status >= 300:
                raise JobPageFetchError(
                    f"A API CKAN SETADES retornou HTTP {status}.",
                    code=f"http_{status}" if status in (403, 429) else "http_status",
                )
            # _request_once conecta a um IP público fixado e mantém Host/SNI;
            # portanto response.url pode mostrar o IP fixado. A segurança do
            # host é garantida pela URL original validada e pelo redirect=False.

            content_type = response_headers.get("content-type", "").lower()
            if "application/json" not in content_type and "+json" not in content_type:
                raise JobPageFetchError(
                    "A API CKAN SETADES não retornou JSON.",
                    code="invalid_content_type",
                )
    except JobPageFetchError:
        raise
    except (httpx.HTTPError, TimeoutError) as exc:
        raise JobPageFetchError(
            "A consulta ao datastore CKAN SETADES falhou ou excedeu o prazo.",
            code="network_or_timeout",
        ) from exc

    try:
        payload = json.loads(body.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise JobPageFetchError("A API CKAN SETADES retornou JSON inválido.", code="invalid_json") from exc

    if not isinstance(payload, dict) or payload.get("success") is not True:
        raise JobPageFetchError("A API CKAN não confirmou a consulta ao datastore.", code="datastore_query_failed")
    result = payload.get("result")
    if not isinstance(result, dict) or not isinstance(result.get("records"), list):
        raise JobPageFetchError("A resposta CKAN não contém a lista de registros esperada.", code="invalid_datastore_records")

    records = result["records"]
    total = result.get("total")
    if isinstance(total, bool) or (total is not None and not isinstance(total, int)):
        raise JobPageFetchError("A API CKAN retornou total de registros inválido.", code="invalid_datastore_total")
    if total is not None and total > len(records):
        raise JobPageFetchError(
            f"Datastore incompleto nesta consulta: {len(records)} de {total} registros; leitura parcial recusada.",
            code="incomplete_datastore_result",
        )
    if len(records) > MAX_DATASTORE_RECORDS:
        raise JobPageFetchError("Datastore excedeu o limite de registros desta verificação.", code="too_many_records")

    return SetadesDatastoreCSV(
        requested_url=resource_url,
        # Preserve a URL exata do recurso oficial para proveniência e validação
        # do parser. O conteúdo, porém, foi lido pelo endpoint CKAN same-host.
        final_url=resource_url,
        status_code=status,
        content_type="text/csv; charset=utf-8",
        content=_records_to_csv(records),
        redirects=(),
        robots_checked=True,
    )


def _is_transient_dns_timeout(error: JobPageFetchError) -> bool:
    """Reconhece o timeout DNS real emitido pelo leitor atual do projeto.

    Hoje, _request_once transforma o Timeout do resolver em ValueError e o
    classifica como dns_validation_failed. Por isso identificamos a mensagem
    específica de timeout, sem repetir erros de DNS definitivamente inválido.
    """
    message = str(error).casefold()
    return error.code == "dns_timeout" or (
        error.code == "dns_validation_failed"
        and "consulta dns excedeu o tempo limite" in message
    )


def install_overrides(base_module: Any, *, sleep_fn: Callable[[float], None] = sleep) -> None:
    """Instala os dois ajustes na rotina de verificação existente, sem duplicá-la."""
    original_sinebahia = base_module._fetch_sinebahia
    original_setades = base_module._fetch_setades
    original_render_markdown = getattr(base_module, "render_markdown", lambda _report: "")

    base_module.fetch_job_csv = fetch_setades_resource_via_datastore

    def fetch_sinebahia_with_dns_retry(today, stale_after_days):
        last_error: JobPageFetchError | None = None
        for attempt in range(1, SINEBAHIA_DNS_ATTEMPTS + 1):
            try:
                metadata, records = original_sinebahia(today, stale_after_days)
                metadata["fetch_attempts"] = attempt
                return metadata, records
            except JobPageFetchError as exc:
                if not _is_transient_dns_timeout(exc):
                    raise
                last_error = exc
                if attempt < SINEBAHIA_DNS_ATTEMPTS:
                    sleep_fn(SINEBAHIA_DNS_RETRY_DELAY_SECONDS)
        assert last_error is not None
        raise JobPageFetchError(
            f"A validação DNS do SineBahia excedeu o tempo limite em {SINEBAHIA_DNS_ATTEMPTS} tentativas.",
            code="dns_timeout",
        ) from last_error

    def fetch_setades_with_method_metadata(today, stale_after_days, max_resources):
        metadata, records = original_setades(today, stale_after_days, max_resources)
        metadata["resource_access_method"] = "CKAN datastore API no host oficial dados.es.gov.br; sem redirecionamento externo"
        return metadata, records

    def render_with_diagnostics(report):
        markdown = original_render_markdown(report)
        sine = report.get("sources", {}).get("SineBahia", {})
        sine_metadata = sine.get("metadata", {}) if isinstance(sine, dict) else {}
        if sine_metadata.get("fetch_attempts"):
            markdown = markdown.replace(
                "## SineBahia\n\n",
                "## SineBahia\n\n"
                f"- Tentativas de acesso: `{sine_metadata['fetch_attempts']}`\n",
                1,
            )
        setades = report.get("sources", {}).get("SETADES/ES", {})
        setades_metadata = setades.get("metadata", {}) if isinstance(setades, dict) else {}
        if setades_metadata.get("resource_access_method"):
            markdown = markdown.replace(
                "## SETADES/ES\n\n",
                "## SETADES/ES\n\n"
                f"- Método de acesso: `{setades_metadata['resource_access_method']}`\n",
                1,
            )
        return markdown

    base_module._fetch_sinebahia = fetch_sinebahia_with_dns_retry
    base_module._fetch_setades = fetch_setades_with_method_metadata
    base_module.render_markdown = render_with_diagnostics
