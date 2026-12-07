
"""
Piloto controlado de descoberta municipal do Busca Vagas — Robô 2.

Executa cinco municípios, um por grande região do Brasil, com até
3 consultas por município e até 3 resultados por consulta.

Também executa no máximo uma consulta complementar por município
para localizar publicações individuais dentro de grupos do Facebook.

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
import sys

from app.discovery_quality import (
    assess_discovery,
    result_matches_municipality,
)
from app.national_discovery import (
    NationalDiscoveryCoordinator,
    load_brazilian_municipalities,
)
from app.search_engine import SearchEngine, TavilySearchProvider
from app.social_discovery import search_facebook_group_posts


PILOT_MUNICIPALITY_CODES = (
    "1200401",  # Rio Branco/AC — Norte
    "2611606",  # Recife/PE — Nordeste
    "5300108",  # Brasília/DF — Centro-Oeste
    "3550308",  # São Paulo/SP — Sudeste
    "4305108",  # Caxias do Sul/RS — Sul
)

RESULTS_PER_QUERY = 3
MAX_COMPLEMENTARY_GROUP_QUERIES = 1

# Publicações em redes sociais envelhecem mais rapidamente.
# Mantemos uma janela menor para não contar anúncios antigos como atuais.
SOCIAL_STALE_AFTER_DAYS = 14

# Para as demais fontes, preservamos a janela já utilizada pelo projeto.
DEFAULT_STALE_AFTER_DAYS = 45


def pilot_stale_after_days(category):
    """
    Retorna a janela de atualidade conforme a categoria da descoberta.

    Redes sociais: 14 dias.
    Demais fontes: 45 dias.
    """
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


def classify_pilot_result(
    result,
    quality,
    municipality_name,
    state,
):
    """
    Classifica o resultado sem confundir localização com atualidade.

    A confirmação municipal exige:
    - vaga individual;
    - município e UF confirmados no próprio resultado.

    A confirmação de oportunidade atual exige também data recente.
    """
    location_confirmed = result_matches_municipality(
        result,
        municipality_name,
        state,
    )

    if not location_confirmed:
        return (
            "NÃO CONFIRMADA COMO VAGA MUNICIPAL",
            "unverified",
        )

    date_status = quality.get("date_status")

    if date_status == "recent":
        return (
            "MUNICIPAL CONFIRMADA — VAGA RECENTE (REVISÃO)",
            "current",
        )

    if date_status == "unknown":
        return (
            "MUNICÍPIO E VAGA IDENTIFICADOS — DATA NÃO COMPROVADA (REVISÃO)",
            "date_unknown",
        )

    if date_status == "stale":
        return (
            "VAGA MUNICIPAL COM DATA ANTIGA — NÃO CONTAR COMO ATIVA",
            "stale",
        )

    if date_status == "invalid_future":
        return (
            "DATA FUTURA INVÁLIDA — NÃO CONFIRMADA COMO ATUAL",
            "future",
        )

    return (
        "MUNICÍPIO E VAGA IDENTIFICADOS — DATA NÃO COMPROVADA (REVISÃO)",
        "date_unknown",
    )


def main() -> int:
    if not os.getenv("TAVILY_API_KEY", "").strip():
        print("ERRO: TAVILY_API_KEY não configurada.", file=sys.stderr)
        return 2

    if os.getenv("PUBLISHING_ENABLED", "false").strip().lower() in {
        "1", "true", "yes", "on"
    }:
        print(
            "ERRO: o piloto exige PUBLISHING_ENABLED=false.",
            file=sys.stderr,
        )
        return 2

    # Este script não importa nem chama init_db,
    # save_discovery_result ou qualquer rotina de persistência.
    catalog = {
        item.code: item for item in load_brazilian_municipalities()
    }

    missing = [
        code for code in PILOT_MUNICIPALITY_CODES if code not in catalog
    ]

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

    print("PILOTO MUNICIPAL — ROBÔ 2")
    print("MODO: SOMENTE PESQUISA E RELATÓRIO; SEM ACESSO AO BANCO")
    print(
        "Escopo: 5 municípios (um por região); "
        "até 3 consultas por município; até 3 resultados por consulta."
    )
    print(
        "Busca complementar: no máximo 1 consulta direcionada "
        "a grupo do Facebook por município."
    )
    print("Limite total: até 15 consultas.")
    print(
        f"Atualidade: redes sociais até {SOCIAL_STALE_AFTER_DAYS} dias; "
        f"demais fontes até {DEFAULT_STALE_AFTER_DAYS} dias."
    )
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

            # Páginas de grupos são apenas pistas.
            # A busca complementar procura URLs de publicações individuais.
            group_urls = [
                _value(_value(match, "result", {}), "url")
                for match in report.matches
                if _value(match, "category") == "social:facebook"
            ]

            social_report = search_facebook_group_posts(
                coordinator.search_engine,
                group_urls,
                municipality.name,
                municipality.state,
                limit=RESULTS_PER_QUERY,
                max_group_queries=MAX_COMPLEMENTARY_GROUP_QUERIES,
            )

            pilot_matches = list(report.matches)
            pilot_matches.extend(social_report.matches)

            query_count = (
                len(report.queries) + len(social_report.queries)
            )

            total_queries += query_count
            total_matches += len(pilot_matches)
            total_social_posts += len(social_report.matches)

            print(f"  Consultas executadas: {query_count}")
            print(f"  Resultados encontrados: {len(pilot_matches)}")
            print(
                "  Publicações individuais encontradas na busca "
                f"complementar: {len(social_report.matches)}"
            )

            for index, match in enumerate(pilot_matches, start=1):
                result = _value(match, "result", {})
                payload = _result_payload(result)
                category = _value(match, "category")

                # A janela de atualidade é escolhida pela categoria.
                stale_after_days = pilot_stale_after_days(category)

                quality = assess_discovery(
                    payload,
                    municipality_name=municipality.name,
                    state=municipality.state,
                    stale_after_days=stale_after_days,
                )

                # Registra a regra aplicada para facilitar auditoria.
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

                print("  " + json.dumps(record, ensure_ascii=False))

            # Soma os erros das consultas normais e complementares.
            all_errors = (
                tuple(report.errors) + tuple(social_report.errors)
            )

            if all_errors:
                total_errors += len(all_errors)

                for error in all_errors:
                    print(f"  AVISO na consulta: {error.message}")
            else:
                print("  Erros de consulta: 0")

        except Exception as exc:
            total_errors += 1
            print(
                f"  ERRO no município: {type(exc).__name__}: {exc}"
            )

        print("")

    print("RESUMO DO PILOTO")
    print(
        f"Municípios previstos: {len(PILOT_MUNICIPALITY_CODES)} "
        "(Norte, Nordeste, Centro-Oeste, Sudeste e Sul)"
    )
    print(f"Consultas executadas: {total_queries}")
    print(f"Resultados encontrados: {total_matches}")
    print(
        "Publicações individuais encontradas na busca complementar: "
        f"{total_social_posts}"
    )
    print(
        "Vagas municipais com data recente confirmada: "
        f"{total_current}"
    )
    print(
        "Vagas municipais com data não comprovada: "
        f"{total_date_unknown}"
    )
    print(
        "Vagas municipais com data antiga: "
        f"{total_stale}"
    )
    print(
        "Vagas municipais com data futura inválida: "
        f"{total_future}"
    )
    print(
        "Resultados sem confirmação municipal estrita: "
        f"{total_unverified}"
    )
    print(f"Erros/avisos: {total_errors}")
    print("Banco de dados consultado ou alterado: NÃO")
    print("Descobertas persistidas: NÃO")
    print("Fila de extração alterada: NÃO")
    print("Candidatos criados: NÃO")
    print("Publicação: DESATIVADA")

    return 1 if total_errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
