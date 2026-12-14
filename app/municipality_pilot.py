"""Piloto municipal controlado do Busca Vagas — Robô 2.

A execução é somente leitura. Faz até três consultas por município, com teto
individual de 15 chamadas por provedor e fallback Tavily → Exa → Firecrawl:
1) vagas e páginas de carreira com cidade/UF explícitas;
2) grupos públicos do Facebook, usados apenas como sinal auxiliar;
3) quando houver prévia recente/local, tenta localizar o permalink individual;
   caso contrário, pesquisa SINE e fontes públicas locais.

Não conecta ao banco, não persiste descobertas, não enfileira extração,
não cria candidatos e não publica vagas.
"""

import json
import os
import re
import sys
from dataclasses import dataclass

from app.discovery_quality import assess_discovery, result_matches_municipality
from app.facebook_group_previews import (
    assess_facebook_group_post_preview,
    extract_facebook_group_post_previews,
)
from app.national_discovery import load_brazilian_municipalities
from app.provider_fallback import build_configured_search_engine
from app.search_engine import (
    MAX_QUERY_LENGTH,
    SearchProviderError,
    SearchProvidersUnavailable,
    SearchQuotaExhausted,
    SearchResult,
    normalize_search_url,
)
from app.social_discovery import (
    facebook_group_identifier,
    search_facebook_group_posts,
)

PILOT_MUNICIPALITY_CODES = (
    "1200401",  # Rio Branco/AC — Norte
    "2611606",  # Recife/PE — Nordeste
    "5300108",  # Brasília/DF — Centro-Oeste
    "3550308",  # São Paulo/SP — Sudeste
    "4305108",  # Caxias do Sul/RS — Sul
)

RESULTS_PER_QUERY = 3
PERMALINK_RESULTS_PER_QUERY = 10
MAX_QUERIES_PER_MUNICIPALITY = 3
PILOT_MAX_CALLS = 15
SOCIAL_STALE_AFTER_DAYS = 14
DEFAULT_STALE_AFTER_DAYS = 45


@dataclass(frozen=True)
class PilotMatch:
    """Resultado pesquisado, com categoria e município de referência."""

    category: str
    query: str
    normalized_url: str
    result: SearchResult
    municipality: str
    state: str
    context_match: bool | None = None
    context_evidence: tuple[str, ...] = ()


@dataclass(frozen=True)
class PilotQueryError:
    query: str
    message: str


@dataclass(frozen=True)
class PilotMunicipalityReport:
    queries: tuple[str, ...]
    matches: tuple[PilotMatch, ...]
    errors: tuple[PilotQueryError, ...]
    group_preview_records: tuple[dict, ...]
    selected_group_url: str | None
    third_query_kind: str


def pilot_stale_after_days(category):
    """Retorna a janela de atualidade conforme a categoria da descoberta."""
    if isinstance(category, str) and category.strip().lower().startswith("social:"):
        return SOCIAL_STALE_AFTER_DAYS
    return DEFAULT_STALE_AFTER_DAYS


def _value(obj, name, default=""):
    """Lê um campo tanto de dataclasses quanto de dicionários."""
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _result_payload(result):
    """Converte o resultado do provedor em dados simples para auditoria."""
    return {
        "title": _value(result, "title"),
        "url": _value(result, "url"),
        "snippet": _value(result, "snippet"),
        "provider": _value(result, "provider"),
    }


def build_pilot_vacancy_query(municipality_name, state):
    """Pesquisa vagas/páginas de carreira com cidade e UF no texto."""
    if not isinstance(municipality_name, str) or not municipality_name.strip():
        raise ValueError("Nome de município inválido.")
    if not isinstance(state, str) or not re.fullmatch(r"[A-Za-z]{2}", state.strip()):
        raise ValueError("UF inválida.")
    query = (
        f'"{municipality_name.strip()}" "{state.strip().upper()}" '
        '("vaga de emprego" OR "vagas abertas" OR "estamos contratando" '
        'OR "processo seletivo") '
        '("envie currículo" OR "candidate-se" OR "trabalhe conosco" '
        'OR carreiras) '
        "-site:facebook.com -site:instagram.com"
    )
    if len(query) > MAX_QUERY_LENGTH:
        raise ValueError("A consulta municipal ultrapassou o limite permitido.")
    return query


