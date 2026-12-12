"""Validação D3 em escala nacional da distribuição municipal.

Usa o catálogo IBGE versionado no repositório; não acessa Neon, Tavily,
serviços externos, filas reais ou workflows de coleta.
"""

from collections import Counter

from app.municipality_distribution import (
    REGIONS,
    balance_municipalities,
    batch_index_by_code,
)
from app.national_discovery import load_brazilian_municipalities
from scripts.rebalance_municipality_queue import build_rebalance_plan


REGION_BY_STATE = {
    state: region
    for region, states in REGIONS
    for state in states
}


def test_official_catalog_is_fully_distributed_across_93_batches():
    municipalities = load_brazilian_municipalities()

    assert len(municipalities) == 5571
    assert len({item.code for item in municipalities}) == 5571
    assert {item.state for item in municipalities} == set(REGION_BY_STATE)

    ordered = balance_municipalities(municipalities)
    assert len(ordered) == 5571
    assert {item.code for item in ordered} == {
        item.code for item in municipalities
    }

    batch_by_code = batch_index_by_code(municipalities, batch_size=60)
    assert len(batch_by_code) == 5571
    assert set(batch_by_code.values()) == set(range(93))

    batches = []
    total_by_region = Counter()
    for batch_index in range(93):
        batch = [
            item for item in ordered
            if batch_by_code[item.code] == batch_index
        ]
        expected_size = 60 if batch_index < 92 else 51
        assert len(batch) == expected_size
        counts = Counter(REGION_BY_STATE[item.state] for item in batch)
        batches.append(counts)
        total_by_region.update(counts)

    # O algoritmo intercala as cinco regiões enquanto há municípios
    # disponíveis em todas elas. A Região Norte se esgota primeiro.
    balanced = {region: 12 for region, _states in REGIONS}
    for batch_index in range(37):
        assert batches[batch_index] == balanced

    # Lotes de transição observados no catálogo oficial: o Norte termina
    # no lote 37 e o Centro-Oeste termina no lote 38.
    assert batches[37] == {
        "region:norte": 6,
        "region:nordeste": 14,
        "region:centro-oeste": 14,
        "region:sudeste": 13,
        "region:sul": 13,
    }
    assert batches[38] == {
        "region:nordeste": 16,
        "region:centro-oeste": 10,
        "region:sudeste": 17,
        "region:sul": 17,
    }

    # Confere que nenhum município regional foi perdido ou contado duas vezes.
    assert total_by_region == {
        "region:norte": 450,
        "region:nordeste": 1794,
        "region:centro-oeste": 468,
        "region:sudeste": 1668,
        "region:sul": 1191,
    }


def test_full_scale_rebalance_preserves_360_historical_rows():
    municipalities = load_brazilian_municipalities()
    ordered = balance_municipalities(municipalities)

    queue_rows = []
    for position, item in enumerate(ordered):
        if position < 360:
            queue_rows.append({
                "municipality_code": item.code,
                "batch_index": position // 60,
                "status": "completed",
            })
        else:
            # Simula pendentes concentrados no lote final antes da correção.
            queue_rows.append({
                "municipality_code": item.code,
                "batch_index": 92,
                "status": "pending",
            })

    plan = build_rebalance_plan(municipalities, queue_rows, batch_size=60)

    assert plan["catalog_rows"] == 5571
    assert plan["registered_rows"] == 5571
    assert plan["pending_rows"] == 5211
    assert plan["historical_rows"] == 360
    assert plan["historical_batches_preserved"] == 6
    assert plan["available_batches"] == 87
    assert plan["batches_needed_for_pending"] == 87

    changed = {
        code: batch_index
        for batch_index, code in plan["changes"]
    }
    assert len(changed) == 5160

    current_by_code = {
        row["municipality_code"]: row
        for row in queue_rows
    }
    final_pending_batch_counts = Counter()

    for position, item in enumerate(ordered):
        row = current_by_code[item.code]
        if row["status"] == "completed":
            assert row["batch_index"] == (position // 60)
            assert item.code not in changed
            continue

        target = changed.get(item.code, row["batch_index"])
        assert 6 <= target <= 92
        final_pending_batch_counts[target] += 1

    assert final_pending_batch_counts == {
        **{batch: 60 for batch in range(6, 92)},
        92: 51,
    }
