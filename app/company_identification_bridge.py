"""Integra extrações recém-salvas à fila de identificação de empresas.

Este módulo processa somente um extracted_job_id por chamada. Não faz busca
na web, não infere nomes de empresas e não cria candidatas.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from app import repository
from app.company_identification_review import _is_missing_company, _valid_review_title


def sync_company_identification_review_for_job(extracted_job_id: int) -> str:
    """Enfileira ou reconcilia a revisão de empresa de uma extração específica.

    A tabela deve ter sido preparada pelo chamador com
    ``ensure_company_review_table``. O uso por ID evita varrer todo o histórico
    de extrações durante cada lote de coleta.

    Retorna ``pending``, ``resolved``, ``unchanged`` ou ``ignored``.
    """
    if (
        isinstance(extracted_job_id, bool)
        or not isinstance(extracted_job_id, int)
        or extracted_job_id < 1
    ):
        raise ValueError("extracted_job_id inválido.")

    now = datetime.now(timezone.utc).isoformat()
    with repository.db_session(immediate=True) as conn:
        row = repository.execute(
            conn,
            """
            SELECT id, extraction_json, status, page_url, source_url
            FROM extracted_jobs
            WHERE id = ?
            """,
            (extracted_job_id,),
        ).fetchone()
        if row is None:
            raise ValueError("Extração não encontrada para revisão de empresa.")

        try:
            payload = json.loads(row["extraction_json"])
        except (TypeError, json.JSONDecodeError):
            return "ignored"

        if not isinstance(payload, dict) or not _valid_review_title(payload.get("title")):
            return "ignored"

        company = payload.get("company")
        if _is_missing_company(company) and row["status"] in {"incomplete", "complete"}:
            reason = (
                "Empresa não identificada na extração. Os dados originais "
                "foram preservados para revisão humana."
            )
            inserted = repository.execute(
                conn,
                """
                INSERT INTO company_identification_review (
                    extracted_job_id, status, reason, created_at, updated_at
                ) VALUES (?, 'pending', ?, ?, ?)
                ON CONFLICT(extracted_job_id) DO NOTHING
                RETURNING id
                """,
                (extracted_job_id, reason, now, now),
            ).fetchone()
            return "pending" if inserted else "unchanged"

        if not _is_missing_company(company) and row["status"] == "complete":
            updated = repository.execute(
                conn,
                """
                UPDATE company_identification_review
                SET status = 'resolved',
                    resolved_at = COALESCE(resolved_at, ?),
                    updated_at = ?,
                    resolved_company = ?,
                    resolution_evidence_url = COALESCE(?, ?),
                    reviewed_by = NULL,
                    resolution_method = 'source_extraction',
                    resolution_note = ?
                WHERE extracted_job_id = ? AND status = 'pending'
                RETURNING id
                """,
                (
                    now,
                    now,
                    str(company).strip()[:200],
                    row["source_url"],
                    row["page_url"],
                    "Empresa passou a constar na extração da fonte; "
                    "a identidade ainda não foi verificada de forma independente.",
                    extracted_job_id,
                ),
            ).fetchone()
            return "resolved" if updated else "unchanged"

    return "ignored"


__all__ = ["sync_company_identification_review_for_job"]
