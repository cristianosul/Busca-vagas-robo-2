"""Extratores HTML específicos e conservadores para Gupy, Greenhouse e Lever.

Trabalha somente sobre HTML já obtido pelo job_page_fetcher. Não faz rede,
não executa JavaScript, não consulta endpoints de API e não verifica/aprova vagas.
"""
from __future__ import annotations

from dataclasses import replace
from html import unescape
from html.parser import HTMLParser
import re
from urllib.parse import urlsplit

from app.ats_platforms import detect_ats_platform

_MAX_HTML = 2 * 1024 * 1024
_MAX_FIELDS = 30
_MAX_TEXT = 50_000
_SPACE = re.compile(r"\s+")

# Tokens são deliberadamente específicos para evitar capturar navegação/footer.
_SELECTORS = {
    "greenhouse": {
        "title": {"app-title", "job-title"},
        "description": {"job__description", "content"},
        "location": {"location", "location-name"},
    },
    "lever": {
        "title": {"posting-headline", "posting-title"},
        "description": {"section-wrapper", "posting-description"},
        "location": {"posting-categories", "location"},
    },
    "gupy": {
        "title": {"job-title", "vacancy-title", "job-name"},
        "description": {"job-description", "vacancy-description", "description"},
        "location": {"job-location", "vacancy-location", "location"},
    },
}


class _TargetTextParser(HTMLParser):
    def __init__(self, platform: str):
        super().__init__(convert_charrefs=True)
        self.targets = _SELECTORS[platform]
        self.stack: list[tuple[str, list[str]]] = []
        self.values: dict[str, list[str]] = {key: [] for key in self.targets}
        self.page_title: list[str] = []
        self.meta: dict[str, str] = {}
        self._script_depth = 0
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        attrs = {k.lower(): (v or "") for k, v in attrs}
        if tag.lower() == "script":
            self._script_depth += 1
            return
        if self._script_depth:
            return
        if tag.lower() == "title":
            self._in_title = True
        if tag.lower() == "meta":
            key = (attrs.get("property") or attrs.get("name") or "").lower()
            if key in {"og:title", "og:description", "description"} and attrs.get("content"):
                self.meta.setdefault(key, attrs["content"])
        classes = set(attrs.get("class", "").lower().split())
        ident = attrs.get("id", "").lower()
        active = [name for name, tokens in self.targets.items() if classes.intersection(tokens) or ident in tokens]
        self.stack.append((tag.lower(), active))

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag == "script" and self._script_depth:
            self._script_depth -= 1
            return
        if tag == "title":
            self._in_title = False
        if self._script_depth:
            return
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                break

    def handle_data(self, data):
        if self._script_depth:
            return
        text = data.strip()
        if not text:
            return
        if self._in_title and len(self.page_title) < 30:
            self.page_title.append(text)
        for _, active in self.stack:
            for name in active:
                if sum(len(x) for x in self.values[name]) < _MAX_TEXT and len(self.values[name]) < _MAX_FIELDS:
                    self.values[name].append(text)


def _clean(parts, limit=2000):
    if not parts:
        return None
    unique_parts = list(dict.fromkeys(part for part in parts if part))
    value = unescape(_SPACE.sub(" ", " ".join(unique_parts))).strip()
    return value[:limit] or None


def _safe_url(url: str, base: str) -> str | None:
    if not isinstance(url, str) or not url.strip():
        return None
    from urllib.parse import urljoin
    try:
        candidate = urljoin(base, url.strip())
        parsed = urlsplit(candidate)
    except ValueError:
        return None
    if parsed.scheme.lower() != "https" or not parsed.hostname or parsed.username or parsed.password:
        return None
    return candidate[:2000]


def enrich_jobs_from_ats_html(html: str, page_url: str, jobs: list, company_hint: str | None = None) -> list:
    """Enriquece o fallback HTML com campos de marcação conhecidos do ATS.

    Não cria uma vaga a partir de um título isolado. Retorna os objetos originais
    quando não encontra dados suficientes. O JSON-LD existente tem precedência.
    """
    if not isinstance(html, str) or len(html.encode("utf-8", errors="replace")) > _MAX_HTML:
        return jobs
    try:
        parsed = urlsplit(page_url)
        if parsed.scheme.lower() != "https" or not parsed.hostname:
            return jobs
        platform = detect_ats_platform(parsed.hostname)
    except (TypeError, ValueError):
        return jobs
    if platform not in _SELECTORS:
        return jobs

    # Dados JSON-LD estruturados continuam sendo a fonte prioritária.
    if any(getattr(job, "structured_data_found", False) for job in jobs):
        return jobs

    parser = _TargetTextParser(platform)
    try:
        parser.feed(html)
        parser.close()
    except Exception:
        return jobs

    title = _clean(parser.values["title"]) or _clean(parser.meta.get("og:title", "").split())
    if not title:
        title = _clean(parser.page_title[:30])
    description = _clean(parser.values["description"], _MAX_TEXT)
    location = _clean(parser.values["location"])
    if not description or len(description) < 40:
        # Um título, breadcrumb ou pequeno fragmento não deve virar descrição.
        description = None
    if not title and not description and not location:
        return jobs

    if not jobs:
        return jobs
    base_job = jobs[0]
    # Se a extração genérica não identificou conteúdo material, não fabricar
    # registro; o diagnóstico do worker continuará marcando página sem vaga.
    if not title or not (description or location or getattr(base_job, "application_urls", ())):
        return jobs

    warnings = tuple(dict.fromkeys((*getattr(base_job, "warnings", ()), f"Campos complementados pelo extrator HTML {platform}; requerem verificação independente.")))
    updates = {
        "title": title or getattr(base_job, "title", None),
        "description": description or getattr(base_job, "description", None),
        "location": location or getattr(base_job, "location", None),
        "company": getattr(base_job, "company", None),
        "company_hint": getattr(base_job, "company_hint", None) or company_hint,
        "extraction_method": f"{platform}-html",
        "warnings": warnings,
    }
    # Não promover company_hint para company e não inventar datas/tipo de contrato.
    enriched = replace(base_job, **updates)
    missing = tuple(name for name, value in (
        ("title", enriched.title), ("company", enriched.company),
        ("description", enriched.description), ("location", enriched.location),
        ("employment_type", enriched.employment_type), ("date_posted", enriched.date_posted),
        ("valid_through", enriched.valid_through),
    ) if not value)
    enriched = replace(enriched, missing_fields=missing)
    return [enriched, *jobs[1:]]


__all__ = ["enrich_jobs_from_ats_html"]
