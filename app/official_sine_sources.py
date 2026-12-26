"""Cadastro explícito de páginas oficiais SINE/FGTAS verificadas.

A lista é intencionalmente restrita a páginas institucionais de vagas ou painéis
identificados por evidência pública. Domínios .gov.br genéricos não entram
automaticamente no cadastro. Cada fonte define hosts documentais permitidos.
"""

from __future__ import annotations

from urllib.parse import urlsplit


# source_hosts: (host exato, prefixo de caminho); document_hosts: hosts exatos.
# A lista não libera subdomínios por sufixo. Exceções documentais são explícitas.
VERIFIED_SINE_SOURCES = (
    {
        "source_id": "fgtas_rs_empregos",
        "source_hosts": (
            ("fgtas.rs.gov.br", "/empregos-no-rs"),
            ("www.fgtas.rs.gov.br", "/empregos-no-rs"),
            ("fgtas.rs.gov.br", "/oportunidade-de-emprego"),
            ("www.fgtas.rs.gov.br", "/oportunidade-de-emprego"),
        ),
        "document_hosts": ("fgtas.rs.gov.br", "www.fgtas.rs.gov.br"),
    },
    {
        "source_id": "caxias_fgtas_sine",
        "source_hosts": (
            ("caxias.rs.gov.br", "/servicos/desenvolvimento-economico/vagas-de-emprego-fgtas-sine"),
            ("www.caxias.rs.gov.br", "/servicos/desenvolvimento-economico/vagas-de-emprego-fgtas-sine"),
        ),
        "document_hosts": ("gcpstorage.caxias.rs.gov.br", "caxias.rs.gov.br"),
    },
    {
        "source_id": "sedepe_pe_vagas",
        "source_hosts": (
            ("sedepe.pe.gov.br", "/vaga-de-emprego"),
            ("www.sedepe.pe.gov.br", "/vaga-de-emprego"),
        ),
        "document_hosts": ("sedepe.pe.gov.br", "www.sedepe.pe.gov.br"),
    },
    {
        "source_id": "sine_pi_vagas",
        "source_hosts": (("portal.pi.gov.br", "/sine/vagas-de-emprego"),),
        "document_hosts": ("portal.pi.gov.br",),
    },
    {
        "source_id": "sine_mg_painel",
        "source_hosts": (
            ("social.mg.gov.br", "/trabalho-e-emprego/mercado-de-trabalho/sine/painel-de-vagas-do-sine"),
            ("www.social.mg.gov.br", "/trabalho-e-emprego/mercado-de-trabalho/sine/painel-de-vagas-do-sine"),
        ),
        "document_hosts": ("social.mg.gov.br", "www.social.mg.gov.br"),
    },
    {
        "source_id": "sinebahia_ba_vagas",
        "source_hosts": (
            ("ba.gov.br", "/trabalho/280/vagas-do-dia-sinebahia"),
            ("www.ba.gov.br", "/trabalho/280/vagas-do-dia-sinebahia"),
        ),
        "document_hosts": ("ba.gov.br", "www.ba.gov.br"),
        "document_paths": ("/trabalho/280/vagas-do-dia-sinebahia",),
    },
    {
        "source_id": "setades_es_vagas",
        "source_hosts": (("dados.es.gov.br", "/dataset/vagas-de-emprego"),),
        "document_hosts": ("dados.es.gov.br",),
        "document_paths": ("/dataset/c43d6653-634a-4e6e-bd66-c9ca3f6ee106/resource",),
    },
)


def _https_host_path(url: str) -> tuple[str, str] | None:
    if not isinstance(url, str):
        return None
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower().rstrip(".")
    except (TypeError, ValueError):
        return None
    if parsed.scheme.lower() != "https" or not host or parsed.username or parsed.password:
        return None
    return host, parsed.path or "/"


def verified_sine_source_id(source_url: str, document_url: str) -> str | None:
    """Retorna o ID somente quando página e host documental constam no cadastro."""
    source = _https_host_path(source_url)
    document = _https_host_path(document_url)
    if not source or not document:
        return None
    source_host, source_path = source
    document_host, document_path = document
    for entry in VERIFIED_SINE_SOURCES:
        source_matches = any(
            source_host == host
            and (
                source_path.rstrip("/") == prefix.rstrip("/")
                or source_path.rstrip("/").startswith(prefix.rstrip("/") + "/")
            )
            for host, prefix in entry["source_hosts"]
        )
        allowed_document_paths = entry.get("document_paths")
        document_path_matches = (
            not allowed_document_paths
            or any(
                document_path.rstrip("/") == prefix.rstrip("/")
                or document_path.rstrip("/").startswith(prefix.rstrip("/") + "/")
                for prefix in allowed_document_paths
            )
        )
        if (
            source_matches
            and document_host in entry["document_hosts"]
            and document_path_matches
        ):
            return entry["source_id"]
    return None


__all__ = ["VERIFIED_SINE_SOURCES", "verified_sine_source_id"]
