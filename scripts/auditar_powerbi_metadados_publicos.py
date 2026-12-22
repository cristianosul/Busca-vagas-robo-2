"""Audita apenas a disponibilidade HTTP de metadados públicos do Power BI.

Política estrita:
- manifesto fixo e alvo previamente cadastrado;
- somente duas rotas HTTPS exatas: app.powerbi.com/view e a rota
  regional /public/reports/<id>/modelsAndExploration;
- somente GET/HEAD;
- limite máximo de três requisições à rota regional;
- qualquer POST, querydata, outro caminho ou host é bloqueado;
- nunca lê corpo de resposta, cookies, local/session storage ou tokens;
- não clica, não altera filtros, não preenche formulários;
- sem banco, Neon, candidatos ou publicação.

Um HTTP 200 nesta rota significa apenas que o endpoint respondeu. Não confirma
vagas, disponibilidade de inscrições nem conteúdo de linhas do relatório.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from urllib.parse import urlsplit

from playwright.async_api import async_playwright, TimeoutError as PlaywrightTimeoutError

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "data" / "powerbi_metadata_audit_targets.json"
MAX_EVENTS = 100


def load_target(target_id: str) -> dict:
    data = json.loads(MANIFEST.read_text(encoding="utf-8"))
    targets = data.get("targets")
    if not isinstance(targets, dict) or target_id not in targets:
        raise ValueError("Alvo não autorizado no manifesto.")
    target = targets[target_id]
    if not isinstance(target, dict):
        raise ValueError("Configuração do alvo inválida.")
    routes = target.get("allowed_routes")
    if not isinstance(routes, list) or len(routes) != 2:
        raise ValueError("O manifesto deve conter exatamente duas rotas autorizadas.")
    for route in routes:
        if not isinstance(route, dict):
            raise ValueError("Rota autorizada inválida.")
        host, path, methods = route.get("host"), route.get("path"), route.get("methods")
        if (
            not isinstance(host, str) or host != host.lower() or "." not in host
            or not isinstance(path, str) or not path.startswith("/")
            or methods != ["GET", "HEAD"]
        ):
            raise ValueError("A rota deve ser HTTPS, exata, e permitir somente GET/HEAD.")
    if not is_allowed_request("GET", target.get("dashboard_url", ""), target):
        raise ValueError("A URL do painel não corresponde à rota pública autorizada.")
    if not isinstance(target.get("max_metadata_requests"), int) or not 1 <= target["max_metadata_requests"] <= 3:
        raise ValueError("Limite de requisições de metadados inválido.")
    return target


def safe_url_summary(url: str) -> dict:
    """Retorna somente scheme/host/path; nunca registra query string ou fragmento."""
    try:
        parsed = urlsplit(url)
        return {
            "scheme": parsed.scheme.lower(),
            "host": (parsed.hostname or "").lower(),
            "path": (parsed.path or "/")[:240],
        }
    except (TypeError, ValueError):
        return {"scheme": "", "host": "", "path": "[url_invalida]"}


def is_allowed_request(method: str, url: str, target: dict) -> bool:
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower()
        if (
            method.upper() not in {"GET", "HEAD"}
            or parsed.scheme.lower() != "https"
            or parsed.username is not None
            or parsed.password is not None
            or parsed.port not in (None, 443)
        ):
            return False
        return any(
            host == route["host"] and parsed.path == route["path"]
            and method.upper() in route["methods"]
            for route in target["allowed_routes"]
        )
    except (TypeError, ValueError, KeyError):
        return False


def is_metadata_route(url: str, target: dict) -> bool:
    summary = safe_url_summary(url)
    return any(
        summary["host"] == route["host"]
        and summary["path"] == route["path"]
        and route["host"] != "app.powerbi.com"
        for route in target["allowed_routes"]
    )


async def audit(target_id: str, target: dict) -> dict:
    allowed_count = 0
    blocked_count = 0
    blocked_post_count = 0
    metadata_request_count = 0
    blocked_samples: list[dict] = []
    blocked_hosts: set[str] = set()
    api_responses: list[dict] = []
    document_responses: list[dict] = []
    dashboard_status = None
    final_url = None
    page_title = None
    read_error = None

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        context = await browser.new_context(
            locale="pt-BR", timezone_id="America/Sao_Paulo", service_workers="block"
        )

        async def network_guard(route):
            nonlocal allowed_count, blocked_count, blocked_post_count, metadata_request_count
            request = route.request
            method = request.method.upper()
            allowed = is_allowed_request(method, request.url, target)
            metadata = is_metadata_route(request.url, target)
            if allowed and metadata:
                if metadata_request_count >= target["max_metadata_requests"]:
                    allowed = False
                else:
                    metadata_request_count += 1
            if allowed:
                allowed_count += 1
                await route.continue_()
            else:
                blocked_count += 1
                summary = safe_url_summary(request.url)
                blocked_hosts.add(summary["host"] or "host_indefinido")
                if method == "POST":
                    blocked_post_count += 1
                if len(blocked_samples) < MAX_EVENTS:
                    blocked_samples.append({"method": method, **summary})
                await route.abort("blockedbyclient")

        await context.route("**/*", network_guard)
        page = await context.new_page()

        def record_response(response):
            nonlocal dashboard_status
            summary = safe_url_summary(response.url)
            # Somente metadados de transporte. Não chamar response.body(), text() ou json().
            headers = response.headers
            item = {
                "status": response.status,
                **summary,
                "content_type": headers.get("content-type", "")[:120],
                "content_length": headers.get("content-length", "")[:40],
            }
            if summary["host"] == "app.powerbi.com" and summary["path"] == "/view":
                if dashboard_status is None:
                    dashboard_status = response.status
                if len(document_responses) < MAX_EVENTS:
                    document_responses.append(item)
            elif is_metadata_route(response.url, target):
                if len(api_responses) < MAX_EVENTS:
                    api_responses.append(item)

        page.on("response", record_response)
        try:
            response = await page.goto(
                target["dashboard_url"], wait_until="domcontentloaded", timeout=45_000
            )
            if response is None:
                raise RuntimeError("O visualizador não retornou resposta HTTP.")
            dashboard_status = response.status
            if not is_allowed_request("GET", page.url, target):
                raise RuntimeError("A navegação final saiu da rota pública autorizada.")
            try:
                await page.wait_for_load_state("networkidle", timeout=8_000)
            except PlaywrightTimeoutError:
                pass
            await page.wait_for_timeout(2_000)
            final_url = safe_url_summary(page.url)
            page_title = (await page.title())[:240]
        except Exception as exc:
            read_error = f"{type(exc).__name__}: {exc}"
        finally:
            await context.close()
            await browser.close()

    technical_ok = read_error is None and dashboard_status is not None and 200 <= dashboard_status < 400
    successful_metadata = [r for r in api_responses if 200 <= r["status"] < 300]
    return {
        "test": "sine_mg_powerbi_public_metadata_readonly_audit",
        "target_id": target_id,
        "reference": target.get("reference"),
        "title": target.get("title"),
        "publisher": target.get("publisher"),
        "source_page": target.get("source_page"),
        "dashboard_status": dashboard_status,
        "dashboard_title": page_title,
        "final_url": final_url,
        "technical_check_passed": technical_ok,
        "scope": "somente GET/HEAD nas duas rotas HTTPS exatas declaradas no manifesto",
        "allowed_request_count": allowed_count,
        "metadata_endpoint_request_count": metadata_request_count,
        "metadata_endpoint_responses": api_responses,
        "metadata_endpoint_responded_2xx": bool(successful_metadata),
        "blocked_request_count": blocked_count,
        "blocked_post_count": blocked_post_count,
        "blocked_hosts_seen": sorted(blocked_hosts),
        "blocked_requests_sample": blocked_samples,
        "response_bodies_read": False,
        "dataset_rows_read": False,
        "individual_vacancies_confirmed": False,
        "buttons_clicked": False,
        "filters_changed": False,
        "forms_filled": False,
        "forms_submitted": False,
        "cookies_or_tokens_logged": False,
        "database_access": False,
        "neon_access": False,
        "writes_performed": False,
        "candidate_created": False,
        "publishing_enabled": False,
        "error": read_error,
        "decision_rule": (
            "Uma resposta 2xx do endpoint modelsAndExploration confirma somente que a rota de metadados respondeu. "
            "O corpo não é lido; nenhuma vaga ou disponibilidade é confirmada. POST, querydata, outros caminhos e hosts são bloqueados."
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
            "test": "sine_mg_powerbi_public_metadata_readonly_audit",
            "technical_check_passed": False,
            "error": f"{type(exc).__name__}: {exc}",
            "response_bodies_read": False,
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
