"""
Piloto controlado de descoberta municipal do Busca Vagas — Robô 2.

Executa cinco municípios, um por grande região do Brasil, com duas consultas
por município (pesquisa geral e Facebook público indexado), até 3 resultados
por consulta. Salva descobertas brutas no banco; não enfileira extração,
não cria candidatos e não publica vagas.
"""

import os
import sys
from collections import Counter

from app.national_discovery import (
    NationalDiscoveryCoordinator,
    load_brazilian_municipalities,
)
from app.repository import init_db, save_discovery_result
from app.search_engine import SearchEngine, TavilySearchProvider


PILOT_MUNICIPALITY_CODES = (
    "1200401",  # Rio Branco/AC — Norte
    "2611606",  # Recife/PE — Nordeste
    "5300108",  # Brasília/DF — Centro-Oeste
    "3550308",  # São Paulo/SP — Sudeste
    "4305108",  # Caxias do Sul/RS — Sul
)
RESULTS_PER_QUERY = 3


def main() -> int:
    if not os.getenv("DATABASE_URL", "").strip():
        print("ERRO: DATABASE_URL não configurada.", file=sys.stderr)
        return 2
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

    init_db()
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
    total_saved_or_updated = 0
    total_errors = 0

    print("PILOTO MUNICIPAL — ROBÔ 2")
    print("Escopo: 5 municípios (um por região); 2 consultas por município; limite 3 resultados.")
    print("Persistência: descobertas brutas no banco; sem extração ou publicação.")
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
            total_queries += len(report.queries)
            total_matches += len(report.matches)

            category_counts = Counter()
            saved_count = 0
            for match in report.matches:
                save_discovery_result(
                    municipality_code=municipality.code,
                    municipality_name=municipality.name,
                    state=municipality.state,
                    category=match.category,
                    query=match.query,
                    normalized_url=match.normalized_url,
                    result=match.result,
                )
                saved_count += 1
                category_counts[match.category] += 1

            total_saved_or_updated += saved_count
            print(f"  Consultas executadas: {len(report.queries)}")
            print(f"  Resultados encontrados: {len(report.matches)}")
            print(f"  Descobertas salvas/atualizadas: {saved_count}")
            for category, count in sorted(category_counts.items()):
                print(f"  Categoria {category}: {count}")

            if report.errors:
                total_errors += len(report.errors)
                for error in report.errors:
                    print(f"  AVISO na consulta: {error.message}")
            else:
                print("  Erros de consulta: 0")

        except Exception as exc:
            total_errors += 1
            print(f"  ERRO no município: {type(exc).__name__}: {exc}")

        print("")

    print("RESUMO DO PILOTO")
    print(f"Municípios previstos: {len(PILOT_MUNICIPALITY_CODES)} (Norte, Nordeste, Centro-Oeste, Sudeste e Sul)")
    print(f"Consultas executadas: {total_queries} (máximo previsto: 6)")
    print(f"Resultados encontrados: {total_matches}")
    print(f"Descobertas salvas/atualizadas: {total_saved_or_updated}")
    print(f"Erros/avisos: {total_errors}")
    print("Extração automática: NÃO executada")
    print("Publicação: DESATIVADA")

    return 1 if total_errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
