"""
Orquestrador nacional limitado do Busca Vagas — Robô 2.

Comandos:
  python -m app.national_collection --register-all
  python -m app.national_collection --run-next --max-municipalities 5 --max-queries 10

O registro completo do catálogo é uma operação explícita e separada.
O comando run-next registra somente o lote necessário para continuar a fila.
A coleta tem teto de chamadas Tavily por execução e não ativa extração/publicação.
"""

import argparse
import logging
import os

from app.municipality_scheduler import (
    get_batch_progress,
    init_municipality_scheduler,
    recover_interrupted_municipalities,
    register_municipality_batch,
)
from app.national_discovery import (
    MAX_MUNICIPALITIES_PER_BATCH,
    NationalDiscoveryCoordinator,
    load_brazilian_municipalities,
    municipality_batch_count,
)
from app.repository import init_db
from app.municipality_worker import (
    DEFAULT_STALE_AFTER_SECONDS,
    run_worker,
)
from app.search_engine import SearchEngine, TavilySearchProvider

MAX_RUN_MUNICIPALITIES = 20
DEFAULT_RUN_MUNICIPALITIES = 5
DEFAULT_RESULTS_PER_QUERY = 3
MAX_MUNICIPALITY_SEARCH_QUERIES = 2
DEFAULT_MAX_QUERIES = 10
MAX_RUN_QUERIES = MAX_RUN_MUNICIPALITIES * MAX_MUNICIPALITY_SEARCH_QUERIES


def register_all_municipalities() -> dict:
    """Registra os 5.571 municípios em lotes idempotentes de até 60."""
    municipalities = load_brazilian_municipalities()
    total_batches = municipality_batch_count()
    inserted_or_existing = 0

    for batch_index in range(total_batches):
        start = batch_index * MAX_MUNICIPALITIES_PER_BATCH
        end = start + MAX_MUNICIPALITIES_PER_BATCH
        batch = municipalities[start:end]
        progress = register_municipality_batch(batch_index, batch)
        inserted_or_existing += progress["total"]

    return {
        "municipalities_in_catalog": len(municipalities),
        "batches": total_batches,
        "registered_rows_across_batches": inserted_or_existing,
    }


def _validate_run_limits(max_municipalities: int, max_queries: int) -> None:
    if (
        isinstance(max_municipalities, bool)
        or not isinstance(max_municipalities, int)
        or not 1 <= max_municipalities <= MAX_RUN_MUNICIPALITIES
    ):
        raise ValueError(
            f"max_municipalities deve ficar entre 1 e {MAX_RUN_MUNICIPALITIES}."
        )

    if (
        isinstance(max_queries, bool)
        or not isinstance(max_queries, int)
        or max_queries < MAX_MUNICIPALITY_SEARCH_QUERIES
        or max_queries > MAX_RUN_QUERIES
        or max_queries % MAX_MUNICIPALITY_SEARCH_QUERIES != 0
    ):
        raise ValueError(
            "max_queries deve ser um número par entre "
            f"{MAX_MUNICIPALITY_SEARCH_QUERIES} e {MAX_RUN_QUERIES}."
        )


def _municipality_batch(municipalities, batch_index: int):
    start = batch_index * MAX_MUNICIPALITIES_PER_BATCH
    end = start + MAX_MUNICIPALITIES_PER_BATCH
    return municipalities[start:end]


