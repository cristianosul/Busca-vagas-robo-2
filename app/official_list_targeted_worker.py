"""Execução controlada de uma única fonte oficial já descoberta.

Este módulo reutiliza o parser e a persistência do official_list_worker.
Apenas a seleção da descoberta é direcionada por URL; os limites são fixos
em uma fonte oficial e, no máximo, um PDF. Não cria candidatas nem publica.
"""
from __future__ import annotations

import argparse
import json
import logging
import os

from app import official_list_worker as worker
from app.official_job_lists import official_source_host
from app.repository import connect, execute

logger = logging.getLogger("official_list_targeted_worker")


def load_target_discovery(source_url: str) -> dict:
    """Carrega uma descoberta exata e valida origem e sinais de lista oficial."""
    if (
        not isinstance(source_url, str)
        or not source_url.strip()
        or len(source_url) > 2048
        or not official_source_host(source_url.strip())
    ):
        raise ValueError(
            "source_url precisa ser HTTPS e pertencer a um domínio governamental .gov.br."
        )

    source_url = source_url.strip()
    worker.init_db()
    with connect() as conn:
        row = execute(
            conn,
            """
            SELECT id, municipality_code, municipality_name, state, category,
                   query, normalized_url, result_json, last_seen_at
            FROM discovery_results
            WHERE normalized_url = ?
              AND category NOT LIKE 'social:%%'
            ORDER BY last_seen_at DESC, id DESC
            LIMIT 1
            """,
            (source_url,),
        ).fetchone()

    if row is None:
        raise ValueError(
            "A URL informada não está registrada em discovery_results no banco D5."
        )

    item = dict(row)
    try:
        item["result"] = json.loads(item.pop("result_json") or "{}")
    except (TypeError, ValueError) as exc:
        raise ValueError("A descoberta selecionada contém metadados inválidos.") from exc

    if not worker._is_official_list_discovery(item):
        raise ValueError(
            "A descoberta não passou na validação de lista oficial, UF e sinais de vagas."
        )
    return item


def run_targeted_worker(
    *,
    source_url: str,
    stale_after_days: int = 14,
):
    """Executa exatamente uma fonte e no máximo um PDF no banco D5."""
    if not os.getenv("DATABASE_URL", "").strip():
        raise RuntimeError("DATABASE_URL não configurada; execução interrompida.")
    if os.getenv("PUBLISHING_ENABLED", "false").strip().lower() != "false":
        raise RuntimeError("PUBLISHING_ENABLED precisa permanecer false.")

    target = load_target_discovery(source_url)
    original_loader = worker._load_discoveries

    # O worker original continua responsável por HTTPS, robots.txt, limites,
    # parsing, validação IBGE e persistência. Só substituímos a lista de entrada.
    worker._load_discoveries = lambda _scan_limit: [target]
    try:
        summary = worker.run_worker(
            source_limit=1,
            max_documents_per_source=1,
            stale_after_days=stale_after_days,
        )
    finally:
        worker._load_discoveries = original_loader

    if summary.sources_eligible != 1:
        raise RuntimeError("A fonte selecionada não foi aceita pelo worker oficial.")
    if summary.documents_found != 1 or summary.documents_processed != 1:
        raise RuntimeError(
            "A fonte não forneceu exatamente um PDF processável nesta execução."
        )
    if summary.listings_saved < 1:
        raise RuntimeError(
            "O PDF foi lido, mas nenhuma linha foi persistida; revisar o formato."
        )
    return summary


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Processa uma fonte oficial específica em D5, sem publicação."
    )
    parser.add_argument("--source-url", required=True)
    parser.add_argument("--stale-after-days", type=int, default=14)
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
        summary = run_targeted_worker(
            source_url=args.source_url,
            stale_after_days=args.stale_after_days,
        )
    except (ValueError, RuntimeError) as exc:
        logger.error("Execução D5 interrompida: %s", exc)
        return 2

    print(
        "RESUMO D5 — FONTE OFICIAL ESPECÍFICA: "
        f"fontes={summary.sources_eligible}, "
        f"documentos={summary.documents_processed}, "
        f"registros={summary.listings_saved}, "
        f"antigos={summary.listings_stale}, "
        f"localidade_incompativel={summary.listings_location_mismatch}, "
        f"falhas={summary.failed}"
    )
    print("Limites: 1 fonte oficial; no máximo 1 PDF.")
    print("Candidatas criadas: 0")
    print("Publicação automática: DESATIVADA")
    return 1 if summary.failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
