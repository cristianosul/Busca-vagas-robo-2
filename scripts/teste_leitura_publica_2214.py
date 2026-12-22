"""Teste público e somente de leitura da vaga Grupo Iquine (descoberta 2214).

Não importa módulos de banco, não lê secrets e não grava resultados.
A página da agência é complementar: indisponibilidade/HTTP 429 nela gera aviso,
mas não invalida uma leitura bem-sucedida da página oficial do empregador.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from urllib.parse import urlparse

# Ao executar scripts/arquivo.py, o Python coloca scripts/ no sys.path.
# Incluímos explicitamente a raiz do repositório para localizar o pacote app/.
REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import httpx

from app.job_extraction import extract_jobs_from_html

PAGES = [
    {
        "label": "Página da descoberta (Agência Sertão)",
        "url": "https://agenciasertao.com/empregos/vaga/estagiario-a-de-producao-acarape-ce-uxjpwkgl2yle3mhiyxuq/",
        "allowed_hosts": {"agenciasertao.com", "www.agenciasertao.com"},
        "company_hint": "Grupo Iquine",
        "required_for_success": False,
    },
    {
        "label": "Página oficial de candidatura (Grupo Iquine)",
        "url": "https://grupoiquine.jobs.recrut.ai/job/JETNPT",
        "allowed_hosts": {"grupoiquine.jobs.recrut.ai"},
        "company_hint": "Grupo Iquine",
        "required_for_success": True,
    },
]
MAX_BYTES = 2 * 1024 * 1024


def fetch_page(client: httpx.Client, page: dict) -> tuple[str, str, int]:
    response = client.get(page["url"])
    response.raise_for_status()
    final_url = str(response.url)
    host = (urlparse(final_url).hostname or "").lower()
    if host not in page["allowed_hosts"]:
        raise RuntimeError(f"redirecionamento para host não autorizado: {host or 'ausente'}")
    content = response.content
    if len(content) > MAX_BYTES:
        raise RuntimeError(f"página excedeu o limite de {MAX_BYTES} bytes")
    encoding = response.encoding or "utf-8"
    return content.decode(encoding, errors="replace"), final_url, response.status_code


def summarize(job) -> dict:
    application_urls = list(job.application_urls)
    return {
        "title": job.title,
        "company": job.company,
        "company_hint": job.company_hint,
        "location": job.location,
        "mode": job.mode,
        "employment_type": job.employment_type,
        "date_posted": job.date_posted,
        "valid_through": job.valid_through,
        "requirements": job.requirements,
        "application_urls": application_urls,
        "application_link_status": "extracted" if application_urls else "not_extracted_from_page",
        "extraction_method": job.extraction_method,
        "structured_data_found": job.structured_data_found,
        "missing_fields": list(job.missing_fields),
        "warnings": list(job.warnings),
        "page_url": job.page_url,
        "canonical_url": job.canonical_url,
        "job_url": job.job_url,
    }


def _record_page_error(item: dict, page: dict, exc: Exception) -> bool:
    """Record an error; return True only when it invalidates the test."""
    is_required = bool(page.get("required_for_success"))
    status_code = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
    if status_code == 429:
        item.update({
            "result": "rate_limited",
            "http_status": 429,
            "error": "HTTP 429 Too Many Requests",
            "validation_critical": is_required,
        })
    else:
        item.update({
            "result": "error" if is_required else "unavailable_warning",
            "http_status": status_code,
            "error": f"{type(exc).__name__}: {exc}",
            "validation_critical": is_required,
        })
    return is_required


def main() -> int:
    results = []
    failures = 0
    warnings = 0
    official_jobs_found = 0
    headers = {
        "User-Agent": "BuscaVagasReadOnlyAudit/1.1 (+public job page validation)",
        "Accept": "text/html,application/xhtml+xml",
    }
    timeout = httpx.Timeout(25.0, connect=10.0)
    limits = httpx.Limits(max_connections=2, max_keepalive_connections=1)

    with httpx.Client(headers=headers, timeout=timeout, limits=limits, follow_redirects=True) as client:
        for page in PAGES:
            item = {
                "page": page["label"],
                "requested_url": page["url"],
                "required_for_success": page["required_for_success"],
            }
            try:
                html, final_url, status = fetch_page(client, page)
                jobs = extract_jobs_from_html(html, final_url, page["company_hint"])
                item.update({
                    "http_status": status,
                    "final_url": final_url,
                    "html_bytes": len(html.encode("utf-8", errors="replace")),
                    "jobs_found": len(jobs),
                    "jobs": [summarize(job) for job in jobs],
                    "result": "ok" if jobs else "no_jobposting_detected",
                    "validation_critical": page["required_for_success"],
                })
                if page["required_for_success"]:
                    official_jobs_found += len(jobs)
                    if not jobs:
                        failures += 1
                elif not jobs:
                    warnings += 1
                    item["warning"] = "A página complementar não apresentou vaga estruturada."
            except Exception as exc:
                invalidates_test = _record_page_error(item, page, exc)
                if invalidates_test:
                    failures += 1
                else:
                    warnings += 1
                    item["warning"] = "Falha em página complementar; não invalida a leitura oficial."
            results.append(item)

    validation_passed = failures == 0 and official_jobs_found > 0
    report = {
        "test": "public_read_only_extraction_2214",
        "validation_passed": validation_passed,
        "validation_rule": "A página oficial do empregador precisa retornar ao menos uma vaga estruturada; falhas em páginas complementares são avisos.",
        "database_access": False,
        "database_url_configured": False,
        "publishing_enabled": False,
        "candidate_creation": False,
        "writes_performed": False,
        "pages_checked": len(PAGES),
        "official_jobs_found": official_jobs_found,
        "failures": failures,
        "warnings": warnings,
        "results": results,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if validation_passed else 1


if __name__ == "__main__":
    sys.exit(main())
