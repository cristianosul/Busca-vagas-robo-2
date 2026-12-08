"""Piloto controlado de descoberta municipal do Busca Vagas — Robô 2.

Executa cinco municípios, um por grande região do Brasil, com até
3 consultas por município e até 3 resultados por consulta. Executa no máximo
uma consulta complementar por município para localizar permalinks individuais
em grupos públicos do Facebook.

MODO SOMENTE LEITURA:
- consulta o Tavily;
- avalia vaga, município, UF e data;
- imprime resultados para revisão humana;
- NÃO conecta ao banco;
- NÃO grava descobertas;
- NÃO enfileira extração;
- NÃO cria candidatos;
- NÃO publica vagas.
"""

import json
import os
import re
import sys

from app.discovery_quality import (
    assess_discovery,
    plain,
    result_matches_municipality,
)
from app.facebook_group_previews import (
    assess_facebook_group_post_preview,
    extract_facebook_group_post_previews,
)
from app.national_discovery import (
    NationalDiscoveryCoordinator,
    load_brazilian_municipalities,
)
from app.search_engine import SearchEngine, TavilySearchProvider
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
MAX_COMPLEMENTARY_GROUP_QUERIES = 1
SOCIAL_STALE_AFTER_DAYS = 14
DEFAULT_STALE_AFTER_DAYS = 45


def pilot_stale_after_days(category):
    """Retorna a janela de atualidade conforme a categoria da descoberta."""
    if (
        isinstance(category, str)
        and category.strip().lower().startswith("social:")
    ):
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


def classify_pilot_result(result, quality, municipality_name, state):
    """Classifica o resultado sem confundir localização com atualidade."""
    location_confirmed = result_matches_municipality(
        result,
        municipality_name,
        state,
    )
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


def collect_group_post_previews(matches, municipality_name, state):
    """Extrai e avalia separadamente posts visíveis nos snippets dos grupos."""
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


def select_relevant_group_urls(matches, municipality_name, state):
    """Escolhe um único grupo com maior evidência útil para busca contextual."""
    candidates = []
    seen = set()
    city = plain(municipality_name)
    state_pattern = re.compile(
        rf"(?<![A-Z]){re.escape(state.upper())}(?![A-Z])",
        re.IGNORECASE,
    )

    for position, match in enumerate(matches):
        if _value(match, "category") != "social:facebook":
            continue
        result = _value(match, "result", {})
        group_url = _value(result, "url")
        if facebook_group_identifier(group_url) is None or group_url in seen:
            continue
        seen.add(group_url)

        group_text = " ".join((
            str(_value(result, "title") or ""),
            str(_value(result, "snippet") or ""),
        ))
        normalized_group_text = plain(group_text)
        city_mentioned = bool(city and re.search(
            rf"\b{re.escape(city)}\b", normalized_group_text
        ))
        state_mentioned = bool(state_pattern.search(group_text))

        previews = extract_facebook_group_post_previews(result)
        assessed = [
            assess_facebook_group_post_preview(
                preview,
                municipality_name=municipality_name,
                state=state,
                stale_after_days=SOCIAL_STALE_AFTER_DAYS,
            )
            for preview in previews
        ]
        recent_local = sum(
            item["vacancy_signals"]
            and item["location_status"] == "consistent"
            and item["date_status"] == "recent"
            for item in assessed
        )
        local_candidates = sum(
            item["vacancy_signals"]
            and item["location_status"] == "consistent"
            for item in assessed
        )
        vacancy_previews = sum(item["vacancy_signals"] for item in assessed)
        job_language = any(term in normalized_group_text for term in (
            "vaga", "vagas", "emprego", "contratando", "oportunidade",
        ))
        score = (
            recent_local,
            local_candidates,
            vacancy_previews,
            int(city_mentioned and state_mentioned),
            int(city_mentioned),
            int(job_language),
            -position,
        )
        candidates.append((score, group_url))

    if not candidates:
        return []
    candidates.sort(key=lambda item: item[0], reverse=True)
    return [candidates[0][1]]


