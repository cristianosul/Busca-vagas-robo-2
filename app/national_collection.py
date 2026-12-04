"""
Orquestrador nacional limitado do Busca Vagas — Robô 2.

Comandos:
  python -m app.national_collection --register-all
  python -m app.national_collection --run-next --max-municipalities 5

O registro do catálogo não faz chamadas ao Tavily. A coleta usa o scheduler
existente, persiste descobertas brutas e mantém extração/publicação desligadas.
"""

import argparse
import logging
import os
import sys

from app.municipality_scheduler import (
    get_batch_progress,
    init_municipality_scheduler,
    recover_interrupted_municipalities,
    register_municipality_batch,
)
from app.national_discovery import (
    MAX_MUNICIPALITIES_PER_BATCH,
    load_brazilian_municipalities,
    municipality_batch_count,
)
from app.repository import init_db
from app.municipality_worker import (
    DEFAULT_STALE_AFTER_SECONDS,
    build_default_coordinator,
    run_worker,
)

MAX_RUN_MUNICIPALITIES = 20
DEFAULT_RUN_MUNICIPALITIES = 5
DEFAULT_RESULTS_PER_QUERY = 3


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


def run_next_batch(
    *,
    max_municipalities: int = DEFAULT_RUN_MUNICIPALITIES,
    limit_per_query: int = DEFAULT_RESULTS_PER_QUERY,
) -> dict:
    """Executa somente o primeiro lote com municípios pendentes."""
    if not 1 <= max_municipalities <= MAX_RUN_MUNICIPALITIES:
        raise ValueError(
            f"max_municipalities deve ficar entre 1 e {MAX_RUN_MUNICIPALITIES}."
        )
    if not 1 <= limit_per_query <= 10:
        raise ValueError("limit_per_query deve ficar entre 1 e 10.")

    registration = register_all_municipalities()
    total_batches = registration["batches"]

    # Recupera somente reservas antigas; uma execução ativa não é tomada.
    for batch_index in range(total_batches):
        recover_interrupted_municipalities(
            batch_index=batch_index,
            stale_after_seconds=DEFAULT_STALE_AFTER_SECONDS,
        )

    selected_batch = None
    for batch_index in range(total_batches):
        progress = get_batch_progress(batch_index)
        if progress["pending"] > 0:
            selected_batch = batch_index
            break

    if selected_batch is None:
        return {
            "status": "no_pending_municipalities",
            "registration": registration,
            "batch_index": None,
            "worker": None,
        }

    worker_stats = run_worker(
        build_default_coordinator(),
        batch_index=selected_batch,
        max_municipalities=max_municipalities,
        limit_per_query=limit_per_query,
    )
    return {
        "status": "completed_with_errors" if worker_stats["failed"] else "completed",
        "registration": registration,
        "batch_index": selected_batch,
        "batch_progress": get_batch_progress(selected_batch),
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
        help="Registra o catálogo completo no scheduler; não pesquisa na web.",
    )
    operation.add_argument(
        "--run-next",
        action="store_true",
        help="Executa municípios pendentes do primeiro lote disponível.",
    )
    parser.add_argument(
        "--max-municipalities",
        type=int,
        default=DEFAULT_RUN_MUNICIPALITIES,
        help="Máximo de municípios por execução (1 a 20).",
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

    if not os.getenv("DATABASE_URL", "").strip():
        parser.error("DATABASE_URL não configurada; use o Neon do Robô 2.")

    init_db()
    init_municipality_scheduler()

    if args.register_all:
        print("REGISTRO NACIONAL — SEM CHAMADAS AO TAVILY")
        print(register_all_municipalities())
        return 0

    if not os.getenv("TAVILY_API_KEY", "").strip():
        parser.error("TAVILY_API_KEY não configurada.")

    result = run_next_batch(
        max_municipalities=args.max_municipalities,
        limit_per_query=args.limit_per_query,
    )
    print("EXECUÇÃO NACIONAL LIMITADA")
    print(result)
    return 1 if result["status"] == "completed_with_errors" else 0


if __name__ == "__main__":
    raise SystemExit(main())
