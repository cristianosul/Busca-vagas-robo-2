"""Diagnóstico conservador de conteúdo HTML; não executa JavaScript nem acessa a rede."""
from __future__ import annotations

import re
from typing import Iterable
from urllib.parse import urlsplit

_JS_MARKERS = (
    "__NEXT_DATA__",
    "__NUXT__",
    "data-reactroot",
    'id="root"',
    "id='root'",
    'id="app"',
    "id='app'",
    'type="module"',
)
_SCRIPT = re.compile(r"<\s*script\b", re.I)


def _has_valid_application_link(job: object) -> bool:
    """Retorna True somente quando há ao menos uma URL HTTP(S) absoluta."""
    links = getattr(job, "application_urls", ())
    if not isinstance(links, (tuple, list, set)):
        return False
    for link in links:
        if not isinstance(link, str) or not link.strip():
            continue
        try:
            parsed = urlsplit(link.strip())
        except ValueError:
            continue
        if parsed.scheme.lower() in {"http", "https"} and parsed.netloc:
            return True
    return False


def diagnose_extraction(html: str, extracted_jobs: Iterable[object]) -> dict[str, str]:
    if not isinstance(html, str):
        raise TypeError("html deve ser uma string")

    for job in list(extracted_jobs or []):
        title = getattr(job, "title", None)
        structured = getattr(job, "structured_data_found", False) is True
        supporting = (
            getattr(job, "company", None),
            getattr(job, "description", None),
            getattr(job, "requirements", None),
            getattr(job, "location", None),
            getattr(job, "date_posted", None),
            getattr(job, "valid_through", None),
            getattr(job, "identifier", None),
            getattr(job, "job_url", None),
        )
        has_supporting_field = any(
            isinstance(value, str) and value.strip() for value in supporting
        )
        has_application_link = _has_valid_application_link(job)

        if structured and (
            (isinstance(title, str) and title.strip()) or has_supporting_field
        ):
            return {
                "status": "extracted",
                "reason": "structured_job_posting_found",
            }

        if isinstance(title, str) and title.strip() and (
            has_supporting_field or has_application_link
        ):
            return {
                "status": "extracted",
                "reason": "title_and_supporting_job_data_found",
            }

        # Um link absoluto de candidatura já é um dado material da oportunidade,
        # mesmo quando a página não fornece título ou descrição.
        if has_application_link:
            return {
                "status": "extracted",
                "reason": "application_link_found",
            }

    lowered = html.casefold()
    if _SCRIPT.search(html) and any(
        marker.casefold() in lowered for marker in _JS_MARKERS
    ):
        return {
            "status": "javascript_render_required",
            "reason": "javascript_application_shell_without_server_rendered_job_data",
        }

    return {
        "status": "no_job_content",
        "reason": "no_material_job_fields_or_recognized_javascript_shell",
    }


__all__ = ["diagnose_extraction"]
