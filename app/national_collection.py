"""Orquestrador nacional limitado do Busca Vagas — Robô 2.

A pesquisa preserva um teto global de chamadas aos provedores, compartilhado
entre Tavily, Exa e Firecrawl. O registro completo do catálogo continua sendo
uma operação explícita.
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
)
from app.municipality_distribution import balance_municipalities
from app.repository import init_db
from app.municipality_worker import DEFAULT_STALE_AFTER_SECONDS, run_worker
from app.provider_fallback import build_configured_search_engine

MAX_RUN_MUNICIPALITIES = 20
DEFAULT_RUN_MUNICIPALITIES = 5
DEFAULT_RESULTS_PER_QUERY = 3
MAX_MUNICIPALITY_SEARCH_QUERIES = 2
DEFAULT_MAX_QUERIES = 10
MAX_RUN_QUERIES = MAX_RUN_MUNICIPALITIES * MAX_MUNICIPALITY_SEARCH_QUERIES


def _balanced_catalog():
    return balance_municipalities(load_brazilian_municipalities())


def _batch_count(total):
    return (total + MAX_MUNICIPALITIES_PER_BATCH - 1) // MAX_MUNICIPALITIES_PER_BATCH


def municipality_batch_count() -> int:
    return _batch_count(len(_balanced_catalog()))


def register_all_municipalities() -> dict:
    """Registra explicitamente o catálogo inteiro em lotes equilibrados."""
    municipalities = _balanced_catalog()
    total_batches = municipality_batch_count()
    registered = 0
    for batch_index in range(total_batches):
        start = batch_index * MAX_MUNICIPALITIES_PER_BATCH
        batch = municipalities[start:start + MAX_MUNICIPALITIES_PER_BATCH]
        progress = register_municipality_batch(batch_index, batch)
        registered += progress["total"]
    return {
        "municipalities_in_catalog": len(municipalities),
        "batches": total_batches,
        "registered_rows_across_batches": registered,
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
        or max_queries < 2
        or max_queries > MAX_RUN_QUERIES
        or max_queries % 2
    ):
        raise ValueError(f"max_queries deve ser par entre 2 e {MAX_RUN_QUERIES}.")


def _municipality_batch(municipalities, batch_index: int):
    start = batch_index * MAX_MUNICIPALITIES_PER_BATCH
    return municipalities[start:start + MAX_MUNICIPALITIES_PER_BATCH]


def _provider_keys_configured() -> bool:
    return any(
        os.getenv(key, "").strip()
        for key in ("TAVILY_API_KEY", "EXA_API_KEY", "FIRECRAWL_API_KEY")
    )


def _configured_global_call_budget() -> int | None:
    """Lê um limite adicional opcional para reduzir o teto global calculado."""
    raw = os.getenv("SEARCH_MAX_TOTAL_CALLS_PER_RUN", "").strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError("SEARCH_MAX_TOTAL_CALLS_PER_RUN deve ser um inteiro positivo.") from exc
    if value < 1:
        raise ValueError("SEARCH_MAX_TOTAL_CALLS_PER_RUN deve ser um inteiro positivo.")
    return value


def run_next_batch(
    *,
    max_municipalities=DEFAULT_RUN_MUNICIPALITIES,
    max_queries=DEFAULT_MAX_QUERIES,
    limit_per_query=DEFAULT_RESULTS_PER_QUERY,
) -> dict:
    """Pesquisa o primeiro lote pendente dentro de um teto global de chamadas."""
    _validate_run_limits(max_municipalities, max_queries)
    if (
        isinstance(limit_per_query, bool)
        or not isinstance(limit_per_query, int)
        or not 1 <= limit_per_query <= 10
    ):
        raise ValueError("limit_per_query deve ficar entre 1 e 10.")
    if not _provider_keys_configured():
        raise ValueError(
            "Configure ao menos uma chave: TAVILY_API_KEY, EXA_API_KEY ou FIRECRAWL_API_KEY."
        )

    municipalities = _balanced_catalog()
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
            "global_usage": {"calls_made": 0, "max_calls": 0, "remaining": 0, "exhausted": False},
            "query_budget_note": "Nenhuma consulta foi iniciada; há reservas ativas no lote.",
        }
    if selected_batch is None:
        return {
            "status": "no_pending_municipalities",
            "registration": registration,
            "batch_index": None,
            "worker": None,
            "query_budget": 0,
            "global_usage": {"calls_made": 0, "max_calls": 0, "remaining": 0, "exhausted": False},
        }

    allowed_attempts = min(max_municipalities, max_queries // 2)
    query_budget = allowed_attempts * 2

    # O teto do lote é global, não multiplicado pelo número de provedores.
    # A variável de ambiente pode reduzi-lo ainda mais, nunca aumentá-lo.
    configured_budget = _configured_global_call_budget()
    global_call_budget = (
        min(query_budget, configured_budget)
        if configured_budget is not None
        else query_budget
    )
    search_engine = build_configured_search_engine(
        max_calls_per_provider=query_budget,
        max_total_calls=global_call_budget,
    )
    coordinator = NationalDiscoveryCoordinator(search_engine)
    stats = run_worker(
        coordinator,
        batch_index=selected_batch,
        max_municipalities=allowed_attempts,
        limit_per_query=limit_per_query,
    )

    provider_usage = search_engine.provider_usage
    global_usage = search_engine.global_usage
    if global_usage["max_calls"] is not None:
        provider_calls = global_usage["calls_made"]
        provider_remaining = global_usage["remaining"]
    else:
        provider_calls = sum(item["calls_made"] for item in provider_usage.values())
        provider_remaining = sum(
            max(0, query_budget - item["calls_made"])
            for item in provider_usage.values()
        )

    stats["query_budget"] = query_budget
    stats["queries_attempted"] = provider_calls
    stats["queries_remaining"] = provider_remaining
    stats["provider_call_budget_per_provider"] = query_budget
    if global_usage["max_calls"] is not None:
        stats["global_call_budget"] = global_usage["max_calls"]
    stats["provider_usage"] = provider_usage
    stats["global_usage"] = global_usage

    if stats.get("paused_due_to_quota"):
        status = "paused_due_to_provider_limits"
    elif stats["failed"]:
        status = "completed_with_errors"
    else:
        status = "completed"

    return {
        "status": status,
        "registration": registration,
        "batch_index": selected_batch,
        "batch_progress": get_batch_progress(selected_batch),
        "query_budget": query_budget,
        "provider_usage": provider_usage,
        "global_usage": global_usage,
        "worker": stats,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Registro nacional e coleta municipal limitada do Robô 2."
    )
    operations = parser.add_mutually_exclusive_group(required=True)
    operations.add_argument(
        "--register-all",
        action="store_true",
        help="Registra explicitamente o catálogo completo; não pesquisa.",
    )
    operations.add_argument(
        "--run-next",
        action="store_true",
        help="Pesquisa o primeiro lote pendente.",
    )
    parser.add_argument("--max-municipalities", type=int, default=DEFAULT_RUN_MUNICIPALITIES)
    parser.add_argument("--max-queries", type=int, default=DEFAULT_MAX_QUERIES)
    parser.add_argument("--limit-per-query", type=int, default=DEFAULT_RESULTS_PER_QUERY)
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    if os.getenv("PUBLISHING_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"}:
        parser.error("PUBLISHING_ENABLED deve permanecer false.")
    if args.run_next:
        try:
            _validate_run_limits(args.max_municipalities, args.max_queries)
        except ValueError as exc:
            parser.error(str(exc))
        if not 1 <= args.limit_per_query <= 10:
            parser.error("limit-per-query deve ficar entre 1 e 10.")
        if not _provider_keys_configured():
            parser.error(
                "Configure ao menos uma chave: TAVILY_API_KEY, EXA_API_KEY ou FIRECRAWL_API_KEY."
            )
    if not os.getenv("DATABASE_URL", "").strip():
        parser.error("DATABASE_URL não configurada; operação exige o banco do Robô 2.")

    init_db()
    init_municipality_scheduler()
    if args.register_all:
        print("REGISTRO NACIONAL — SEM CHAMADAS AOS BUSCADORES")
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