def build_pilot_social_group_query(municipality_name, state):
    """Pesquisa somente grupos públicos indexados, não conteúdo privado."""
    if not isinstance(municipality_name, str) or not municipality_name.strip():
        raise ValueError("Nome de município inválido.")
    if not isinstance(state, str) or not re.fullmatch(r"[A-Za-z]{2}", state.strip()):
        raise ValueError("UF inválida.")
    query = (
        'site:facebook.com/groups/ '
        f'"{municipality_name.strip()}" "{state.strip().upper()}" '
        '("vaga de emprego" OR "vagas abertas" OR "estamos contratando" '
        'OR "processo seletivo")'
    )
    if len(query) > MAX_QUERY_LENGTH:
        raise ValueError("A consulta social municipal ultrapassou o limite permitido.")
    return query


def build_pilot_official_query(municipality_name, state):
    """Pesquisa SINE e estruturas públicas locais como terceira consulta."""
    if not isinstance(municipality_name, str) or not municipality_name.strip():
        raise ValueError("Nome de município inválido.")
    if not isinstance(state, str) or not re.fullmatch(r"[A-Za-z]{2}", state.strip()):
        raise ValueError("UF inválida.")
    query = (
        f'"{municipality_name.strip()}" "{state.strip().upper()}" '
        '(SINE OR FGTAS OR "agência do trabalhador" '
        'OR "secretaria do trabalho") '
        '(vagas OR oportunidades OR emprego)'
    )
    if len(query) > MAX_QUERY_LENGTH:
        raise ValueError("A consulta de fontes públicas ultrapassou o limite permitido.")
    return query


def classify_pilot_result(result, quality, municipality_name, state):
    """Classifica resultado por tipo, localidade e atualidade."""
    location_confirmed = result_matches_municipality(result, municipality_name, state)
    if not location_confirmed:
        return "NÃO CONFIRMADA COMO VAGA MUNICIPAL", "unverified"
    date_status = quality.get("date_status")
    if date_status == "recent":
        return "MUNICIPAL CONFIRMADA — VAGA RECENTE (REVISÃO)", "current"
    if date_status == "unknown":
        return (
            "MUNICÍPIO E VAGA IDENTIFICADOS — DATA NÃO COMPROVADA (REVISÃO)",
            "date_unknown",
        )
    if date_status == "stale":
        return "VAGA MUNICIPAL COM DATA ANTIGA — NÃO CONTAR COMO ATIVA", "stale"
    if date_status == "invalid_future":
        return "DATA FUTURA INVÁLIDA — NÃO CONFIRMADA COMO ATUAL", "future"
    return (
        "MUNICÍPIO E VAGA IDENTIFICADOS — DATA NÃO COMPROVADA (REVISÃO)",
        "date_unknown",
    )


def _run_pilot_query(search_engine, query, category, municipality):
    """Executa uma chamada e retorna achados/erros sem fazer persistência."""
    matches = []
    try:
        results = search_engine.search(query, limit=RESULTS_PER_QUERY)
    except (SearchQuotaExhausted, SearchProvidersUnavailable):
        # Quando a cadeia inteira fica indisponível, o piloto deve parar; não
        # deve transformar a falta de provedores numa falha comum de consulta.
        raise
    except SearchProviderError as exc:
        return (), (PilotQueryError(query=query, message=str(exc)),)

    for result in results:
        if not isinstance(result, SearchResult):
            raise TypeError("O provedor retornou um resultado inválido.")
        normalized_url = normalize_search_url(result.url)
        matches.append(
            PilotMatch(
                category=category,
                query=query,
                normalized_url=normalized_url,
                result=result,
                municipality=municipality.name,
                state=municipality.state,
            )
        )
    return tuple(matches), ()


