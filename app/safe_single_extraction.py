"""Execução manual e estritamente isolada de uma única descoberta.

Este módulo NÃO chama init_db(), migrações, recuperação de leases, coleta
nacional, enfileiramento em lote ou triagem de candidatos. Ele valida e reserva
somente o discovery_result_id informado, lê uma única página e persiste no
máximo um registro de vaga intermediário.

Uso:
    python -m app.safe_single_extraction --discovery-result-id 123

A execução não publica oportunidades.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
from typing import Any

from app.extraction_worker import (
    DEFAULT_LEASE_SECONDS,
    DEFAULT_MAX_ATTEMPTS,
    DEFAULT_RETRY_DELAY_SECONDS,
    process_claimed_extraction,
)
from app.repository import claim_next_extraction, enqueue_single_extraction

logger = logging.getLogger("safe_single_extraction")


def _positive_integer(value: int, name: str, *, maximum: int = 1000) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
        raise ValueError(f"{name} deve ser um inteiro entre 1 e {maximum}.")
    return value


def _require_publication_disabled() -> None:
    value = os.getenv("PUBLISHING_ENABLED", "false").strip().casefold()
    if value not in {"", "0", "false", "no", "off"}:
        raise RuntimeError(
            "Execução controlada bloqueada: PUBLISHING_ENABLED deve permanecer false."
        )


def run_single_extraction(
    discovery_result_id: int,
    *,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
    retry_delay_seconds: int = DEFAULT_RETRY_DELAY_SECONDS,
) -> dict[str, Any]:
    """Executa uma tarefa referente somente à descoberta indicada."""
    _require_publication_disabled()
    discovery_result_id = _positive_integer(
        discovery_result_id, "discovery_result_id"
    )
    max_attempts = _positive_integer(max_attempts, "max_attempts", maximum=100)
    lease_seconds = _positive_integer(
        lease_seconds, "lease_seconds", maximum=86_400
    )
    retry_delay_seconds = _positive_integer(
        retry_delay_seconds,
        "retry_delay_seconds",
        maximum=7 * 24 * 3600,
    )

    # Operação pontual: valida e insere apenas esta descoberta, sem init_db e
    # sem nenhuma função que varra a fila ou recupere leases de terceiros.
    queue_row = enqueue_single_extraction(
        discovery_result_id,
        max_attempts=max_attempts,
    )
    claimed = claim_next_extraction(
        lease_seconds=lease_seconds,
        discovery_result_id=discovery_result_id,
    )
    if claimed is None:
        raise RuntimeError(
            "A descoberta foi validada, mas não pôde ser reservada. "
            "Nenhuma outra tarefa foi processada."
        )

    if (
        claimed.get("id") != queue_row.get("id")
        or claimed.get("discovery_result", {}).get("id") != discovery_result_id
    ):
        # Defesa adicional: não chamar a rede caso o repositório retorne outra
        # tarefa, mesmo que uma alteração futura introduza uma regressão.
        raise RuntimeError(
            "A reserva retornou uma tarefa diferente da solicitada; "
            "nenhuma página foi acessada."
        )

    outcome = process_claimed_extraction(
        claimed,
        retry_delay_seconds=retry_delay_seconds,
        max_extracted_jobs=1,
    )
    return {
        "discovery_result_id": discovery_result_id,
        "queue_id": queue_row["id"],
        "queue_created": bool(queue_row.get("created")),
        "status": outcome["status"],
        "extracted_count": outcome.get("extracted_count", 0),
        "extraction_ids": outcome.get("extraction_ids", []),
        "error": outcome.get("error"),
        "publication_performed": False,
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Processa uma única descoberta aprovada para extração; "
            "não executa coleta nem varredura em lote."
        )
    )
    parser.add_argument(
        "--discovery-result-id",
        type=int,
        required=True,
        help="ID exato da linha em discovery_results.",
    )
    parser.add_argument("--max-attempts", type=int, default=DEFAULT_MAX_ATTEMPTS)
    parser.add_argument("--lease-seconds", type=int, default=DEFAULT_LEASE_SECONDS)
    parser.add_argument(
        "--retry-delay-seconds",
        type=int,
        default=DEFAULT_RETRY_DELAY_SECONDS,
    )
    parser.add_argument("--log-level", default="INFO")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    level = getattr(logging, str(args.log_level).upper(), None)
    if not isinstance(level, int):
        parser.error("--log-level inválido.")
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        result = run_single_extraction(
            args.discovery_result_id,
            max_attempts=args.max_attempts,
            lease_seconds=args.lease_seconds,
            retry_delay_seconds=args.retry_delay_seconds,
        )
    except (ValueError, RuntimeError) as exc:
        logger.error("Execução controlada recusada/interrompida: %s", exc)
        return 2

    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 1 if result["status"] == "failed" else 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["main", "run_single_extraction"]
