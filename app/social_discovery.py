
"""Descoberta conservadora de publicações individuais em grupos do Facebook.

As páginas de grupos são apenas fontes auxiliares para revisão.
Somente URLs que apontam diretamente para uma publicação do grupo
podem ser retornadas como publicações individuais.
"""

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from app.search_engine import (
    MAX_QUERY_LENGTH,
    SearchProviderError,
    SearchResult,
)


MAX_GROUP_QUERIES_PER_MUNICIPALITY = 1
MAX_GROUP_IDENTIFIER_LENGTH = 100


@dataclass(frozen=True)
class FacebookPostMatch:
    category: str
    query: str
    normalized_url: str
    result: SearchResult
    municipality: str
    state: str


@dataclass(frozen=True)
class FacebookPostSearchError:
    query: str
    message: str


@dataclass(frozen=True)
class FacebookPostSearchReport:
    queries: tuple[str, ...]
    matches: tuple[FacebookPostMatch, ...]
    errors: tuple[FacebookPostSearchError, ...]


def _is_facebook_host(host):
    host = (host or "").lower().rstrip(".")
    return host == "facebook.com" or host.endswith(".facebook.com")


def facebook_group_identifier(url):
    """Retorna o identificador de uma página-base de grupo do Facebook.

    Não aceita perfis, publicações individuais ou páginas internas do grupo.
    """

    if not isinstance(url, str) or not url.strip():
        return None

    try:
        parsed = urlsplit(url)
    except ValueError:
        return None

    if parsed.scheme.lower() != "https":
        return None

    if not _is_facebook_host(parsed.hostname):
        return None

    segments = [
        segment
        for segment in parsed.path.split("/")
        if segment
    ]

    if len(segments) != 2 or segments[0].lower() != "groups":
        return None

    identifier = segments[1]

    if (
        len(identifier) > MAX_GROUP_IDENTIFIER_LENGTH
        or not re.fullmatch(r"[A-Za-z0-9._-]+", identifier)
    ):
        return None

    return identifier


def is_facebook_group_post_permalink(url, expected_group=None):
    """Aceita somente permalink individual dentro do grupo esperado."""

    if not isinstance(url, str) or not url.strip():
        return False

    try:
        parsed = urlsplit(url)
    except ValueError:
        return False

    if parsed.scheme.lower() != "https":
        return False

    if not _is_facebook_host(parsed.hostname):
        return False

    segments = [
        segment
        for segment in parsed.path.split("/")
        if segment
    ]

    if len(segments) != 4:
        return False

    if segments[0].lower() != "groups":
        return False

    group_identifier = segments[1]

    if not re.fullmatch(r"[A-Za-z0-9._-]+", group_identifier):
        return False

    if segments[2].lower() not in {"posts", "permalink"}:
        return False

    if not re.fullmatch(r"[A-Za-z0-9._-]+", segments[3]):
        return False

    if expected_group is not None:
        if group_identifier.casefold() != expected_group.casefold():
            return False

    return True


def build_facebook_group_posts_query(
    group_url,
    municipality_name,
    state,
):
    """Monta uma consulta direcionada às publicações de um grupo específico."""

    group_identifier = facebook_group_identifier(group_url)

    if group_identifier is None:
        raise ValueError("A URL informada não é uma página-base válida de grupo.")

    if (
        not isinstance(municipality_name, str)
        or not municipality_name.strip()
        or len(municipality_name.strip()) > 100
    ):
        raise ValueError("Nome de município inválido.")

    if (
        not isinstance(state, str)
        or not re.fullmatch(r"[A-Za-z]{2}", state.strip())
    ):
        raise ValueError("UF inválida.")

    query = (
        f'site:facebook.com/groups/{group_identifier}/posts '
        f'"{municipality_name.strip()}" "{state.strip().upper()}" '
        '("vaga para" OR "estamos contratando" OR "envie seu currículo")'
    )

    if len(query) > MAX_QUERY_LENGTH:
        raise ValueError("A consulta de publicação ultrapassou o limite permitido.")

    return query


def search_facebook_group_posts(
    search_engine,
    group_urls,
    municipality_name,
    state,
    *,
    limit=3,
    max_group_queries=MAX_GROUP_QUERIES_PER_MUNICIPALITY,
):
    """Pesquisa permalinks individuais, com limite rígido de consultas.

    Páginas de grupos nunca são retornadas como publicações individuais.
    Resultados de outros grupos também são descartados.
    """

    if isinstance(group_urls, str):
        raise ValueError("As URLs de grupos devem ser uma sequência.")

    if not callable(getattr(search_engine, "search", None)):
        raise ValueError("Mecanismo de pesquisa inválido.")

    if (
        isinstance(limit, bool)
        or not isinstance(limit, int)
        or not 1 <= limit <= 20
    ):
        raise ValueError("O limite deve estar entre 1 e 20.")

    if (
        isinstance(max_group_queries, bool)
        or not isinstance(max_group_queries, int)
        or not 0 <= max_group_queries <= 3
    ):
        raise ValueError("O limite de consultas complementares deve estar entre 0 e 3.")

    queries = []
    matches = []
    errors = []
    seen_groups = set()
    seen_urls = set()

    for group_url in group_urls:
        if len(queries) >= max_group_queries:
            break

        group_identifier = facebook_group_identifier(group_url)

        if group_identifier is None:
            continue

        group_key = group_identifier.casefold()

        if group_key in seen_groups:
            continue

        seen_groups.add(group_key)

        query = build_facebook_group_posts_query(
            group_url,
            municipality_name,
            state,
        )
        queries.append(query)

        try:
            results = search_engine.search(query, limit=limit)
        except SearchProviderError as exc:
            errors.append(
                FacebookPostSearchError(
                    query=query,
                    message=str(exc),
                )
            )
            continue

        for result in results:
            result_url = getattr(result, "url", "")

            if not is_facebook_group_post_permalink(
                result_url,
                expected_group=group_identifier,
            ):
                continue

            if result_url in seen_urls:
                continue

            seen_urls.add(result_url)

            matches.append(
                FacebookPostMatch(
                    category="social:facebook_post",
                    query=query,
                    normalized_url=result_url,
                    result=result,
                    municipality=municipality_name,
                    state=state.upper(),
                )
            )

    return FacebookPostSearchReport(
        queries=tuple(queries),
        matches=tuple(matches),
        errors=tuple(errors),
                      )
  
