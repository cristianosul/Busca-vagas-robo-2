"""Verifica por GET a rota pública de metadados do relatório SINE-MG.

A consulta é somente de disponibilidade: uma única requisição HTTPS GET em streaming,
sem consumir o corpo, sem seguir redirecionamentos, sem consultar querydata e sem banco.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "data" / "powerbi_metadata_direct_targets.json"


def load_target(target_id: str) -> dict:
    data = json.loads(MANIFEST.read_text(encoding="utf-8"))
    target = data.get("targets", {}).get(target_id)
    if not isinstance(target, dict):
        raise ValueError("Alvo não autorizado no manifesto.")
    if not is_allowed_url(target.get("endpoint", ""), target, include_query=False):
        raise ValueError("Endpoint base não corresponde ao host/caminho HTTPS exatos.")
    if target.get("max_requests") != 1:
        raise ValueError("O limite deve ser exatamente uma requisição.")
    if not isinstance(target.get("query"), dict) or target["query"] != {"preferReadOnlySession": "true"}:
        raise ValueError("Parâmetros públicos de leitura não correspondem à allowlist.")
    if not isinstance(target.get("resource_key"), str) or not target["resource_key"]:
        raise ValueError("Resource key ausente no manifesto.")
    return target


def is_allowed_url(url: str, target: dict, *, include_query: bool = True) -> bool:
    try:
        p = urlsplit(url)
        if not (
            p.scheme == "https"
            and p.hostname == target["allowed_host"]
            and p.path == target["allowed_path"]
            and p.port in (None, 443)
            and p.username is None
            and p.password is None
            and not p.fragment
        ):
            return False
        expected = target.get("query", {}) if include_query else {}
        actual = parse_qs(p.query, keep_blank_values=True)
        expected_normalized = {key: [str(value)] for key, value in expected.items()}
        return actual == expected_normalized
    except (TypeError, ValueError, KeyError):
        return False


def safe_summary(url: str) -> dict:
    p = urlsplit(url)
    return {
        "scheme": p.scheme,
        "host": p.hostname or "",
        "path": p.path,
        "query_keys": sorted(parse_qs(p.query).keys()),
    }


async def audit(target_id: str, target: dict) -> dict:
    endpoint = target["endpoint"]
    params = target["query"]
    attempts = []
    error = None
    final_url = endpoint

    headers = {
        "User-Agent": "SINE-MG-Public-Report-ReadOnly-Audit/1.1",
        "Accept": "application/json",
        "X-PowerBI-ResourceKey": target["resource_key"],
        "Referer": "https://app.powerbi.com/",
    }

    async with httpx.AsyncClient(
        timeout=20.0,
        follow_redirects=False,
        headers=headers,
    ) as client:
        try:
            # GET em streaming: registra apenas status e cabeçalhos limitados.
            # Nenhum byte do corpo é iterado/lido.
            async with client.stream("GET", endpoint, params=params) as response:
                final_url = str(response.request.url)
                attempts.append({
                    "method": "GET",
                    "status": response.status_code,
                    "content_type": response.headers.get("content-type", "")[:120],
                    "content_length": response.headers.get("content-length", "")[:40],
                })
                if not is_allowed_url(final_url, target):
                    error = "A URL efetiva não corresponde exatamente à allowlist."

        except httpx.HTTPError as exc:
            error = f"{type(exc).__name__}: {exc}"

    status = attempts[-1]["status"] if attempts else None
    return {
        "test": "sine_mg_powerbi_public_metadata_get_availability",
        "target_id": target_id,
        "reference": target.get("reference"),
        "title": target.get("title"),
        "publisher": target.get("publisher"),
        "endpoint": safe_summary(endpoint),
        "final_url": safe_summary(final_url),
        "attempts": attempts,
        "request_count": len(attempts),
        "http_status": status,
        "technical_check_passed": (
            error is None and status is not None and 200 <= status < 300
        ),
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
        "interpretation": (
            "Um HTTP 2xx confirma somente que a rota pública de metadados respondeu. "
            "Este teste não lê dados do painel nem confirma vagas individuais."
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", required=True)
    args = parser.parse_args()

    try:
        target = load_target(args.target)
    except Exception as exc:
        print(json.dumps({
            "technical_check_passed": False,
            "error": f"{type(exc).__name__}: {exc}",
            "response_body_read": False,
            "database_access": False,
            "writes_performed": False,
            "publishing_enabled": False,
        }, ensure_ascii=False, indent=2))
        return 2

    report = asyncio.run(audit(args.target, target))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["technical_check_passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
