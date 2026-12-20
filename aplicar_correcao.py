
from pathlib import Path
import shutil

ROOT = Path.cwd()

def replace_once(path, old, new):
    p = ROOT / path
    if not p.exists():
        raise SystemExit(f"Arquivo não encontrado: {path}")
    source = p.read_text(encoding="utf-8")
    if new.strip() in source:
        print(f"Já aplicado: {path}")
        return
    if old not in source:
        raise SystemExit(f"Trecho de referência não encontrado em {path}; arquivo não alterado.")
    backup = p.with_suffix(p.suffix + ".bak-indicador")
    if not backup.exists():
        shutil.copy2(p, backup)
    p.write_text(source.replace(old, new, 1), encoding="utf-8")
    print(f"Atualizado: {path}; backup: {backup.name}")

def append_once(path, marker, addition):
    p = ROOT / path
    if not p.exists():
        raise SystemExit(f"Arquivo não encontrado: {path}")
    source = p.read_text(encoding="utf-8")
    if addition.strip() in source:
        print(f"Já aplicado: {path}")
        return
    if marker not in source:
        raise SystemExit(f"Marcador não encontrado em {path}; arquivo não alterado.")
    backup = p.with_suffix(p.suffix + ".bak-indicador")
    if not backup.exists():
        shutil.copy2(p, backup)
    p.write_text(source + addition, encoding="utf-8")
    print(f"Atualizado: {path}; backup: {backup.name}")

scheduler_add = r'''

def get_national_progress():
    # Progresso real da fila, separado do último lote cadastrado.
    with _scheduler_db_session() as conn:
        totals = execute(conn, "SELECT COUNT(*) AS total, "
            "SUM(CASE WHEN status = 'pending' THEN 1 ELSE 0 END) AS pending, "
            "SUM(CASE WHEN status = 'running' THEN 1 ELSE 0 END) AS running, "
            "SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END) AS completed, "
            "SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed, "
            "COUNT(DISTINCT batch_index) AS registered_batches "
            "FROM municipality_discovery").fetchone()
        state = execute(conn, "SELECT current_batch FROM municipality_scheduler_state "
            "WHERE state_id = 1").fetchone()
        batches = execute(conn, "SELECT batch_index, COUNT(*) AS total, "
            "SUM(CASE WHEN status = 'pending' THEN 1 ELSE 0 END) AS pending, "
            "SUM(CASE WHEN status = 'running' THEN 1 ELSE 0 END) AS running, "
            "SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END) AS completed, "
            "SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed "
            "FROM municipality_discovery GROUP BY batch_index ORDER BY batch_index").fetchall()

    next_batch = None
    for row in batches:
        pending = row["pending"] or 0
        running = row["running"] or 0
        if pending > 0 or running > 0:
            next_batch = {
                "batch_index": row["batch_index"],
                "status": "pending" if pending > 0 else "in_progress",
                "total": row["total"] or 0,
                "pending": pending,
                "running": running,
                "completed": row["completed"] or 0,
                "failed": row["failed"] or 0,
            }
            break

    return {
        "registered_municipalities": totals["total"] or 0,
        "registered_batches": totals["registered_batches"] or 0,
        "completed": totals["completed"] or 0,
        "pending": totals["pending"] or 0,
        "running": totals["running"] or 0,
        "failed": totals["failed"] or 0,
        "last_registered_batch": state["current_batch"] if state else None,
        "next_batch": next_batch,
    }
'''

api_route = r'''@app.get("/admin/municipalities/progress")
def national_municipality_progress(
    x_admin_token: str | None = Header(
        default=None,
        alias="X-Admin-Token",
    ),
):
    # Consulta o progresso real nacional e o próximo lote a processar.
    require_source_admin(x_admin_token)
    try:
        return get_national_progress()
    except Exception:
        logger.exception("Erro ao consultar progresso nacional municipal")
        raise HTTPException(
            status_code=500,
            detail="Não foi possível consultar o progresso nacional.",
        )


'''

scheduler_test = r'''

def test_national_progress_separates_registered_and_next_batch(scheduler_db):
    scheduler_db.register_municipality_batch(
        0,
        [
            municipality("4305108", "Caxias do Sul"),
            municipality("4314902", "Porto Alegre"),
        ],
    )
    claimed = claim(scheduler_db, 0)
    scheduler_db.mark_municipality_completed(
        claimed["municipality_code"], claimed["lease_token"]
    )
    scheduler_db.register_municipality_batch(
        1, [municipality("4304605", "Canoas")]
    )

    progress = scheduler_db.get_national_progress()
    assert progress == {
        "registered_municipalities": 3,
        "registered_batches": 2,
        "completed": 1,
        "pending": 2,
        "running": 0,
        "failed": 0,
        "last_registered_batch": 1,
        "next_batch": {
            "batch_index": 0,
            "status": "pending",
            "total": 2,
            "pending": 1,
            "running": 0,
            "completed": 1,
            "failed": 0,
        },
    }


def test_national_progress_returns_no_next_batch_when_finished(scheduler_db):
    scheduler_db.register_municipality_batch(
        0, [municipality("4305108", "Caxias do Sul")]
    )
    claimed = claim(scheduler_db, 0)
    scheduler_db.mark_municipality_completed(
        claimed["municipality_code"], claimed["lease_token"]
    )
    progress = scheduler_db.get_national_progress()
    assert progress["completed"] == 1
    assert progress["pending"] == 0
    assert progress["running"] == 0
    assert progress["next_batch"] is None
'''

api_test = r'''

def test_national_municipality_progress_endpoint(
    municipality_client, admin_headers, monkeypatch
):
    expected = {
        "registered_municipalities": 5571,
        "registered_batches": 93,
        "completed": 363,
        "pending": 5208,
        "running": 0,
        "failed": 0,
        "last_registered_batch": 92,
        "next_batch": {
            "batch_index": 6,
            "status": "pending",
            "total": 60,
            "pending": 57,
            "running": 0,
            "completed": 3,
            "failed": 0,
        },
    }
    monkeypatch.setattr(main, "get_national_progress", lambda: expected)
    response = municipality_client.get(
        "/admin/municipalities/progress", headers=admin_headers
    )
    assert response.status_code == 200
    assert response.json() == expected
'''

replace_once("app/municipality_scheduler.py",
    "\ndef get_batch_progress(batch_index: int):",
    scheduler_add + "\n\ndef get_batch_progress(batch_index: int):")
replace_once("app/main.py",
    "    get_current_batch,\n",
    "    get_current_batch,\n    get_national_progress,\n")
replace_once("app/main.py",
    '@app.get("/admin/municipalities/batches/current")',
    api_route + '@app.get("/admin/municipalities/batches/current")')
append_once("tests/test_municipality_scheduler.py",
    "def test_retry_rejects_municipality_not_failed", scheduler_test)
append_once("tests/test_municipality_api.py",
    "def test_current_municipality_batch", api_test)

print("Concluído. Rode: pytest -q tests/test_municipality_scheduler.py tests/test_municipality_api.py")
