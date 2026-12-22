"""Auditoria somente de leitura da vaga 2214. Não clica, não preenche,
não envia formulários, não usa banco e só permite GET/HEAD no host oficial."""
import asyncio, json, re, sys
from datetime import datetime, timezone
from urllib.parse import urlparse
from playwright.async_api import async_playwright, TimeoutError as PlaywrightTimeoutError

URL = "https://grupoiquine.jobs.recrut.ai/coresdofuturo/job/JETNPT"
HOST = "grupoiquine.jobs.recrut.ai"
CLOSED = [
    r"vaga\s+(?:foi\s+)?encerrada",
    r"processo\s+seletivo\s+(?:foi\s+)?encerrado",
    r"inscri[cç][õo]es?\s+encerradas?",
    r"n[aã]o\s+est[aá]\s+(?:mais\s+)?recebendo\s+(?:inscri[cç][õo]es|candidaturas)",
    r"oportunidade\s+n[aã]o\s+est[aá]\s+mais\s+dispon[ií]vel",
    r"job\s+(?:is\s+)?closed",
    r"position\s+has\s+been\s+filled",
    r"applications?\s+are\s+closed",
]
OPEN = [
    r"inscri[cç][õo]es?\s+abertas?", r"candidate-se", r"inscreva-se",
    r"inscrever-se\s+na\s+vaga", r"apply\s+now", r"submit\s+application"
]

def allowed(url):
    try:
        p = urlparse(url)
        return p.scheme == "https" and p.hostname == HOST and not p.username and not p.password
    except Exception:
        return False

def hits(patterns, text):
    return [p for p in patterns if re.search(p, text, re.I)]

async def main():
    blocked, allowed_count = [], 0
    status_code = None
    final_url = title = body = error = None
    ctas, jsonld = [], []
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context(locale="pt-BR", timezone_id="America/Sao_Paulo")
        async def guard(route):
            nonlocal allowed_count
            req = route.request
            if req.method.upper() not in {"GET", "HEAD"} or not allowed(req.url):
                if len(blocked) < 30:
                    blocked.append({"method": req.method, "url": req.url, "reason": "fora da política GET/HEAD e host oficial"})
                await route.abort("blockedbyclient")
            else:
                allowed_count += 1
                await route.continue_()
        await context.route("**/*", guard)
        page = await context.new_page()
        try:
            response = await page.goto(URL, wait_until="domcontentloaded", timeout=45000)
            if response is None:
                raise RuntimeError("Sem resposta HTTP")
            status_code = response.status
            if status_code >= 400:
                raise RuntimeError(f"HTTP {status_code}")
            if not allowed(page.url):
                raise RuntimeError("Redirecionamento para host não autorizado")
            try:
                await page.wait_for_load_state("networkidle", timeout=8000)
            except PlaywrightTimeoutError:
                pass
            await page.wait_for_timeout(1000)
            final_url, title = page.url, await page.title()
            body = re.sub(r"\s+", " ", (await page.locator("body").inner_text()) ).strip()[:20000]
            jsonld = await page.locator('script[type="application/ld+json"]').evaluate_all(
                """els => els.slice(0,20).map(e => { try { return JSON.parse(e.textContent || "null"); } catch (_) { return null; } })"""
            )
            ctas = await page.locator("button,a,[role='button']").evaluate_all(
                """els => els.slice(0,100).map(e => {
                  const t=(e.innerText || e.getAttribute('aria-label') || '').replace(/\\s+/g,' ').trim();
                  if (!/inscrev|candidat|apply|application/i.test(t)) return null;
                  const r=e.getBoundingClientRect(), s=getComputedStyle(e);
                  return {text:t.slice(0,160),tag:e.tagName.toLowerCase(),type:e.getAttribute('type'),
                    disabled:!!(e.disabled || e.getAttribute('aria-disabled')==='true'),
                    visible:s.display!=='none' && s.visibility!=='hidden' && r.width>0 && r.height>0};
                }).filter(Boolean)"""
            )
        except Exception as e:
            error = f"{type(e).__name__}: {e}"
        finally:
            await context.close()
            await browser.close()

    closed_hits = hits(CLOSED, body or "")
    open_hits = hits(OPEN, body or "")
    valid_through = []
    def walk(x):
        if isinstance(x, dict):
            for k,v in x.items():
                if k.lower() == "validthrough" and isinstance(v, (str,int,float)):
                    valid_through.append(str(v))
                walk(v)
        elif isinstance(x, list):
            for v in x: walk(v)
    walk(jsonld)
    expired = []
    now = datetime.now(timezone.utc)
    for value in valid_through:
        try:
            d = datetime.fromisoformat(value.replace("Z","+00:00"))
            if d.tzinfo is None: d = d.replace(tzinfo=timezone.utc)
            if d < now: expired.append(value)
        except ValueError:
            pass
    enabled_cta = any(x["visible"] and not x["disabled"] for x in ctas)
    if error:
        assessment = "nao_verificado_erro_de_leitura"
    elif closed_hits or expired:
        assessment = "sinal_de_encerramento_ou_validade_expirada"
    elif open_hits:
        assessment = "sinal_textual_de_abertura_requer_confirmacao"
    elif enabled_cta:
        assessment = "interface_de_candidatura_presente_status_nao_confirmado"
    else:
        assessment = "status_desconhecido_sem_sinal_conclusivo"

    report = {
        "test":"read_only_public_vacancy_status_2214",
        "validation_passed": error is None and status_code is not None and status_code < 400,
        "source_url":URL, "final_url":final_url, "http_status":status_code, "page_title":title,
        "checked_at_utc":now.isoformat(), "status_assessment":assessment,
        "explicit_closed_signals":closed_hits, "textual_open_signals":open_hits,
        "visible_application_controls":ctas, "visible_enabled_application_control":enabled_cta,
        "jsonld_valid_through_values":valid_through, "expired_valid_through_values":expired,
        "page_text_excerpt":(body or "")[:5000], "jsonld_count":len(jsonld),
        "blocked_requests":blocked, "allowed_get_head_requests":allowed_count,
        "form_submitted":False, "form_filled":False, "buttons_clicked":False,
        "database_access":False, "database_url_configured":False, "publishing_enabled":False,
        "candidate_created":False, "writes_performed":False, "error":error,
        "decision_rule":"HTTP 200 ou botão visível não bastam para confirmar vaga aberta; sem sinal conclusivo, manter em revisão."
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["validation_passed"] else 1

if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