def collect_group_post_previews(matches, municipality_name, state):
    """Extrai prévias com autor/data de grupos, sem inventar permalink."""
    records = []
    seen = set()
    for match in matches:
        if _value(match, "category") != "social:facebook":
            continue
        group_result = _value(match, "result", {})
        group_url = _value(group_result, "url")
        if facebook_group_identifier(group_url) is None:
            continue
        for preview in extract_facebook_group_post_previews(group_result):
            quality = assess_facebook_group_post_preview(
                preview,
                municipality_name=municipality_name,
                state=state,
                stale_after_days=SOCIAL_STALE_AFTER_DAYS,
            )
            if not quality["vacancy_signals"]:
                continue
            unique_key = (
                group_url,
                preview.author.casefold(),
                preview.published_at,
                preview.text.casefold(),
            )
            if unique_key in seen:
                continue
            seen.add(unique_key)
            records.append({
                "group_url": group_url,
                "group_title": _value(group_result, "title"),
                "preview": preview,
                "quality": quality,
            })
    return records


def _is_eligible_group_preview(quality):
    return (
        quality.get("vacancy_signals") is True
        and quality.get("location_status") == "consistent"
        and quality.get("date_status") in {"recent", "unknown"}
    )


def complementary_group_query_limit(group_preview_records, group_url, post_context):
    """Define se a busca complementar no grupo pode ser executada."""
    has_vacancy_preview = any(
        item.get("group_url") == group_url
        and (item.get("quality") or {}).get("vacancy_signals") is True
        for item in group_preview_records
    )
    if not has_vacancy_preview:
        return 1
    if not isinstance(post_context, dict):
        return 0
    author = post_context.get("author")
    text = post_context.get("text")
    if (
        isinstance(author, str)
        and author.strip()
        and isinstance(text, str)
        and text.strip()
    ):
        return 1
    return 0


def select_relevant_group_urls(matches, municipality_name, state):
    """Seleciona grupo apenas quando o próprio post comprova cidade/UF e vaga.

    O nome do grupo não é usado como prova da localidade. Isso evita que um
    grupo regional ou com nome de cidade contamine posts de outras cidades.
    """
    candidates = []
    seen = set()
    for position, match in enumerate(matches):
        if _value(match, "category") != "social:facebook":
            continue
        result = _value(match, "result", {})
        group_url = _value(result, "url")
        if facebook_group_identifier(group_url) is None or group_url in seen:
            continue
        seen.add(group_url)
        eligible = []
        for preview in extract_facebook_group_post_previews(result):
            quality = assess_facebook_group_post_preview(
                preview,
                municipality_name=municipality_name,
                state=state,
                stale_after_days=SOCIAL_STALE_AFTER_DAYS,
            )
            if _is_eligible_group_preview(quality):
                eligible.append(quality)
        if not eligible:
            continue
        recent_count = sum(item.get("date_status") == "recent" for item in eligible)
        latest_date = max(
            (item.get("publication_date") or "" for item in eligible),
            default="",
        )
        score = (recent_count, len(eligible), latest_date, -position)
        candidates.append((score, group_url))
    if not candidates:
        return []
    candidates.sort(key=lambda item: item[0], reverse=True)
    return [candidates[0][1]]


def select_group_post_context(group_preview_records, group_url):
    """Escolhe a prévia local mais recente para buscar seu permalink.

    A data e a localidade da prévia não são transferidas para o resultado
    encontrado. O permalink terá de fornecer sua própria evidência.
    """
    eligible = []
    for item in group_preview_records:
        if item.get("group_url") != group_url:
            continue
        quality = item.get("quality") or {}
        if not _is_eligible_group_preview(quality):
            continue
        preview = item.get("preview")
        if preview is None:
            continue
        eligible.append((
            0 if quality.get("date_status") == "recent" else 1,
            quality.get("publication_date") or "",
            preview,
        ))
    if not eligible:
        return None
    eligible.sort(key=lambda entry: entry[1], reverse=True)
    eligible.sort(key=lambda entry: entry[0])
    preview = eligible[0][2]
    return {"author": preview.author, "text": preview.text}


