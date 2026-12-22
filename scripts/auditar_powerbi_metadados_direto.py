"""Checa diretamente a disponibilidade HTTP de uma rota pública exata.

Somente HEAD e, se HEAD não for suportado (405/501), GET em streaming sem consumir
corpo. Não segue redirecionamentos, não executa JavaScript, não lê cookies/tokens,
não consulta querydata e não acessa banco/Neon.
"""
from __future__ import annotations
import argparse
import asyncio
import json
import sys
from pathlib import Path
from urllib.parse import urlsplit
import httpx

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "data" / "powerbi_metadata_direct_targets.json"


def load_target(target_id: str) -> dict:
    data = json.loads(MANIFEST.read_text(encoding="utf-8"))
    target = data.get("targets", {}).get(target_id)
    if not isinstance(target, dict):
        raise ValueError("Alvo não autorizado no manifesto.")
    if not is_allowed_url(target.get("endpoint", ""), target):
        raise ValueError("Endpoint não corresponde ao host/caminho HTTPS exatos.")
    if target.get("max_requests") != 2:
        raise ValueError("Limite de requisições inválido.")
    return target


def is_allowed_url(url: str, target: dict) -> bool:
    try:
        p = urlsplit(url)
        return (p.scheme == "https" and p.hostname == target["allowed_host"]
                and p.path == target["allowed_path"] and p.port in (None, 443)
                and p.username is None and p.password is None and not p.query and not p.fragment)
    except (TypeError, ValueError, KeyError):
        return False


def safe_summary(url: str) -> dict:
    p = urlsplit(url)
    return {"scheme": p.scheme, "host": p.hostname or "", "path": p.path}


async def audit(target_id: str, target: dict) -> dict:
    endpoint = target["endpoint"]
    attempts = []
    error = None
    final_url = endpoint
    async with httpx.AsyncClient(timeout=15.0, follow_redirects=False,
                                 headers={"User-Agent": "SINE-MG-Public-Metadata-Availability-Audit/1.0"}) as client:
        try:
            response = await client.head(endpoint)
            attempts.append({"method": "HEAD", "status": response.status_code,
                             "content_type": response.headers.get("content-type", "")[:120],
                             "content_length": response.headers.get("content-length", "")[:40]})
            final_url = str(response.request.url)
            if response.status_code in (405, 501):
                # Streaming response: do not iterate/read the response body.
                async with client.stream("GET", endpoint) as get_response:
                    attempts.append({"method": "GET", "status": get_response.status_code,
                                     "content_type": get_response.headers.get("content-type", "")[:120],
                                     "content_length": get_response.headers.get("content-length", "")[:40]})
                    final_url = str(get_response.request.url)
            if not is_allowed_url(final_url, target):
                error = "A resposta tentou sair da URL HTTPS exata autorizada."
        except httpx.HTTPError as exc:
            error = f"{type(exc).__name__}: {exc}"
    status = attempts[-1]["status"] if attempts else None
    return {
        "test": "sine_mg_powerbi_direct_metadata_endpoint_availability",
        "target_id": target_id,
        "reference": target.get("reference"),
        "title": target.get("title"),
        "publisher": target.get("publisher"),
        "endpoint": safe_summary(endpoint),
        "final_url": safe_summary(final_url),
        "attempts": attempts,
        "request_count": len(attempts),
        "http_status": status,
        "technical_check_passed": error is None and status is not None and 200 <= status < 400,
        "redirects_followed": False,
        "response_body_read": False,
        "dataset_rows_read": False,
        "querydata_called": False,
        "post_sent": False,
        "cookies_or_tokens_read": False,
        "database_access": False,
        "neon_access": False,
        "writes_performed": False,
        "candidate_created": False,
        "publishing_enabled": False,
        "individual_vacancies_confirmed": False,
        "error": error,
        "interpretation": "Um status HTTP 2xx/3xx aqui confirma somente disponibilidade técnica da rota pública; não confirma conteúdo, vagas abertas ou inscrições disponíveis."
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", required=True)
    args = parser.parse_args()
    try:
        target = load_target(args.target)
    except Exception as exc:
        print(json.dumps({"technical_check_passed": False, "error": f"{type(exc).__name__}: {exc}",
                          "response_body_read": False, "database_access": False,
                          "writes_performed": False, "publishing_enabled": False}, ensure_ascii=False, indent=2))
        return 2
    report = asyncio.run(audit(args.target, target))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["technical_check_passed"] else 1

if __name__ == "__main__":
    sys.exit(main())
