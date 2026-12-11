from types import SimpleNamespace

import pytest

from scripts.rebalance_municipality_queue import build_rebalance_plan


def m(code, name, uf):
    return SimpleNamespace(code=code, name=name, state=uf)


CATALOG = [
    m("1200401", "Rio Branco", "AC"),
    m("2611606", "Recife", "PE"),
    m("5300108", "Brasilia", "DF"),
    m("3550308", "Sao Paulo", "SP"),
    m("4305108", "Caxias do Sul", "RS"),
    m("1200450", "Acrelandia", "AC"),
    m("2611705", "Olinda", "PE"),
    m("3550407", "Municipio SP 2", "SP"),
]


def row(code, batch, status):
    return {"municipality_code": code, "batch_index": batch, "status": status}


def test_pending_are_assigned_only_to_free_batches_and_history_stays_put():
    rows = [
        row("1200401", 0, "completed"),
        row("2611606", 2, "failed"),
        row("2611705", 0, "completed"),
        row("3550407", 2, "failed"),
        row("5300108", 0, "pending"),
        row("3550308", 1, "pending"),
        row("4305108", 3, "pending"),
        row("1200450", 3, "pending"),
    ]

    plan = build_rebalance_plan(CATALOG, rows, batch_size=2)

    assert plan["catalog_rows"] == 8
    assert plan["pending_rows"] == 4
    assert plan["historical_rows"] == 4
    assert plan["historical_batches_preserved"] == 2
    assert plan["batches_needed_for_pending"] == 2
    assert len(plan["changes"]) == 3
    assert {batch for batch, _ in plan["changes"]} <= {1, 3}


def test_keeps_batches_at_or_below_batch_size():
    rows = [row(item.code, 0, "pending") for item in CATALOG]
    plan = build_rebalance_plan(CATALOG, rows, batch_size=2)
    batch_counts = {}
    for batch, _ in plan["changes"]:
        batch_counts[batch] = batch_counts.get(batch, 0) + 1
    assert max(batch_counts.values()) <= 2
    assert len(batch_counts) == 3


def test_aborts_when_a_municipality_is_running():
    rows = [row(item.code, 0, "pending") for item in CATALOG]
    rows[0]["status"] = "running"
    with pytest.raises(RuntimeError, match="em execução"):
        build_rebalance_plan(CATALOG, rows, batch_size=2)


def test_aborts_when_catalog_is_not_fully_registered():
    rows = [row(item.code, 0, "pending") for item in CATALOG[:-1]]
    with pytest.raises(ValueError, match="catálogo completo"):
        build_rebalance_plan(CATALOG, rows, batch_size=2)


def test_aborts_when_queue_contains_unknown_municipality():
    rows = [row(item.code, 0, "pending") for item in CATALOG]
    rows[0]["municipality_code"] = "4309999"
    with pytest.raises(ValueError, match="não existe no catálogo"):
        build_rebalance_plan(CATALOG, rows, batch_size=2)


def test_aborts_when_historical_batches_leave_too_few_free_slots():
    rows = [
        row("1200401", 0, "completed"),
        row("2611606", 1, "failed"),
    ] + [row(item.code, 1, "pending") for item in CATALOG[2:]]
    with pytest.raises(ValueError, match="lotes livres suficientes"):
        build_rebalance_plan(CATALOG, rows, batch_size=2)


def test_rejects_duplicate_queue_codes():
    rows = [row(item.code, 0, "pending") for item in CATALOG]
    rows[-1] = dict(rows[0])
    with pytest.raises(ValueError, match="duplicado"):
        build_rebalance_plan(CATALOG, rows, batch_size=2)


def test_rejects_invalid_batch_size():
    rows = [row(item.code, 0, "pending") for item in CATALOG]
    with pytest.raises(ValueError, match="inteiro positivo"):
        build_rebalance_plan(CATALOG, rows, batch_size=True)