def select_group_post_context(group_preview_records, group_url):
    """Retorna autor/texto de uma prévia elegível, sem transportar a data.

    A prévia serve apenas para localizar o permalink. Sua data e sua
    localidade não são usadas como evidência do conteúdo encontrado depois.
    Só são elegíveis posts com sinais de vaga, cidade/UF consistentes e data
    recente ou não comprovada. Posts antigos/futuros não orientam a busca.
    """
    eligible = []
    for item in group_preview_records:
        if item.get("group_url") != group_url:
            continue
        quality = item.get("quality") or {}
        if not quality.get("vacancy_signals"):
            continue
        if quality.get("location_status") != "consistent":
            continue
        if quality.get("date_status") not in {"recent", "unknown"}:
            continue
        preview = item.get("preview")
        if preview is None:
            continue
        eligible.append((
            0 if quality.get("date_status") == "recent" else 1,
            preview,
        ))

    if not eligible:
        return None
    eligible.sort(key=lambda pair: pair[0])
    preview = eligible[0][1]
    # Intencionalmente não inclui published_at nem qualquer campo de data.
    return {
        "author": preview.author,
        "text": preview.text,
    }


def complementary_group_query_limit(group_preview_records, group_url, post_context):
    """Evita busca genérica quando existe prévia mas nenhuma é elegível.

    Se o grupo não trouxe prévia de vaga, a consulta genérica pode descobrir
    outros posts. Se trouxe prévia(s), exige contexto elegível para relacionar
    um permalink a elas; sem contexto, a consulta complementar é desativada.
    """
    has_vacancy_preview = any(
        item.get("group_url") == group_url
        and (item.get("quality") or {}).get("vacancy_signals")
        for item in group_preview_records
    )
    if has_vacancy_preview and post_context is None:
        return 0
    return MAX_COMPLEMENTARY_GROUP_QUERIES


