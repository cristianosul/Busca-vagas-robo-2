"""Inspeção somente de leitura do fluxo público de candidatura da vaga 2214.

O script abre a página oficial do Grupo Iquine, inspeciona CTAs e formulários,
e pode clicar somente em botão explicitamente não-submissor para revelar a
interface. Não preenche campos, não envia formulários e bloqueia toda
requisição HTTP que não seja GET/HEAD ou que saia do domínio *.recrut.ai.
Não importa módulos do aplicativo nem acessa banco de dados.
"""
from __future__ import annotations

import asyncio
import json
import re
import sys
from urllib.parse import urlparse

from playwright.async_api import async_playwright, TimeoutError as PlaywrightTimeoutError

TARGET_URL = "https://grupoiquine.jobs.recrut.ai/coresdofuturo/job/JETNPT"
TARGET_HOST = "grupoiquine.jobs.recrut.ai"
MAX_CAPTURED_ELEMENTS = 40
CTA_PATTERN = re.compile(
    r"candidat|candidatura|inscrev|aplicar|\bapply\b|application|candidate",
    re.IGNORECASE,
)


def allowed_url(url: str) -> bool:
    """Only HTTPS destinations inside recrut.ai are allowed."""
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        return (
            parsed.scheme.lower() == "https"
            and (host == "recrut.ai" or host.endswith(".recrut.ai"))
            and not parsed.username
            and not parsed.password
        )
    except (TypeError, ValueError):
        return False


INSPECT_DOM_JS = r"""() => {
  const visible = (el) => {
    const style = window.getComputedStyle(el);
    const rect = el.getBoundingClientRect();
    return style.display !== 'none' && style.visibility !== 'hidden' &&
      Number(style.opacity || 1) !== 0 && rect.width > 0 && rect.height > 0;
  };
  const clean = (value, max = 240) => String(value || '').replace(/\s+/g, ' ').trim().slice(0, max);
  const isCta = (text) => /candidat|candidatura|inscrev|aplicar|\bapply\b|application|candidate/i.test(text);

  const links = [...document.querySelectorAll('a')].filter(visible).map((el) => {
    const text = clean(el.innerText || el.getAttribute('aria-label') || el.getAttribute('title'));
    return { text, href: el.href || null, target: el.target || null, is_application_cta: isCta(text) };
  }).filter((item) => item.is_application_cta).slice(0, 20);

  const buttons = [...document.querySelectorAll('button, [role="button"]')].filter(visible).map((el) => {
    const text = clean(el.innerText || el.getAttribute('aria-label') || el.getAttribute('title'));
    return {
      tag: el.tagName.toLowerCase(), text,
      type: el.getAttribute('type') || (el.tagName.toLowerCase() === 'button' ? 'implicit-submit' : null),
      disabled: Boolean(el.disabled || el.getAttribute('aria-disabled') === 'true'),
      inside_form: Boolean(el.closest('form')),
      is_application_cta: isCta(text),
      href: el.href || el.getAttribute('data-href') || null
    };
  }).filter((item) => item.is_application_cta).slice(0, 20);

  const forms = [...document.querySelectorAll('form')].filter(visible).slice(0, 20).map((form) => {
    const fields = [...form.querySelectorAll('input, textarea, select')].filter(visible).slice(0, 30).map((field) => {
      const labels = field.labels ? [...field.labels].map((label) => clean(label.innerText)).filter(Boolean) : [];
      return {
        tag: field.tagName.toLowerCase(),
        type: field.getAttribute('type') || (field.tagName.toLowerCase() === 'input' ? 'text' : null),
        name: field.getAttribute('name') || null,
        label: labels.join(' / ') || field.getAttribute('aria-label') || null,
        placeholder: field.getAttribute('placeholder') || null,
        required: Boolean(field.required || field.getAttribute('aria-required') === 'true'),
        disabled: Boolean(field.disabled)
      };
    });
    const formText = clean(form.innerText, 500);
    const action = form.getAttribute('action') || '';
    let actionUrl = null;
    try { actionUrl = action ? new URL(action, location.href).href : location.href; } catch (_) {}
    return {
      method: (form.getAttribute('method') || 'get').toLowerCase(),
      action_url: actionUrl,
      visible_fields: fields,
      field_count: fields.length,
      application_related: isCta(formText) || fields.some((f) => /curr[ií]culo|resume|nome|name|email|telefone|phone/i.test([f.name, f.label, f.placeholder].join(' ')))
    };
  });

  return {
    title: clean(document.title),
    url: location.href,
    application_links: links,
    application_buttons: buttons,
    visible_forms: forms,
    visible_form_count: forms.length
  };
}"""


