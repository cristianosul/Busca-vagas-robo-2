"""Teste público e somente de leitura da vaga Grupo Iquine (descoberta 2214).

Não importa módulos de banco, não lê secrets e não grava resultados.
"""
from __future__ import annotations

import json
import sys
from urllib.parse import urlparse

import httpx

from app.job_extraction import extract_jobs_from_html

PAGES = [
    {
        "label": "Página da descoberta (Agência Sertão)",
        "url": "https://agenciasertao.com/empregos/vaga/estagiario-a-de-producao-acarape-ce-uxjpwkgl2yle3mhiyxuq/",
        "allowed_hosts": {"agenciasertao.com", "www.agenciasertao.com"},
        "company_hint": "Grupo Iquine",
    },
    {
        "label": "Página oficial de candidatura (Grupo Iquine)",
        "url": "https://grupoiquine.jobs.recrut.ai/job/JETNPT",
        "allowed_hosts": {"grupoiquine.jobs.recrut.ai"},
        "company_hint": "Grupo Iquine",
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
        "application_urls": list(job.application_urls),
        "extraction_method": job.extraction_method,
        "structured_data_found": job.structured_data_found,
        "missing_fields": list(job.missing_fields),
        "warnings": list(job.warnings),
        "page_url": job.page_url,
        "canonical_url": job.canonical_url,
        "job_url": job.job_url,
    }


def main() -> int:
    results = []
    failures = 0
    headers = {
        "User-Agent": "BuscaVagasReadOnlyAudit/1.0 (+public job page validation)",
        "Accept": "text/html,application/xhtml+xml",
    }
    timeout = httpx.Timeout(25.0, connect=10.0)
    limits = httpx.Limits(max_connections=2, max_keepalive_connections=1)
    with httpx.Client(headers=headers, timeout=timeout, limits=limits, follow_redirects=True) as client:
        for page in PAGES:
            item = {"page": page["label"], "requested_url": page["url"]}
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
                })
                if not jobs:
                    failures += 1
            except Exception as exc:  # report one page failure without hiding the other
                failures += 1
                item.update({"result": "error", "error": f"{type(exc).__name__}: {exc}"})
            results.append(item)

    report = {
        "test": "public_read_only_extraction_2214",
        "database_access": False,
        "database_url_configured": False,
        "publishing_enabled": False,
        "candidate_creation": False,
        "writes_performed": False,
        "pages_checked": len(PAGES),
        "failures": failures,
        "results": results,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
