"""Auditoria de status em páginas públicas autorizadas, somente leitura.

Limites:
- alvos vêm exclusivamente de data/status_validation_targets.json;
- HTTPS e host exato previamente autorizado;
- somente requisições GET/HEAD ao host autorizado;
- sem cliques, preenchimento ou envio de formulários;
- sem banco, Neon, gravações, candidatos ou publicação.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from playwright.async_api import async_playwright, TimeoutError as PlaywrightTimeoutError

try:
    from .vacancy_status_rules import (
        CLOSED_PATTERNS, GENERIC_OPEN_PATTERNS, SPECIFIC_OPEN_PATTERNS,
        classify_status, find_signals,
    )
except ImportError:  # execução direta: python scripts/auditar_status_vaga.py
    from vacancy_status_rules import (
        CLOSED_PATTERNS, GENERIC_OPEN_PATTERNS, SPECIFIC_OPEN_PATTERNS,
        classify_status, find_signals,
    )

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "data" / "status_validation_targets.json"
MAX_PAGE_TEXT = 20_000
MAX_BLOCKED_REQUESTS_IN_REPORT = 50


def _allowed_https_url(url: str, allowed_hosts: set[str]) -> bool:
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        return (
            parsed.scheme.lower() == "https"
            and host in allowed_hosts
            and parsed.username is None
            and parsed.password is None
            and parsed.port in (None, 443)
        )
    except (TypeError, ValueError):
        return False


def _is_jobposting(node: object) -> bool:
    if not isinstance(node, dict):
        return False
    raw_types = node.get("@type", [])
    types = raw_types if isinstance(raw_types, list) else [raw_types]
    return any(
        isinstance(value, str)
        and value.rsplit("/", 1)[-1].rsplit("#", 1)[-1].lower() == "jobposting"
        for value in types
    )


def _jobposting_valid_through(values: list[object]) -> tuple[int, list[str]]:
    found: list[str] = []
    visited = 0
    stack: list[tuple[object, int]] = [(value, 0) for value in values]
    while stack and visited < 10_000:
        node, depth = stack.pop()
        visited += 1
        if depth > 40:
            continue
        if isinstance(node, list):
            stack.extend((item, depth + 1) for item in node[:10_000])
        elif isinstance(node, dict):
            if _is_jobposting(node):
                raw = node.get("validThrough")
                if isinstance(raw, (str, int, float)):
                    value = str(raw).strip()
                    if value and value not in found:
                        found.append(value)
            for key, value in node.items():
                if key not in {"@context", "@type"} and isinstance(value, (dict, list)):
                    stack.append((value, depth + 1))
    return visited, found


def _is_expired(value: str, now_utc: datetime) -> bool:
    local_today = datetime.now(ZoneInfo("America/Sao_Paulo")).date()
    try:
        # Datas sem horário são válidas até o fim daquele dia no horário local.
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            return date.fromisoformat(value) < local_today
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=ZoneInfo("America/Sao_Paulo"))
        return parsed.astimezone(timezone.utc) < now_utc
    except (ValueError, OverflowError):
        return False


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
    if not _allowed_https_url(target.get("url", ""), set(hosts)):
        raise ValueError("URL fora da política HTTPS/host autorizado.")
    return target


async def audit(target_id: str, target: dict) -> dict:
    allowed_hosts = set(target["allowed_hosts"])
    requested_url = target["url"]
    blocked_requests: list[dict] = []
    blocked_request_count = 0
    allowed_request_count = 0
    status_code = None
    final_url = None
    page_title = None
    page_text = ""
    ctas: list[dict] = []
    jsonld_values: list[object] = []
    read_error = None

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        context = await browser.new_context(
            locale="pt-BR", timezone_id="America/Sao_Paulo", service_workers="block"
        )

        async def network_guard(route):
            nonlocal blocked_request_count, allowed_request_count
            request = route.request
            if (
                request.method.upper() not in {"GET", "HEAD"}
                or not _allowed_https_url(request.url, allowed_hosts)
            ):
                blocked_request_count += 1
                if len(blocked_requests) < MAX_BLOCKED_REQUESTS_IN_REPORT:
                    blocked_requests.append({
                        "method": request.method,
                        "url": request.url[:500],
                        "reason": "método ou host fora da allowlist",
                    })
                await route.abort("blockedbyclient")
            else:
                allowed_request_count += 1
                await route.continue_()

        await context.route("**/*", network_guard)
        page = await context.new_page()
        try:
            response = await page.goto(requested_url, wait_until="domcontentloaded", timeout=45_000)
            if response is None:
                raise RuntimeError("A página não retornou resposta HTTP.")
            status_code = response.status
            if status_code >= 400:
                raise RuntimeError(f"HTTP {status_code}.")
            if not _allowed_https_url(page.url, allowed_hosts):
                raise RuntimeError("O redirecionamento saiu do host autorizado.")
            try:
                await page.wait_for_load_state("networkidle", timeout=7_000)
            except PlaywrightTimeoutError:
                pass

            final_url = page.url
            page_title = await page.title()
            page_text = re.sub(r"\s+", " ", await page.locator("body").inner_text(timeout=10_000))[:MAX_PAGE_TEXT]
            raw_jsonld = await page.locator('script[type="application/ld+json"]').evaluate_all(
                """els => els.slice(0, 20).map(e => (e.textContent || '').slice(0, 200000))"""
            )
            for raw in raw_jsonld:
                try:
                    jsonld_values.append(json.loads(raw))
                except (TypeError, ValueError):
                    continue
            ctas = await page.locator("button,a,[role='button']").evaluate_all(
                """els => els.slice(0, 100).map(e => {
                  const text = (e.innerText || e.getAttribute('aria-label') || '')
                    .replace(/\\s+/g, ' ').trim();
                  if (!/inscrev|candidat|apply|application/i.test(text)) return null;
                  const rect = e.getBoundingClientRect();
                  const style = getComputedStyle(e);
                  const visible = style.display !== 'none' &&
                    style.visibility !== 'hidden' && rect.width > 0 && rect.height > 0;
                  const disabled = !!e.disabled || e.getAttribute('aria-disabled') === 'true';
                  return {text: text.slice(0, 160), tag: e.tagName.toLowerCase(),
                    type: e.getAttribute('type'), visible, disabled};
                }).filter(Boolean)"""
            )
        except Exception as exc:
            read_error = f"{type(exc).__name__}: {exc}"
        finally:
            await context.close()
            await browser.close()

    now_utc = datetime.now(timezone.utc)
    closed_signals = find_signals(CLOSED_PATTERNS, page_text)
    specific_open_signals = find_signals(SPECIFIC_OPEN_PATTERNS, page_text)
    generic_open_signals = find_signals(GENERIC_OPEN_PATTERNS, page_text)
    jobposting_nodes, valid_through_values = _jobposting_valid_through(jsonld_values)
    expired_values = [value for value in valid_through_values if _is_expired(value, now_utc)]
    enabled_cta = any(item.get("visible") and not item.get("disabled") for item in ctas)
    assessment = classify_status(
        read_error=bool(read_error),
        closed_signals=closed_signals,
        expired_valid_through=bool(expired_values),
        specific_open_signals=specific_open_signals,
        generic_open_signals=generic_open_signals,
        visible_enabled_application_control=enabled_cta,
    )
    technical_check_passed = read_error is None and status_code is not None and status_code < 400

    return {
        "test": "reusable_public_vacancy_status_audit",
        "target_id": target_id,
        "reference": target.get("reference"),
        "vacancy_title": target.get("title"),
        "company": target.get("company"),
        "municipality": target.get("municipality"),
        "state": target.get("state"),
        "target_kind": target.get("target_kind", "vacancy_page"),
        "scope_note": target.get("scope_note"),
        "source_url": requested_url,
        "final_url": final_url,
        "http_status": status_code,
        "page_title": page_title,
        "checked_at_utc": now_utc.isoformat(),
        "status_assessment": assessment,
        "technical_check_passed": technical_check_passed,
        "vacancy_confirmed_open": False,
        "vacancy_confirmed_closed": False,
        "closed_text_signals": closed_signals,
        "specific_open_text_signals": specific_open_signals,
        "generic_open_text_signals": generic_open_signals,
        "visible_application_controls": ctas,
        "visible_enabled_application_control": enabled_cta,
        "jobposting_nodes_seen": jobposting_nodes,
        "jobposting_valid_through_values": valid_through_values,
        "expired_valid_through_values": expired_values,
        "page_text_excerpt": page_text[:5_000],
        "allowed_get_head_requests": allowed_request_count,
        "blocked_request_count": blocked_request_count,
        "blocked_requests_sample": blocked_requests,
        "buttons_clicked": False,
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
            "A auditoria registra sinais. HTTP 200, JSON-LD, mensagem genérica ou botão "
            "de candidatura não confirmam disponibilidade. Toda decisão permanece em revisão humana."
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", required=True, help="ID cadastrado no manifesto")
    args = parser.parse_args()
    try:
        target = load_target(args.target)
    except Exception as exc:
        print(json.dumps({
            "test": "reusable_public_vacancy_status_audit",
            "technical_check_passed": False,
            "status_assessment": "nao_verificado_configuracao_invalida",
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
