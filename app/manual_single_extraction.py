"""Execução manual de uma única extração, sem varrer a fila nem criar candidatas.

Uso:
    python -m app.manual_single_extraction --discovery-result-id 2221
"""
from __future__ import annotations

import argparse
import json
import logging
from typing import Any

from app.extraction_worker import process_claimed_extraction
from app.repository import (
    claim_next_extraction,
    enqueue_single_extraction,
    init_db,
)

logger = logging.getLogger("manual_single_extraction")
MAX_ATTEMPTS = 3
LEASE_SECONDS = 300


def run_single_extraction(discovery_result_id: int) -> dict[str, Any]:
    """Enfileira e processa exatamente uma descoberta identificada por ID."""
    if (
        isinstance(discovery_result_id, bool)
        or not isinstance(discovery_result_id, int)
        or discovery_result_id < 1
    ):
        raise ValueError("discovery_result_id deve ser um inteiro positivo.")

    # A inicialização aplica apenas migrações idempotentes; a função específica
    # abaixo não faz varredura nem adiciona outras descobertas à fila.
    init_db()
    queued = enqueue_single_extraction(
        discovery_result_id,
        max_attempts=MAX_ATTEMPTS,
    )
    if queued.get("discovery_result_id") != discovery_result_id:
        raise RuntimeError("A fila retornou uma descoberta diferente da solicitada.")

    claimed = claim_next_extraction(
        lease_seconds=LEASE_SECONDS,
        discovery_result_id=discovery_result_id,
    )
    if claimed is None:
        raise RuntimeError(
            "A descoberta específica não pôde ser reservada. "
            "Nenhuma outra tarefa da fila foi processada."
        )

    discovery = claimed.get("discovery_result")
    if not isinstance(discovery, dict) or discovery.get("id") != discovery_result_id:
        raise RuntimeError("Proteção: o worker reservou uma descoberta inesperada.")

    outcome = process_claimed_extraction(
        claimed,
        retry_delay_seconds=300,
    )
    return {
        "discovery_result_id": discovery_result_id,
        "queue_id": claimed.get("id"),
        "queue_created": bool(queued.get("created")),
        "status": outcome.get("status"),
        "extracted_count": outcome.get("extracted_count", 0),
        "extraction_ids": outcome.get("extraction_ids", []),
        "diagnostic": outcome.get("diagnostic"),
        "error": outcome.get("error"),
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Extrai uma única descoberta pelo ID, sem executar triagem."
    )
    parser.add_argument(
        "--discovery-result-id",
        required=True,
        type=int,
        help="ID exato do resultado de descoberta no branch isolado D5.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        summary = run_single_extraction(args.discovery_result_id)
    except (ValueError, RuntimeError) as exc:
        logger.error("Extração única interrompida: %s", exc)
        return 2

    print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
    return 0 if summary["status"] == "completed" else 1


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["main", "run_single_extraction"]