async def main() -> int:
    blocked_requests: list[dict[str, str]] = []
    allowed_request_count = 0
    form_submit_events = 0
    navigation_error: str | None = None
    before: dict = {}
    after: dict = {}
    click_attempt: dict = {"performed": False, "reason": "Nenhum botão não-submissor identificado."}

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        context = await browser.new_context(
            locale="pt-BR",
            timezone_id="America/Sao_Paulo",
            ignore_https_errors=False,
        )

        async def guard_request(route) -> None:
            nonlocal allowed_request_count
            request = route.request
            method = request.method.upper()
            if method not in {"GET", "HEAD"}:
                if len(blocked_requests) < MAX_CAPTURED_ELEMENTS:
                    blocked_requests.append({"method": method, "url": request.url, "reason": "método diferente de GET/HEAD"})
                await route.abort("blockedbyclient")
                return
            if not allowed_url(request.url):
                if len(blocked_requests) < MAX_CAPTURED_ELEMENTS:
                    blocked_requests.append({"method": method, "url": request.url, "reason": "domínio fora de *.recrut.ai"})
                await route.abort("blockedbyclient")
                return
            allowed_request_count += 1
            await route.continue_()

        await context.route("**/*", guard_request)
        page = await context.new_page()

        # Intercepta o submit no início do documento: mesmo um clique acidental
        # não pode enviar um formulário HTML tradicional.
        await page.add_init_script("""
          (() => {
            window.__readOnlyFormSubmitCount = 0;
            document.addEventListener('submit', (event) => {
              window.__readOnlyFormSubmitCount += 1;
              event.preventDefault();
              event.stopImmediatePropagation();
            }, true);
          })();
        """)

        try:
            response = await page.goto(TARGET_URL, wait_until="domcontentloaded", timeout=45000)
            if response is None:
                raise RuntimeError("A navegação não retornou resposta HTTP.")
            if response.status >= 400:
                raise RuntimeError(f"Página oficial respondeu HTTP {response.status}.")
            if not allowed_url(page.url):
                raise RuntimeError("A página final saiu do domínio permitido recrut.ai.")
            try:
                await page.wait_for_load_state("networkidle", timeout=8000)
            except PlaywrightTimeoutError:
                pass
            await page.wait_for_timeout(1500)
            before = await page.evaluate(INSPECT_DOM_JS)

            # Só clica em botão visível, habilitado e explicitamente type=button
            # (ou role=button fora de formulário). Nunca clica em submit/link.
            button_locator = page.locator("button, [role='button']")
            count = min(await button_locator.count(), 250)
            for index in range(count):
                element = button_locator.nth(index)
                try:
                    if not await element.is_visible():
                        continue
                    text = (await element.inner_text(timeout=1000)).strip()
                    aria = (await element.get_attribute("aria-label")) or ""
                    candidate_text = text or aria
                    if not CTA_PATTERN.search(candidate_text):
                        continue
                    tag = (await element.evaluate("el => el.tagName.toLowerCase()"))
                    button_type = await element.get_attribute("type")
                    inside_form = await element.evaluate("el => Boolean(el.closest('form'))")
                    disabled = await element.is_disabled()
                    safe_non_submit = (
                        not disabled
                        and ((tag == "button" and (button_type or "").lower() == "button")
                             or (await element.get_attribute("role") == "button" and not inside_form))
                    )
                    if not safe_non_submit:
                        click_attempt = {
                            "performed": False,
                            "reason": "CTA encontrado, mas não era um botão explicitamente seguro para clique sem envio.",
                            "text": candidate_text[:180],
                            "button_type": button_type or ("implicit-submit" if tag == "button" else None),
                            "inside_form": bool(inside_form),
                            "disabled": bool(disabled),
                        }
                        continue
                    await element.click(timeout=4000)
                    click_attempt = {"performed": True, "text": candidate_text[:180], "type": "button"}
                    await page.wait_for_timeout(1200)
                    break
                except Exception as exc:
                    click_attempt = {"performed": False, "reason": f"Não foi possível inspecionar/clicar no CTA: {type(exc).__name__}"}

            if page.url and not allowed_url(page.url):
                raise RuntimeError("Após a inspeção, a URL saiu do domínio permitido recrut.ai.")
            after = await page.evaluate(INSPECT_DOM_JS)
            try:
                form_submit_events = await page.evaluate("window.__readOnlyFormSubmitCount || 0")
            except Exception:
                form_submit_events = 0

        except Exception as exc:
            navigation_error = f"{type(exc).__name__}: {exc}"
        finally:
            await context.close()
            await browser.close()

    forms_after = after.get("visible_forms", []) if after else []
    candidate_forms = [form for form in forms_after if form.get("application_related")]
    ctas = (after.get("application_buttons", []) if after else []) + (after.get("application_links", []) if after else [])
    if candidate_forms:
        application_status = "formulario_de_candidatura_visivel_sem_envio"
    elif ctas:
        application_status = "botao_ou_link_de_candidatura_visivel_sem_formulario"
    else:
        application_status = "nao_localizado_na_pagina_renderizada"

    passed = navigation_error is None and bool(after.get("url")) and allowed_url(after.get("url", ""))
    report = {
        "test": "read_only_application_ui_inspection_2214",
        "validation_passed": passed,
        "official_page": TARGET_URL,
        "final_page": after.get("url") if after else None,
        "page_title": after.get("title") if after else None,
        "application_status": application_status,
        "initial_dom": before,
        "dom_after_safe_cta_click": after,
        "safe_button_click": click_attempt,
        "candidate_forms_found": len(candidate_forms),
        "form_submission_attempted": False,
        "form_submit_events_prevented": form_submit_events,
        "blocked_requests": blocked_requests,
        "allowed_get_head_requests": allowed_request_count,
        "database_access": False,
        "database_url_configured": False,
        "publishing_enabled": False,
        "candidate_creation": False,
        "writes_performed": False,
        "navigation_error": navigation_error,
        "interpretation": (
            "A presença de botão ou formulário comprova apenas que a interface de candidatura foi apresentada; "
            "nenhum dado foi preenchido ou enviado e isso, isoladamente, não confirma contratação nem disponibilidade final."
        ),
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