def run_next_batch(
    *,
    max_municipalities: int = DEFAULT_RUN_MUNICIPALITIES,
    max_queries: int = DEFAULT_MAX_QUERIES,
    limit_per_query: int = DEFAULT_RESULTS_PER_QUERY,
) -> dict:
    """Pesquisa o primeiro lote disponível, registrando-o sob demanda.

    Nunca chama register_all_municipalities(). Em um banco vazio, somente o
    primeiro lote de até 60 municípios é registrado; os lotes seguintes só
    entram no scheduler quando os anteriores estiverem concluídos/encerrados.
    """
    _validate_run_limits(max_municipalities, max_queries)
    if (
        isinstance(limit_per_query, bool)
        or not isinstance(limit_per_query, int)
        or not 1 <= limit_per_query <= 10
    ):
        raise ValueError("limit_per_query deve ficar entre 1 e 10.")

    municipalities = load_brazilian_municipalities()
    total_batches = municipality_batch_count()
    registration = {
        "municipalities_in_catalog": len(municipalities),
        "batches_in_catalog": total_batches,
        "batches_registered_this_run": 0,
        "municipalities_registered_this_run": 0,
    }

    selected_batch = None
    blocked_batch = None

    for batch_index in range(total_batches):
        batch = _municipality_batch(municipalities, batch_index)
        progress = get_batch_progress(batch_index)

        # Corrige registros parciais sem tocar nos demais lotes. A operação é
        # idempotente e não altera status/lote de códigos já cadastrados.
        if progress["total"] < len(batch):
            before = progress["total"]
            progress = register_municipality_batch(batch_index, batch)
            added = max(0, progress["total"] - before)
            if added:
                registration["batches_registered_this_run"] += 1
                registration["municipalities_registered_this_run"] += added

        recover_interrupted_municipalities(
            batch_index=batch_index,
            stale_after_seconds=DEFAULT_STALE_AFTER_SECONDS,
        )
        progress = get_batch_progress(batch_index)

        if progress["pending"] > 0:
            selected_batch = batch_index
            break

        # Não ultrapassa um lote que ainda possui reservas ativas. Isso evita
        # que uma segunda execução avance a fila em paralelo por acidente.
        if progress["running"] > 0:
            blocked_batch = batch_index
            break

    if blocked_batch is not None:
        return {
            "status": "batch_in_progress",
            "registration": registration,
            "batch_index": blocked_batch,
            "worker": None,
            "query_budget": 0,
            "query_budget_note": "Nenhuma consulta foi iniciada; há reservas ativas no lote.",
        }

    if selected_batch is None:
        return {
            "status": "no_pending_municipalities",
            "registration": registration,
            "batch_index": None,
            "worker": None,
            "query_budget": 0,
        }

    # A descoberta municipal atual emite exatamente duas consultas por
    # tentativa: geral e social:facebook. A quantidade de tentativas também
    # fica limitada pelo orçamento, e o provedor impõe um teto HTTP absoluto.
    allowed_attempts = min(
        max_municipalities,
        max_queries // MAX_MUNICIPALITY_SEARCH_QUERIES,
    )
    applied_query_budget = allowed_attempts * MAX_MUNICIPALITY_SEARCH_QUERIES
    tavily_provider = TavilySearchProvider(max_calls=applied_query_budget)
    coordinator = NationalDiscoveryCoordinator(SearchEngine([tavily_provider]))

    worker_stats = run_worker(
        coordinator,
        batch_index=selected_batch,
        max_municipalities=allowed_attempts,
        limit_per_query=limit_per_query,
    )
    worker_stats["query_budget"] = applied_query_budget
    worker_stats["queries_attempted"] = tavily_provider.calls_made
    worker_stats["queries_remaining"] = max(
        0,
        applied_query_budget - tavily_provider.calls_made,
    )
    worker_stats["municipality_attempts_limit"] = allowed_attempts

    return {
        "status": "completed_with_errors" if worker_stats["failed"] else "completed",
        "registration": registration,
        "batch_index": selected_batch,
        "batch_progress": get_batch_progress(selected_batch),
        "query_budget": applied_query_budget,
        "worker": worker_stats,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Registro nacional e coleta municipal limitada do Robô 2."
    )
    operation = parser.add_mutually_exclusive_group(required=True)
    operation.add_argument(
        "--register-all",
        action="store_true",
        help="Registra explicitamente o catálogo completo; não pesquisa na web.",
    )
    operation.add_argument(
        "--run-next",
        action="store_true",
        help="Pesquisa o primeiro lote pendente e registra lotes sob demanda.",
    )
    parser.add_argument(
        "--max-municipalities",
        type=int,
        default=DEFAULT_RUN_MUNICIPALITIES,
        help="Máximo de tentativas municipais nesta execução (1 a 20).",
    )
    parser.add_argument(
        "--max-queries",
        type=int,
        default=DEFAULT_MAX_QUERIES,
        help="Teto de chamadas Tavily nesta execução (2 a 40, número par).",
    )
    parser.add_argument(
        "--limit-per-query",
        type=int,
        default=DEFAULT_RESULTS_PER_QUERY,
        help="Máximo de resultados por consulta (1 a 10).",
    )
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    if os.getenv("PUBLISHING_ENABLED", "false").strip().lower() in {
        "1", "true", "yes", "on"
    }:
        parser.error("PUBLISHING_ENABLED deve permanecer false.")

    # Valida limites e credenciais antes de abrir a conexão com o banco.
    # Assim, uma configuração inválida não inicializa tabelas no Neon.
    if args.run_next:
        try:
            _validate_run_limits(args.max_municipalities, args.max_queries)
        except ValueError as exc:
            parser.error(str(exc))
        if not 1 <= args.limit_per_query <= 10:
            parser.error("limit-per-query deve ficar entre 1 e 10.")
        if not os.getenv("TAVILY_API_KEY", "").strip():
            parser.error("TAVILY_API_KEY não configurada.")

    if not os.getenv("DATABASE_URL", "").strip():
        parser.error("DATABASE_URL não configurada; operação exige o banco do Robô 2.")

    init_db()
    init_municipality_scheduler()

    if args.register_all:
        print("REGISTRO NACIONAL — SEM CHAMADAS AO TAVILY")
        print(register_all_municipalities())
        return 0

    try:
        result = run_next_batch(
            max_municipalities=args.max_municipalities,
            max_queries=args.max_queries,
            limit_per_query=args.limit_per_query,
        )
    except ValueError as exc:
        parser.error(str(exc))

    print("EXECUÇÃO NACIONAL LIMITADA")
    print(result)
    return 1 if result["status"] == "completed_with_errors" else 0


if __name__ == "__main__":
    raise SystemExit(main())
