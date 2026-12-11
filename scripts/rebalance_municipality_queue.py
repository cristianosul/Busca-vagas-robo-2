"""Prévia/aplicação segura da redistribuição geográfica dos municípios pendentes.

Prévia (somente leitura):
    python -m scripts.rebalance_municipality_queue

Aplicação (somente após autorização explícita):
    python -m scripts.rebalance_municipality_queue --apply --confirm-apply

Regras de segurança:
- exige que o catálogo completo já esteja registrado na fila;
- aborta se houver municípios em execução (running);
- mantém completed e failed exatamente em seus lotes atuais;
- move somente pending para lotes livres, com no máximo 60 por lote;
- no PostgreSQL, usa bloqueio temporário de tabela para impedir novas reservas
  durante a leitura/aplicação; o bloqueio é liberado ao encerrar a transação;
- não faz pesquisas externas nem chama Tavily.
"""

from __future__ import annotations

import argparse
import math
import os
from datetime import datetime, timezone

from app.municipality_distribution import balance_municipalities
from app.national_discovery import (
    MAX_MUNICIPALITIES_PER_BATCH,
    load_brazilian_municipalities,
)
from app.repository import DATABASE_URL, db_session, execute


VALID_STATUSES = {"pending", "running", "completed", "failed"}
STATEMENT_TIMEOUT_MS = 10_000
LOCK_TIMEOUT_MS = 3_000


def _code(item) -> str:
    if isinstance(item, dict):
        value = item.get("code")
    else:
        value = getattr(item, "code", None)
    return str(value or "").strip()


