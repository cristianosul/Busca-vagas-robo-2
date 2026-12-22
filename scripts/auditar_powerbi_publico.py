"""Auditoria técnica e conservadora do visualizador público Power BI do SINE/MG.

Primeira etapa intencionalmente limitada:
- alvo fixo em manifesto versionado;
- HTTPS e hostname exato previamente autorizado;
- somente GET/HEAD no host app.powerbi.com;
- bloqueia POST/PUT/PATCH/DELETE e qualquer outro host;
- registra somente método, host e caminho (nunca query string, corpo ou cookies);
- não clica, não preenche formulários, não altera filtros;
- não acessa banco/Neon nem cria candidatos ou publica vagas.

O objetivo é descobrir dependências públicas de carregamento sem enviar consultas de
conjunto de dados. Se o Power BI depender de POST para buscar os dados, isso será
registrado como bloqueado, não executado.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

from playwright.async_api import async_playwright, TimeoutError as PlaywrightTimeoutError

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "data" / "powerbi_audit_targets.json"
MAX_EVENTS = 100
MAX_TEXT = 5_000


def load_target(target_id: str) -> dict:
    data = json.loads(MANIFEST.read_text(encoding="utf-8"))
    targets = data.get("targets")
    if not isinstance(targets, dict) or target_id not in targets:
        raise ValueError("Alvo não autorizado no manifesto.")
    target = targets[target_id]
    if not isinstance(target, dict):
        raise ValueError("Configuração do alvo inválida.")
    hosts = target.get("allowed_hosts")
    if not isinstance(hosts, list) or not hosts or not all(
        isinstance(host, str) and host == host.lower() and "." in host
        for host in hosts
    ):
        raise ValueError("Lista de hosts autorizados inválida.")
    if not is_allowed_request("GET", target.get("dashboard_url", ""), set(hosts)):
        raise ValueError("URL do painel fora da política HTTPS/host autorizado.")
    return target


def is_allowed_request(method: str, url: str, allowed_hosts: set[str]) -> bool:
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower()
        return (
            method.upper() in {"GET", "HEAD"}
            and parsed.scheme.lower() == "https"
            and host in allowed_hosts
            and parsed.username is None
            and parsed.password is None
            and parsed.port in (None, 443)
        )
    except (TypeError, ValueError):
        return False


def safe_url_summary(url: str) -> dict:
    """Remove query/fragment para não expor tokens ou parâmetros de embed nos logs."""
    try:
        parsed = urlsplit(url)
        return {
            "scheme": parsed.scheme.lower(),
            "host": (parsed.hostname or "").lower(),
            "path": (parsed.path or "/")[:240],
        }
    except (TypeError, ValueError):
        return {"scheme": "", "host": "", "path": "[url_inválida]"}


def is_powerbi_data_query(method: str, url: str) -> bool:
    if method.upper() != "POST":
        return False
    path = safe_url_summary(url)["path"].lower()
    return "querydata" in path or bool(re.search(r"/public/reports/query(?:/|$)", path))


async def audit(target_id: str, target: dict) -> dict:
    allowed_hosts = set(target["allowed_hosts"])
    allowed_count = 0
    blocked_count = 0
    blocked_post_count = 0
    blocked_data_query_count = 0
    blocked_samples: list[dict] = []
    allowed_hosts_seen: set[str] = set()
    blocked_hosts_seen: set[str] = set()
    response_samples: list[dict] = []
    status_code = None
    final_url = None
    page_title = None
    body_text = ""
    iframe_urls: list[str] = []
    script_hosts: list[str] = []
    frame_urls: list[str] = []
    read_error = None

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        context = await browser.new_context(
            locale="pt-BR", timezone_id="America/Sao_Paulo", service_workers="block"
        )

        async def network_guard(route):
            nonlocal allowed_count, blocked_count, blocked_post_count, blocked_data_query_count
            request = route.request
            method = request.method.upper()
            summary = safe_url_summary(request.url)
            if is_allowed_request(method, request.url, allowed_hosts):
                allowed_count += 1
                allowed_hosts_seen.add(summary["host"])
                await route.continue_()
            else:
                blocked_count += 1
                blocked_hosts_seen.add(summary["host"] or "host_indefinido")
                if method == "POST":
                    blocked_post_count += 1
                    if is_powerbi_data_query(method, request.url):
                        blocked_data_query_count += 1
                if len(blocked_samples) < MAX_EVENTS:
                    blocked_samples.append({"method": method, **summary})
                await route.abort("blockedbyclient")

        await context.route("**/*", network_guard)
        page = await context.new_page()
        page.on("response", lambda response: response_samples.append({
            "status": response.status,
            **safe_url_summary(response.url),
        }) if len(response_samples) < MAX_EVENTS and response.request.resource_type == "document" else None)

        try:
            response = await page.goto(
                target["dashboard_url"], wait_until="domcontentloaded", timeout=45_000
            )
            if response is None:
                raise RuntimeError("O visualizador não retornou resposta HTTP.")
            status_code = response.status
            if not is_allowed_request("GET", page.url, allowed_hosts):
                raise RuntimeError("A navegação final saiu do host autorizado ou não é HTTPS.")

            try:
                await page.wait_for_load_state("networkidle", timeout=8_000)
            except PlaywrightTimeoutError:
                pass
            await page.wait_for_timeout(2_000)

            final_url = safe_url_summary(page.url)
            page_title = (await page.title())[:240]
            try:
                body_text = re.sub(r"\s+", " ", await page.locator("body").inner_text(timeout=8_000))[:MAX_TEXT]
            except Exception:
                body_text = ""
            try:
                iframe_urls = await page.locator("iframe").evaluate_all(
                    "els => els.slice(0, 30).map(e => e.src).filter(Boolean)"
                )
            except Exception:
                iframe_urls = []
            try:
                script_hosts = await page.locator("script[src]").evaluate_all(
                    """els => [...new Set(els.map(e => { try { return new URL(e.src).hostname; } catch (_) { return ''; } }).filter(Boolean))].slice(0, 50)"""
                )
            except Exception:
                script_hosts = []
            frame_urls = [safe_url_summary(frame.url) for frame in page.frames[:30] if frame.url]
        except Exception as exc:
            read_error = f"{type(exc).__name__}: {exc}"
        finally:
            await context.close()
            await browser.close()

    status_ok = read_error is None and status_code is not None and 200 <= status_code < 400
    return {
        "test": "sine_mg_powerbi_public_viewer_network_audit",
        "target_id": target_id,
        "reference": target.get("reference"),
        "title": target.get("title"),
        "publisher": target.get("publisher"),
        "source_page": target.get("source_page"),
        "dashboard_url": safe_url_summary(target["dashboard_url"]),
        "final_url": final_url,
        "http_status": status_code,
        "page_title": page_title,
        "technical_check_passed": status_ok,
        "checked_scope": "somente GET/HEAD no host exato app.powerbi.com",
        "allowed_get_head_requests": allowed_count,
        "allowed_hosts_seen": sorted(allowed_hosts_seen),
        "blocked_request_count": blocked_count,
        "blocked_hosts_seen": sorted(blocked_hosts_seen),
        "blocked_post_count": blocked_post_count,
        "blocked_powerbi_data_query_count": blocked_data_query_count,
        "blocked_requests_sample": blocked_samples,
        "document_responses": response_samples,
        "iframe_urls": [safe_url_summary(url) for url in iframe_urls[:30]],
        "script_hosts": script_hosts,
        "frame_urls": frame_urls,
        "page_text_excerpt": body_text,
        "dataset_extracted": False,
        "individual_vacancies_confirmed": False,
        "buttons_clicked": False,
        "filters_changed": False,
        "forms_filled": False,
        "forms_submitted": False,
        "database_access": False,
        "database_url_configured": False,
        "neon_access": False,
        "writes_performed": False,
        "candidate_created": False,
        "publishing_enabled": False,
        "error": read_error,
        "decision_rule": (
            "Esta etapa identifica a infraestrutura de carregamento. Requisições POST e hosts externos "
            "não autorizados são bloqueados; nenhum conjunto de dados é consultado ou extraído. "
            "HTTP 200 do visualizador não confirma vagas individuais."
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", required=True, help="ID fixo cadastrado no manifesto")
    args = parser.parse_args()
    try:
        target = load_target(args.target)
    except Exception as exc:
        print(json.dumps({
            "test": "sine_mg_powerbi_public_viewer_network_audit",
            "technical_check_passed": False,
            "error": f"{type(exc).__name__}: {exc}",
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
