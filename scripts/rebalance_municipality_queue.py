"""Prévia/aplicação da redistribuição dos municípios pendentes.

Prévia: python -m scripts.rebalance_municipality_queue
Aplicação: python -m scripts.rebalance_municipality_queue --apply
Não faz pesquisas externas. Não move completed/running/failed.
"""
import argparse
import os
from app.municipality_distribution import batch_index_by_code
from app.national_discovery import MAX_MUNICIPALITIES_PER_BATCH, load_brazilian_municipalities
from app.repository import db_session, execute

def rebalance_pending(apply=False):
    if not os.getenv("DATABASE_URL", "").strip():
        raise RuntimeError("DATABASE_URL não configurada.")
    mapping = batch_index_by_code(load_brazilian_municipalities(), MAX_MUNICIPALITIES_PER_BATCH)
    with db_session(immediate=True) as conn:
        running = execute(conn, "SELECT COUNT(*) AS n FROM municipality_discovery WHERE status='running'").fetchone()["n"]
        if running:
            raise RuntimeError("Há municípios em execução; nada foi alterado.")
        pending = execute(conn, "SELECT municipality_code,batch_index FROM municipality_discovery WHERE status='pending'").fetchall()
        unknown = [r["municipality_code"] for r in pending if r["municipality_code"] not in mapping]
        if unknown:
            raise RuntimeError(f"{len(unknown)} municípios pendentes não existem no catálogo atual; nada foi alterado.")
        changes = [(mapping[r["municipality_code"]], r["municipality_code"]) for r in pending if r["batch_index"] != mapping[r["municipality_code"]]]
        if apply:
            for new_batch, code in changes:
                execute(conn, "UPDATE municipality_discovery SET batch_index=? WHERE municipality_code=? AND status='pending'", (new_batch, code))
    return {"pending_rows": len(pending), "rows_to_reassign": len(changes), "applied": bool(apply), "running_rows": running, "query_calls": 0}

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    print(rebalance_pending(apply=args.apply))

if __name__ == "__main__":
    main()
