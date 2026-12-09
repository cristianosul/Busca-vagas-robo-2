"""Reconhecimento conservador de páginas públicas de ATS/plataformas de vagas.

O módulo apenas identifica hosts e formatos de URL. Não faz requisições,
não valida o DNS e não libera URLs para extração por si só.
A validação HTTPS/DNS/robots continua sob responsabilidade dos leitores seguros.
"""
from __future__ import annotations

from urllib.parse import urlsplit


# Domínios públicos usados por plataformas de recrutamento. Para plataformas
# multi-tenant, aceita-se apenas subdomínio do domínio oficial listado.
_ATS_DOMAINS = {
    "greenhouse": ("boards.greenhouse.io", "job-boards.greenhouse.io"),
    "lever": ("jobs.lever.co",),
    "ashby": ("jobs.ashbyhq.com",),
    "smartrecruiters": ("careers.smartrecruiters.com", "jobs.smartrecruiters.com"),
    "workday": ("myworkdayjobs.com",),
    "jobvite": ("jobs.jobvite.com",),
    "workable": ("apply.workable.com", "jobs.workable.com"),
    "teamtailor": ("teamtailor.com",),
    "recruitee": ("recruitee.com",),
    "icims": ("jobs.icims.com", "careers.icims.com"),
    "successfactors": ("successfactors.com", "successfactors.eu"),
    # Página de carreira Gupy: cada empresa usa um subdomínio próprio.
    "gupy": ("gupy.io",),
}


def detect_ats_platform(host: str) -> str | None:
    """Retorna o ATS para um host permitido, sem aceitar sufixos falsos."""
    if not isinstance(host, str):
        return None
    host = host.lower().rstrip(".")
    if not host:
        return None
    for platform, domains in _ATS_DOMAINS.items():
        for domain in domains:
            if host == domain or host.endswith("." + domain):
                return platform
    return None


def classify_ats_path(host: str, path: str) -> str | None:
    """Classifica rota conhecida como ``listing`` ou ``individual``.

    Retorna None quando o host/rota não oferece evidência estrutural suficiente.
    A classificação nunca significa vaga aprovada; os demais filtros continuam
    obrigatórios.
    """
    platform = detect_ats_platform(host)
    if platform is None:
        return None

    segments = [part for part in (path or "").strip("/").split("/") if part]
    lowered = [part.lower() for part in segments]

    if platform == "greenhouse":
        if len(lowered) >= 3 and lowered[1] == "jobs":
            return "individual"
        # O link hospedado direto da Greenhouse também usa /{jobId}.
        if len(lowered) == 1 and lowered[0].isdigit():
            return "individual"
        if len(lowered) == 1:
            return "listing"

    elif platform == "lever":
        if len(lowered) >= 2:
            return "individual"
        if len(lowered) == 1:
            return "listing"

    elif platform == "ashby":
        if len(lowered) >= 2:
            return "individual"
        if len(lowered) == 1:
            return "listing"

    elif platform == "smartrecruiters":
        # O padrão clássico usa /Empresa/ID-da-vaga; algumas páginas usam
        # /jobs/ID. A landing page costuma ter apenas /Empresa.
        if len(lowered) >= 2:
            return "individual"
        if len(lowered) == 1:
            return "listing"

    elif platform == "workday":
        if "job" in lowered:
            return "individual"
        if len(lowered) >= 1:
            return "listing"

    elif platform == "jobvite":
        if len(lowered) >= 3 and lowered[1] == "job":
            return "individual"
        if len(lowered) == 1:
            return "listing"

    elif platform == "workable":
        if len(lowered) >= 3 and lowered[-2] == "j":
            return "individual"
        if len(lowered) == 2 and lowered[0] == "j":
            return "individual"
        if len(lowered) == 1:
            return "listing"

    elif platform == "teamtailor":
        if len(lowered) >= 2 and lowered[0] == "jobs":
            return "individual"
        if lowered == ["jobs"]:
            return "listing"

    elif platform == "recruitee":
        if len(lowered) >= 2 and lowered[0] in {"o", "jobs"}:
            return "individual"
        if lowered in ([], ["jobs"]):
            return "listing"

    elif platform == "icims":
        if len(lowered) >= 2 and lowered[0] == "jobs" and lowered[1] != "search":
            return "individual"
        if lowered[:2] == ["jobs", "search"] or lowered == ["jobs"]:
            return "listing"

    elif platform == "successfactors":
        if "job" in lowered:
            return "individual"
        if "career" in lowered or not lowered:
            return "listing"

    elif platform == "gupy":
        # A Gupy identifica a página pública de uma vaga pelo caminho
        # /candidates/jobs/{jobId}; o sufixo /apply abre o formulário.
        if len(lowered) >= 3 and lowered[:2] == ["candidates", "jobs"]:
            return "individual"
        if len(lowered) >= 2 and lowered[0] == "job":
            return "individual"
        if not lowered or lowered in (["jobs"], ["careers"], ["vagas"]):
            return "listing"

    return None


def classify_ats_url(url: str) -> str | None:
    """Conveniente para consumidores que recebem a URL completa."""
    if not isinstance(url, str):
        return None
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        return None
    if parsed.username or parsed.password:
        return None
    try:
        if parsed.port not in (None, 443):
            return None
    except ValueError:
        return None
    # Greenhouse também permite publicar uma vaga individual na URL-base
    # da empresa, identificada pelo parâmetro oficial gh_jid. Essa indicação
    # específica prevalece sobre a rota-base, que normalmente é a listagem.
    if detect_ats_platform(parsed.hostname) == "greenhouse":
        from urllib.parse import parse_qs

        job_ids = parse_qs(parsed.query).get("gh_jid", [])
        if any(value.isdigit() for value in job_ids):
            return "individual"

    return classify_ats_path(parsed.hostname, parsed.path)