def _group_preview_status(quality):
    """Texto de status que deixa explícita a falta de permalink individual."""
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
    if not os.getenv("TAVILY_API_KEY", "").strip():
        print("ERRO: TAVILY_API_KEY não configurada.", file=sys.stderr)
        return 2
    if os.getenv("PUBLISHING_ENABLED", "false").strip().lower() in {
        "1", "true", "yes", "on"
    }:
        print("ERRO: o piloto exige PUBLISHING_ENABLED=false.", file=sys.stderr)
        return 2

    # Este script não importa nem chama init_db, save_discovery_result
    # ou qualquer rotina de persistência.
    catalog = {item.code: item for item in load_brazilian_municipalities()}
    missing = [code for code in PILOT_MUNICIPALITY_CODES if code not in catalog]
    if missing:
        print(
            f"ERRO: códigos ausentes no catálogo IBGE: {', '.join(missing)}",
            file=sys.stderr,
        )
        return 2

    coordinator = NationalDiscoveryCoordinator(
        SearchEngine([TavilySearchProvider()])
    )
    total_queries = 0
    total_matches = 0
    total_current = 0
    total_date_unknown = 0
    total_stale = 0
    total_future = 0
    total_unverified = 0
    total_errors = 0
    total_social_posts = 0
    total_group_preview_posts = 0
    total_group_preview_recent = 0
    total_group_preview_unknown = 0
    total_group_preview_stale = 0
    total_group_preview_future = 0
    total_group_preview_unverified = 0

    print("PILOTO MUNICIPAL — ROBÔ 2")
    print("MODO: SOMENTE PESQUISA E RELATÓRIO; SEM ACESSO AO BANCO")
    print(
        "Escopo: 5 municípios (um por região); "
        "até 3 consultas por município; até 3 resultados por consulta."
    )
    print(
        "Busca complementar: no máximo 1 consulta direcionada "
        "ao grupo público mais relevante por município."
    )
    print("Limite total: até 15 consultas.")
    print(
        f"Atualidade: redes sociais até {SOCIAL_STALE_AFTER_DAYS} dias; "
        f"demais fontes até {DEFAULT_STALE_AFTER_DAYS} dias."
    )
    print("Posts extraídos de prévias de grupos: revisão separada; sem permalink inventado.")
    print("Persistência: NÃO")
    print("Extração automática: NÃO")
    print("Criação de candidatos: NÃO")
    print("Publicação: DESATIVADA")
    print("")

    for code in PILOT_MUNICIPALITY_CODES:
        municipality = catalog[code]
        print(
            f"Município: {municipality.name}/{municipality.state} "
            f"(IBGE {municipality.code})"
        )
        try:
            report = coordinator.search_municipality(
                municipality,
                limit_per_query=RESULTS_PER_QUERY,
            )
            group_preview_records = collect_group_post_previews(
                report.matches,
                municipality.name,
                municipality.state,
            )
            group_urls = select_relevant_group_urls(
                report.matches,
                municipality.name,
                municipality.state,
            )
            post_context = (
                select_group_post_context(group_preview_records, group_urls[0])
                if group_urls else None
            )
            complementary_query_limit = (
                complementary_group_query_limit(
                    group_preview_records,
                    group_urls[0] if group_urls else None,
                    post_context,
                )
                if group_urls else MAX_COMPLEMENTARY_GROUP_QUERIES
            )
            social_report = search_facebook_group_posts(
                coordinator.search_engine,
                group_urls,
                municipality.name,
                municipality.state,
                limit=RESULTS_PER_QUERY,
                max_group_queries=complementary_query_limit,
                post_context=post_context,
            )

            pilot_matches = list(report.matches)
            pilot_matches.extend(social_report.matches)
            query_count = len(report.queries) + len(social_report.queries)
            total_queries += query_count
            total_matches += len(pilot_matches)
            total_social_posts += len(social_report.matches)
            total_group_preview_posts += len(group_preview_records)

            print(f"  Consultas executadas: {query_count}")
            print(f"  Resultados encontrados: {len(pilot_matches)}")
            print(
                "  Permalinks individuais encontrados na busca "
                f"complementar: {len(social_report.matches)}"
            )
            print(
                "  Posts de vagas separados das prévias de grupos "
                f"(sem permalink individual): {len(group_preview_records)}"
            )
            if group_urls:
                print(f"  Grupo selecionado para busca de permalinks: {group_urls[0]}")
                print(
                    "  Contexto de prévia usado na busca: "
                    + ("SIM (autor/termos; data não transportada)" if post_context else "NÃO")
                )
            else:
                print("  Grupo selecionado para busca de permalinks: nenhum")

            for index, match in enumerate(pilot_matches, start=1):
                result = _value(match, "result", {})
                payload = _result_payload(result)
                category = _value(match, "category")
                stale_after_days = pilot_stale_after_days(category)
                quality = assess_discovery(
                    payload,
                    municipality_name=municipality.name,
                    state=municipality.state,
                    stale_after_days=stale_after_days,
                )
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
                    "query": _value(match, "query"),
                    "normalized_url": _value(match, "normalized_url"),
                    "title": payload["title"],
                    "url": payload["url"],
                    "snippet": payload["snippet"],
                    "provider": payload["provider"],
                    "quality_assessment": quality,
                }
                if category == "social:facebook_post":
                    record["context_match"] = _value(match, "context_match", None)
                    record["context_evidence"] = list(
                        _value(match, "context_evidence", ()) or ()
                    )
                print("  " + json.dumps(record, ensure_ascii=False))

            # Cada post extraído do snippet recebe avaliação própria. A URL
            # abaixo é sempre a do grupo; individual_post_url fica nula.
            for index, item in enumerate(group_preview_records, start=1):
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
                print("  POST EXTRAÍDO DO GRUPO: " + json.dumps(
                    record, ensure_ascii=False
                ))

            all_errors = tuple(report.errors) + tuple(social_report.errors)
            if all_errors:
                total_errors += len(all_errors)
                for error in all_errors:
                    print(f"  AVISO na consulta: {error.message}")
            else:
                print("  Erros de consulta: 0")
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
    print(f"Resultados encontrados: {total_matches}")
    print(
        "Permalinks individuais encontrados na busca complementar: "
        f"{total_social_posts}"
    )
    print(
        "Posts com sinais de vaga extraídos separadamente das prévias de grupos: "
        f"{total_group_preview_posts}"
    )
    print(
        "Pré-vagas recentes com cidade/UF consistentes, mas sem permalink individual: "
        f"{total_group_preview_recent}"
    )
    print(
        "Pré-vagas com data não comprovada e sem permalink individual: "
        f"{total_group_preview_unknown}"
    )
    print(f"Posts extraídos com data antiga: {total_group_preview_stale}")
    print(f"Posts extraídos com data futura inválida: {total_group_preview_future}")
    print(f"Posts extraídos sem confirmação estrita de localidade: {total_group_preview_unverified}")
    print(f"Vagas municipais com data recente confirmada por permalink: {total_current}")
    print(f"Vagas municipais com data não comprovada por permalink: {total_date_unknown}")
    print(f"Vagas municipais com data antiga por permalink: {total_stale}")
    print(f"Vagas municipais com data futura inválida por permalink: {total_future}")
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