def search_municipality_pilot(search_engine, municipality):
    """Executa o plano adaptativo com no máximo três chamadas para a cidade."""
    core_query = build_pilot_vacancy_query(municipality.name, municipality.state)
    social_query = build_pilot_social_group_query(municipality.name, municipality.state)
    core_matches, core_errors = _run_pilot_query(
        search_engine, core_query, f"municipality:{municipality.state}", municipality
    )
    social_matches, social_errors = _run_pilot_query(
        search_engine, social_query, "social:facebook", municipality
    )
    previews = collect_group_post_previews(social_matches, municipality.name, municipality.state)
    group_urls = select_relevant_group_urls(social_matches, municipality.name, municipality.state)
    selected_group = group_urls[0] if group_urls else None
    post_context = select_group_post_context(previews, selected_group) if selected_group else None
    queries = [core_query, social_query]
    matches = list(core_matches) + list(social_matches)
    errors = list(core_errors) + list(social_errors)

    if selected_group and post_context:
        third_query_kind = "facebook_permalink"
        social_report = search_facebook_group_posts(
            search_engine,
            [selected_group],
            municipality.name,
            municipality.state,
            limit=PERMALINK_RESULTS_PER_QUERY,
            max_group_queries=1,
            post_context=post_context,
        )
        unavailable_errors = [
            item.message
            for item in social_report.errors
            if SearchProvidersUnavailable.marker in item.message
        ]
        if unavailable_errors:
            # O módulo social converte indisponibilidade em erro de consulta.
            # Relevamos o marcador estável para encerrar o piloto imediatamente.
            raise SearchProvidersUnavailable(unavailable_errors)
        queries.extend(social_report.queries)
        errors.extend(
            PilotQueryError(query=item.query, message=item.message)
            for item in social_report.errors
        )
        matches.extend(
            PilotMatch(
                category=item.category,
                query=item.query,
                normalized_url=item.normalized_url,
                result=item.result,
                municipality=item.municipality,
                state=item.state,
                context_match=item.context_match,
                context_evidence=item.context_evidence,
            )
            for item in social_report.matches
        )
    else:
        third_query_kind = "official_sources"
        official_query = build_pilot_official_query(municipality.name, municipality.state)
        official_matches, official_errors = _run_pilot_query(
            search_engine,
            official_query,
            f"official_sources:{municipality.state}",
            municipality,
        )
        queries.append(official_query)
        matches.extend(official_matches)
        errors.extend(official_errors)

    if len(queries) > MAX_QUERIES_PER_MUNICIPALITY:
        raise RuntimeError("O plano excedeu três consultas para um município.")
    return PilotMunicipalityReport(
        queries=tuple(queries),
        matches=tuple(matches),
        errors=tuple(errors),
        group_preview_records=tuple(previews),
        selected_group_url=selected_group,
        third_query_kind=third_query_kind,
    )


def _group_preview_status(quality):
    classification = quality.get("classification")
    if classification == "possible_recent_needs_permalink":
        return (
            "POSSÍVEL VAGA RECENTE — CIDADE/UF NO POST; "
            "FALTA PERMALINK INDIVIDUAL (REVISÃO)"
        )
    if classification == "possible_date_unknown_needs_permalink":
        return (
            "POSSÍVEL VAGA — DATA NÃO COMPROVADA E SEM "
            "PERMALINK INDIVIDUAL (REVISÃO)"
        )
    if classification == "stale":
        return "POST ANTIGO — NÃO CONTAR COMO VAGA ATIVA"
    if classification == "invalid_future":
        return "DATA FUTURA INVÁLIDA — NÃO CONTAR COMO VAGA ATIVA"
    return "LOCALIDADE NÃO CONFIRMADA — NÃO CONTAR COMO VAGA MUNICIPAL"