def build_rebalance_plan(municipalities, queue_rows, batch_size=MAX_MUNICIPALITIES_PER_BATCH):
    """Monta o plano sem banco, preservando históricos e respeitando lotes.

    Os índices disponíveis são somente aqueles sem registros completed/failed.
    Assim, nenhum lote novo é misturado com histórico e nenhum lote ultrapassa
    batch_size. Se não houver espaço, a função aborta sem produzir alterações.
    """
    if isinstance(batch_size, bool) or not isinstance(batch_size, int) or batch_size < 1:
        raise ValueError("batch_size deve ser um inteiro positivo.")

    ordered_catalog = balance_municipalities(municipalities)
    catalog_codes = [_code(item) for item in ordered_catalog]
    catalog_set = set(catalog_codes)
    if len(catalog_codes) != len(catalog_set):
        raise ValueError("O catálogo contém códigos municipais duplicados.")

    normalized_rows = []
    seen_codes = set()
    for row in queue_rows:
        code = str(row["municipality_code"] or "").strip()
        status = str(row["status"] or "").strip().lower()
        batch_index = row["batch_index"]
        if not code:
            raise ValueError("A fila contém um código municipal vazio.")
        if code in seen_codes:
            raise ValueError(f"A fila contém código municipal duplicado: {code}.")
        if status not in VALID_STATUSES:
            raise ValueError(f"A fila contém status desconhecido para {code}: {status}.")
        if isinstance(batch_index, bool) or not isinstance(batch_index, int) or batch_index < 0:
            raise ValueError(f"Índice de lote inválido para o município {code}.")
        if code not in catalog_set:
            raise ValueError(f"Município da fila não existe no catálogo atual: {code}.")
        seen_codes.add(code)
        normalized_rows.append({
            "municipality_code": code,
            "batch_index": batch_index,
            "status": status,
        })

    missing = sorted(catalog_set - seen_codes)
    if missing:
        raise ValueError(
            f"A fila ainda não contém o catálogo completo: faltam {len(missing)} municípios. "
            "Conclua o registro nacional antes de redistribuir."
        )

    running = [row["municipality_code"] for row in normalized_rows if row["status"] == "running"]
    if running:
        raise RuntimeError(
            f"Há {len(running)} município(s) em execução; nenhuma redistribuição foi feita."
        )

    total_batches = math.ceil(len(catalog_codes) / batch_size) if catalog_codes else 0
    historical_rows = [
        row for row in normalized_rows if row["status"] in {"completed", "failed"}
    ]
    historical_batch_indices = {row["batch_index"] for row in historical_rows}

    invalid_historical_batches = sorted(
        index for index in historical_batch_indices if index >= total_batches
    )
    if invalid_historical_batches:
        raise ValueError(
            "Há registros históricos fora do intervalo de lotes do catálogo atual; "
            "a redistribuição foi abortada."
        )

    pending_codes = {
        row["municipality_code"] for row in normalized_rows if row["status"] == "pending"
    }
    ordered_pending_codes = [code for code in catalog_codes if code in pending_codes]
    available_batches = [
        index for index in range(total_batches) if index not in historical_batch_indices
    ]
    needed_batches = math.ceil(len(ordered_pending_codes) / batch_size) if ordered_pending_codes else 0

    if len(available_batches) < needed_batches:
        raise ValueError(
            "Não há lotes livres suficientes para manter os registros históricos intactos "
            "e limitar cada lote a 60 municípios. Nenhuma alteração foi feita."
        )

    assignments = []
    for position, code in enumerate(ordered_pending_codes):
        target_batch = available_batches[position // batch_size]
        assignments.append((target_batch, code))

    current_batch_by_code = {
        row["municipality_code"]: row["batch_index"] for row in normalized_rows
    }
    changes = [
        (target_batch, code)
        for target_batch, code in assignments
        if current_batch_by_code[code] != target_batch
    ]

    return {
        "catalog_rows": len(catalog_codes),
        "registered_rows": len(normalized_rows),
        "pending_rows": len(pending_codes),
        "historical_rows": len(historical_rows),
        "historical_batches_preserved": len(historical_batch_indices),
        "available_batches": len(available_batches),
        "batches_needed_for_pending": needed_batches,
        "rows_to_reassign": len(changes),
        "changes": changes,
    }


def rebalance_pending(apply: bool = False) -> dict:
    """Calcula a prévia ou aplica somente as mudanças de municípios pending."""
    if not os.getenv("DATABASE_URL", "").strip():
        raise RuntimeError("DATABASE_URL não configurada; operação exige o banco do Robô 2.")

    municipalities = load_brazilian_municipalities()

    with db_session(
        immediate=True,
        statement_timeout_ms=STATEMENT_TIMEOUT_MS,
        lock_timeout_ms=LOCK_TIMEOUT_MS,
    ) as conn:
        # EXCLUSIVE bloqueia SELECT ... FOR UPDATE e gravações concorrentes,
        # mas permite consultas comuns. O lock vale apenas nesta transação.
        if DATABASE_URL:
            execute(conn, "LOCK TABLE municipality_discovery IN EXCLUSIVE MODE")

        rows = execute(
            conn,
            """
            SELECT municipality_code, batch_index, status
            FROM municipality_discovery
            ORDER BY municipality_code
            """,
        ).fetchall()
        plan = build_rebalance_plan(municipalities, rows)

        if apply:
            now = datetime.now(timezone.utc).isoformat()
            updated = 0
            for new_batch, code in plan["changes"]:
                cursor = execute(
                    conn,
                    """
                    UPDATE municipality_discovery
                    SET batch_index = ?, updated_at = ?
                    WHERE municipality_code = ? AND status = 'pending'
                    """,
                    (new_batch, now, code),
                )
                if cursor.rowcount != 1:
                    raise RuntimeError(
                        f"Não foi possível atualizar o município {code}; "
                        "a transação será revertida."
                    )
                updated += 1
            if updated != plan["rows_to_reassign"]:
                raise RuntimeError(
                    "A quantidade de atualizações divergiu do plano; "
                    "a transação será revertida."
                )

    return {
        key: value
        for key, value in plan.items()
        if key != "changes"
    } | {
        "applied": bool(apply),
        "query_calls": 0,
        "note": (
            "Somente prévia: nenhuma linha foi alterada."
            if not apply
            else "Redistribuição aplicada somente aos municípios pending."
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Prévia/aplicação protegida da redistribuição geográfica da fila municipal."
    )
    parser.add_argument("--apply", action="store_true", help="Aplica as mudanças no banco.")
    parser.add_argument(
        "--confirm-apply",
        action="store_true",
        help="Confirma explicitamente a aplicação junto com --apply.",
    )
    args = parser.parse_args()

    if args.apply and not args.confirm_apply:
        parser.error("Para aplicar, informe também --confirm-apply.")
    if args.confirm_apply and not args.apply:
        parser.error("--confirm-apply só pode ser usado junto com --apply.")

    result = rebalance_pending(apply=args.apply)
    print("APLICAÇÃO" if args.apply else "PRÉVIA SOMENTE LEITURA")
    print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
