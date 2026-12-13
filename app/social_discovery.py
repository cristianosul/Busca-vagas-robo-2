"""Descoberta conservadora de publicações individuais em grupos do Facebook.

As páginas de grupos são pistas auxiliares. Somente URLs que apontam
 diretamente para publicações individuais podem ser retornadas. Quando uma
prévia de post é fornecida como contexto, o conteúdo do permalink também deve
corresponder ao autor ou a termos distintivos daquela prévia.
"""

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from app.discovery_quality import plain
from app.search_engine import (
    MAX_QUERY_LENGTH,
    SearchProviderError,
    SearchQuotaExhausted,
    SearchResult,
)

MAX_GROUP_QUERIES_PER_MUNICIPALITY = 1
MAX_GROUP_IDENTIFIER_LENGTH = 100

_CONTEXT_STOPWORDS = {
    "vaga", "vagas", "para", "com", "uma", "um", "de", "do", "da",
    "dos", "das", "em", "no", "na", "nos", "nas", "e", "ou",
    "por", "seu", "sua", "envie", "enviar", "curriculo",
    "estamos", "contratando", "empresa", "local", "cidade", "grupo",
    "caxias", "sul", "rio", "branco", "recife", "brasilia", "sao",
    "paulo", "rs", "sp", "pe", "ac", "df", "estamos", "oportunidade",
    "oportunidades", "processo", "seletivo", "whatsapp", "email",
    "telefone", "contato", "currículos", "curriculos", "interessados",
    "interessadas", "encaminhar", "encaminhe", "candidatar", "currículo",
}


@dataclass(frozen=True)
class FacebookPostMatch:
    category: str
    query: str
    normalized_url: str
    result: SearchResult
    municipality: str
    state: str
    context_match: bool | None = None
    context_evidence: tuple[str, ...] = ()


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
    """Retorna o identificador de uma página-base de grupo."""
    if not isinstance(url, str) or not url.strip():
        return None

    try:
        parsed = urlsplit(url)
    except ValueError:
        return None

    if parsed.scheme.lower() != "https" or not _is_facebook_host(parsed.hostname):
        return None

    segments = [segment for segment in parsed.path.split("/") if segment]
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
    """Aceita somente permalink individual de publicação de grupo."""
    if not isinstance(url, str) or not url.strip():
        return False

    try:
        parsed = urlsplit(url)
    except ValueError:
        return False

    if parsed.scheme.lower() != "https" or not _is_facebook_host(parsed.hostname):
        return False

    segments = [segment for segment in parsed.path.split("/") if segment]
    if len(segments) != 4 or segments[0].lower() != "groups":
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


def _validate_municipality(municipality_name, state):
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


def _normalized_searchable_text(value):
    """Normaliza pontuação e espaços para comparação de trechos."""
    return " ".join(re.findall(r"[a-z0-9]+", plain(value)))


def _context_profile(post_context):
    """Extrai termos relevantes de todo o texto da prévia."""
    if post_context is None:
        return "", ()

    if not isinstance(post_context, dict):
        raise ValueError("O contexto da publicação deve ser um dicionário.")

    author = post_context.get("author", "")
    text = post_context.get("text", "")

    if not isinstance(author, str) or not isinstance(text, str):
        raise ValueError("Autor e texto do contexto precisam ser textos.")

    normalized_author = " ".join(author.split()).strip()

    words = re.findall(r"[A-Za-zÀ-ÿ0-9]+", text)
    distinctive = []
    seen = set()

    generic_terms = {
        "aberta", "abertas", "contratacao", "contratando",
        "contrata", "emprego", "empregos", "trabalho",
        "oportunidade", "oportunidades", "recrutamento",
        "recrutando", "selecao", "seletivo", "aberto",
        "empresa", "empresas", "curriculo", "curriculos",
        "interessados", "interessadas",
    }

    for word in words:
        normalized = plain(word)

        if len(normalized) < 4:
            continue

        if normalized in _CONTEXT_STOPWORDS or normalized in generic_terms:
            continue

        if normalized in seen:
            continue

        seen.add(normalized)
        distinctive.append(word)

    # Prioriza nomes de empresas, funções e termos mais específicos,
    # mesmo quando aparecem depois no texto da publicação.
    distinctive.sort(key=lambda word: len(plain(word)), reverse=True)

    return normalized_author, tuple(distinctive[:8])
 

def _context_search_terms(post_context):
    """Gera termos de consulta sem copiar o texto inteiro da vaga."""
    author, distinctive = _context_profile(post_context)
    terms = []
    if author:
        terms.append(f'"{author[:70]}"')
    if distinctive:
        terms.append('"' + " ".join(distinctive[:4]) + '"')
    return tuple(terms)


def _match_post_context(result, post_context):
    """Exige autor ou pelo menos dois termos distintivos no próprio resultado."""
    if post_context is None:
        return None, ()

    author, distinctive = _context_profile(post_context)
    title = getattr(result, "title", "") or ""
    snippet = getattr(result, "snippet", "") or ""
    candidate_text = _normalized_searchable_text(f"{title} {snippet}")
    candidate_words = set(candidate_text.split())
    normalized_author = _normalized_searchable_text(author)
    evidence = []

    if normalized_author and f" {normalized_author} " in f" {candidate_text} ":
        evidence.append("author:" + normalized_author)

    matched_terms = [
        plain(term) for term in distinctive
        if _normalized_searchable_text(term) in candidate_words
    ]
    if len(matched_terms) >= 2:
        evidence.append("terms:" + ",".join(matched_terms))

    return bool(evidence), tuple(evidence)