def main() -> int:
    if not any(
        os.getenv(key, "").strip()
        for key in ("TAVILY_API_KEY", "EXA_API_KEY", "FIRECRAWL_API_KEY")
    ):
        print(
            "ERRO: configure ao menos uma chave: TAVILY_API_KEY, EXA_API_KEY ou FIRECRAWL_API_KEY.",
            file=sys.stderr,
        )
        return 2
    if os.getenv("PUBLISHING_ENABLED", "false").strip().lower() in {
        "1", "true", "yes", "on"
    }:
        print("ERRO: o piloto exige PUBLISHING_ENABLED=false.", file=sys.stderr)
        return 2

    # Este módulo não importa DB/repository nem chama qualquer persistência.
    catalog = {item.code: item for item in load_brazilian_municipalities()}
    missing = [code for code in PILOT_MUNICIPALITY_CODES if code not in catalog]
    if missing:
        print(
            f"ERRO: códigos ausentes no catálogo IBGE: {', '.join(missing)}",
            file=sys.stderr,
        )
        return 2

    # Todas as chaves disponíveis entram na cadeia de fallback. O limite é
    # independente para cada provedor; chamadas posteriores só ocorrem quando
    # o provedor anterior esgota a cota, falha ou devolve resposta vazia.
    search_engine = build_configured_search_engine(
        max_calls_per_provider=PILOT_MAX_CALLS,
    )

    total_queries = 0
    total_matches = 0
    total_current = 0
    total_date_unknown = 0
    total_stale = 0
    total_future = 0
    total_unverified = 0
    total_errors = 0
    total_group_preview_posts = 0
    total_group_preview_recent = 0
    total_group_preview_unknown = 0
    total_group_preview_stale = 0
    total_group_preview_future = 0
    total_group_preview_unverified = 0

    print("PILOTO MUNICIPAL — ROBÔ 2")
    print("MODO: SOMENTE PESQUISA E RELATÓRIO; SEM ACESSO AO BANCO")
    print("Escopo: 5 municípios, até 3 consultas por município.")
    print("Estratégia: vagas/carreiras + grupos públicos + permalink ou fontes oficiais.")
    print(
        f"Limite: até {PILOT_MAX_CALLS} chamadas por provedor "
        "(Tavily → Exa → Firecrawl)."
    )
    print(
        f"Atualidade: redes sociais até {SOCIAL_STALE_AFTER_DAYS} dias; "
        f"demais fontes até {DEFAULT_STALE_AFTER_DAYS} dias."
    )
    print("Persistência: NÃO | Extração: NÃO | Candidatos: NÃO | Publicação: DESATIVADA")
    print("")

    for code in PILOT_MUNICIPALITY_CODES:
        municipality = catalog[code]
        print(
            f"Município: {municipality.name}/{municipality.state} "
            f"(IBGE {municipality.code})"
        )
        try:
            report = search_municipality_pilot(search_engine, municipality)
            query_count = len(report.queries)
            total_queries += query_count
            total_matches += len(report.matches)
            total_group_preview_posts += len(report.group_preview_records)

            print(f"  Consultas executadas: {query_count}")
            print(f"  Resultados encontrados: {len(report.matches)}")
            print(
                "  Estratégia da terceira consulta: "
                + (
                    "localizar permalink individual de prévia elegível"
                    if report.third_query_kind == "facebook_permalink"
                    else "SINE e fontes públicas/locais"
                )
            )
            if report.selected_group_url:
                print(
                    "  Grupo selecionado após validar posts locais recentes: "
                    f"{report.selected_group_url}"
                )
            else:
                print(
                    "  Grupo selecionado para busca complementar: nenhum "
                    "(sem prévia local elegível)"
                )

            for index, match in enumerate(report.matches, start=1):
                payload = _result_payload(match.result)
                category = match.category
                stale_after_days = pilot_stale_after_days(category)
                quality = assess_discovery(
                    payload,
                    municipality_name=municipality.name,
                    state=municipality.state,
                    stale_after_days=stale_after_days,
                )
                strict_match = result_matches_municipality(
                    payload,
                    municipality.name,
                    municipality.state,
                )
                quality["strict_municipality_match"] = strict_match
                quality["stale_after_days"] = stale_after_days
                status, classification = classify_pilot_result(
                    payload,
                    quality,
                    municipality.name,
                    municipality.state,
                )

                if classification == "current":
                    total_current += 1
                elif classification == "date_unknown":
                    total_date_unknown += 1
                elif classification == "stale":
                    total_stale += 1
                elif classification == "future":
                    total_future += 1
                else:
                    total_unverified += 1

                record = {
                    "municipality": municipality.name,
                    "state": municipality.state,
                    "ibge_code": municipality.code,
                    "result_number": index,
                    "status": status,
                    "classification": classification,
                    "category": category,
                    "query": match.query,
                    "normalized_url": match.normalized_url,
                    "title": payload["title"],
                    "url": payload["url"],
                    "snippet": payload["snippet"],
                    "provider": payload["provider"],
                    "context_match": match.context_match,
                    "context_evidence": list(match.context_evidence),
                    "quality_assessment": quality,
                }
                print("  " + json.dumps(record, ensure_ascii=False))

            for index, item in enumerate(report.group_preview_records, start=1):
                preview = item["preview"]
                quality = item["quality"]
                classification = quality["classification"]
                status = _group_preview_status(quality)
                if classification == "possible_recent_needs_permalink":
                    total_group_preview_recent += 1
                elif classification == "possible_date_unknown_needs_permalink":
                    total_group_preview_unknown += 1
                elif classification == "stale":
                    total_group_preview_stale += 1
                elif classification == "invalid_future":
                    total_group_preview_future += 1
                else:
                    total_group_preview_unverified += 1

                record = {
                    "municipality": municipality.name,
                    "state": municipality.state,
                    "ibge_code": municipality.code,
                    "group_preview_number": index,
                    "status": status,
                    "classification": classification,
                    "category": "social:facebook_group_preview",
                    "author": preview.author,
                    "published_at": preview.published_at,
                    "source_group_url": item["group_url"],
                    "individual_post_url": None,
                    "title": preview.text[:180],
                    "post_text": preview.text,
                    "quality_assessment": quality,
                }
                print(
                    "  POST EXTRAÍDO DO GRUPO: "
                    + json.dumps(record, ensure_ascii=False)
                )

            if report.errors:
                total_errors += len(report.errors)
                for error in report.errors:
                    print(f"  AVISO na consulta: {error.message}")
            else:
                print("  Erros de consulta: 0")

        except (SearchQuotaExhausted, SearchProvidersUnavailable) as exc:
            # O fallback só chega aqui quando nenhum provedor restante
            # conseguiu atender. Interrompemos a execução inteira para não
            # marcar municípios seguintes como falhas comuns.
            total_errors += 1
            print(
                "  PILOTO INTERROMPIDO: todos os provedores disponíveis "
                f"falharam ou atingiram limite/cota. {exc}",
                file=sys.stderr,
            )
            break

        except Exception as exc:
            total_errors += 1
            print(f"  ERRO no município: {type(exc).__name__}: {exc}")

        print("")

    print("RESUMO DO PILOTO")
    print(
        f"Municípios previstos: {len(PILOT_MUNICIPALITY_CODES)} "
        "(Norte, Nordeste, Centro-Oeste, Sudeste e Sul)"
    )
    print(f"Consultas executadas: {total_queries}")
    print("Uso por provedor: " + json.dumps(
        search_engine.provider_usage,
        ensure_ascii=False,
        sort_keys=True,
    ))
    print(f"Resultados encontrados: {total_matches}")
    print(f"Pré-vagas extraídas de grupos públicos: {total_group_preview_posts}")
    print(
        "Pré-vagas recentes com cidade/UF consistentes, sem permalink: "
        f"{total_group_preview_recent}"
    )
    print(
        "Pré-vagas com data não comprovada, sem permalink: "
        f"{total_group_preview_unknown}"
    )
    print(f"Posts extraídos com data antiga: {total_group_preview_stale}")
    print(f"Posts extraídos com data futura inválida: {total_group_preview_future}")
    print(f"Posts sem confirmação estrita de localidade: {total_group_preview_unverified}")
    print(f"Vagas municipais recentes confirmadas por permalink: {total_current}")
    print(f"Vagas municipais com data não comprovada: {total_date_unknown}")
    print(f"Vagas municipais com data antiga: {total_stale}")
    print(f"Vagas municipais com data futura inválida: {total_future}")
    print(f"Resultados sem confirmação municipal estrita: {total_unverified}")
    print(f"Erros/avisos: {total_errors}")
    print("Banco de dados consultado ou alterado: NÃO")
    print("Descobertas persistidas: NÃO")
    print("Fila de extração alterada: NÃO")
    print("Candidatos criados: NÃO")
    print("Publicação: DESATIVADA")
    return 1 if total_errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