def build_facebook_group_posts_query(
    group_url,
    municipality_name,
    state,
    *,
    post_context=None,
):
    """Monta consulta direcionada ao grupo e, se possível, a uma prévia."""
    group_identifier = facebook_group_identifier(group_url)
    if group_identifier is None:
        raise ValueError("A URL informada não é uma página-base válida de grupo.")

    _validate_municipality(municipality_name, state)
    base = (
        f'site:facebook.com/groups/{group_identifier}/posts '
        f'"{municipality_name.strip()}" "{state.strip().upper()}"'
    )
    context_terms = _context_search_terms(post_context)
    vacancy_terms = '("vaga para" OR "estamos contratando" OR "envie seu currículo")'
    query = base

    for term in context_terms:
        candidate = f"{query} {term}"
        if len(candidate) + len(vacancy_terms) + 1 <= MAX_QUERY_LENGTH:
            query = candidate

    query = f"{query} {vacancy_terms}"
    if len(query) > MAX_QUERY_LENGTH:
        raise ValueError("A consulta de publicação ultrapassou o limite permitido.")
    return query


def build_facebook_municipality_posts_query(municipality_name, state):
    """Busca publicações de grupos sem depender de grupo previamente encontrado."""
    _validate_municipality(municipality_name, state)
    query = (
        'site:facebook.com/groups/ '
        f'"{municipality_name.strip()}" "{state.strip().upper()}" '
        '("vaga" OR "contratando" OR "currículo")'
    )
    if len(query) > MAX_QUERY_LENGTH:
        raise ValueError("A consulta municipal de publicações ultrapassou o limite permitido.")
    return query


def _search_query(
    search_engine,
    query,
    municipality_name,
    state,
    limit,
    expected_group=None,
    post_context=None,
):
    """Executa uma consulta e conserva apenas permalinks contextualizados."""
    matches = []
    errors = []
    try:
        results = search_engine.search(query, limit=limit)
    except SearchQuotaExhausted:
      raise
    except SearchProviderError as exc:
      errors.append(FacebookPostSearchError(query=query, message=str(exc)))
      return matches, errors

    seen_urls = set()
    for result in results:
        result_url = getattr(result, "url", "")
        if not is_facebook_group_post_permalink(
            result_url,
            expected_group=expected_group,
        ):
            continue
        if result_url in seen_urls:
            continue

        context_match, context_evidence = _match_post_context(result, post_context)
        if post_context is not None and not context_match:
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
                context_match=context_match,
                context_evidence=context_evidence,
            )
        )
    return matches, errors


def search_facebook_group_posts(
    search_engine,
    group_urls,
    municipality_name,
    state,
    *,
    limit=3,
    max_group_queries=MAX_GROUP_QUERIES_PER_MUNICIPALITY,
    post_context=None,
):
    """Pesquisa permalinks com limite rígido e correspondência contextual.

    Se houver grupo conhecido, pesquisa dentro dele. Se não houver, faz uma
    busca municipal alternativa. Quando post_context é informado, resultados
    só são aceitos se autor ou pelo menos dois termos distintivos estiverem
    presentes no título/snippet do próprio permalink. A data e a localidade
    nunca são copiadas da prévia.
    """
    if isinstance(group_urls, str):
        raise ValueError("As URLs de grupos devem ser uma sequência.")
    if not callable(getattr(search_engine, "search", None)):
        raise ValueError("Mecanismo de pesquisa inválido.")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 20:
        raise ValueError("O limite deve estar entre 1 e 20.")
    if (
        isinstance(max_group_queries, bool)
        or not isinstance(max_group_queries, int)
        or not 0 <= max_group_queries <= 3
    ):
        raise ValueError("O limite de consultas complementares deve estar entre 0 e 3.")

    _validate_municipality(municipality_name, state)
    if post_context is not None:
        _context_profile(post_context)  # valida formato antes de chamar o provedor
    if max_group_queries == 0:
        return FacebookPostSearchReport((), (), ())

    group_identifiers = []
    seen_groups = set()
    for group_url in group_urls:
        identifier = facebook_group_identifier(group_url)
        if identifier is None:
            continue
        key = identifier.casefold()
        if key in seen_groups:
            continue
        seen_groups.add(key)
        group_identifiers.append((group_url, identifier))

    if not group_identifiers:
        query = build_facebook_municipality_posts_query(municipality_name, state)
        matches, errors = _search_query(
            search_engine, query, municipality_name, state, limit
        )
        return FacebookPostSearchReport(
            queries=(query,), matches=tuple(matches), errors=tuple(errors)
        )

    queries = []
    matches = []
    errors = []
    seen_urls = set()
    for group_url, group_identifier in group_identifiers:
        if len(queries) >= max_group_queries:
            break
        query = build_facebook_group_posts_query(
            group_url,
            municipality_name,
            state,
            post_context=post_context,
        )
        queries.append(query)
        group_matches, group_errors = _search_query(
            search_engine,
            query,
            municipality_name,
            state,
            limit,
            expected_group=group_identifier,
            post_context=post_context,
        )
        errors.extend(group_errors)
        for match in group_matches:
            if match.normalized_url in seen_urls:
                continue
            seen_urls.add(match.normalized_url)
            matches.append(match)

    return FacebookPostSearchReport(
        queries=tuple(queries), matches=tuple(matches), errors=tuple(errors)
    )
