import pytest

from app import national_collection


def test_register_all_municipalities_registers_every_batch(monkeypatch):
    municipalities = [
        type("Municipality", (), {"code": "1200401", "name": "Rio Branco", "state": "AC"})(),
        type("Municipality", (), {"code": "2611606", "name": "Recife", "state": "PE"})(),
        type("Municipality", (), {"code": "4305108", "name": "Caxias do Sul", "state": "RS"})(),
    ]
    calls = []

    monkeypatch.setattr(
        national_collection,
        "load_brazilian_municipalities",
        lambda: municipalities,
    )
    monkeypatch.setattr(
        national_collection,
        "municipality_batch_count",
        lambda: 2,
    )

    def fake_register(batch_index, batch):
        calls.append((batch_index, list(batch)))
        return {"total": len(batch)}

    monkeypatch.setattr(
        national_collection,
        "register_municipality_batch",
        fake_register,
    )

    result = national_collection.register_all_municipalities()

    assert result == {
        "municipalities_in_catalog": 3,
        "batches": 2,
        "registered_rows_across_batches": 3,
    }
    assert [index for index, _ in calls] == [0, 1]
    assert [item.code for _, batch in calls for item in batch] == [
        "1200401", "2611606", "4305108"
    ]


@pytest.mark.parametrize("limit", [0, 21, -1])
def test_run_next_batch_rejects_unsafe_municipality_limits(limit):
    with pytest.raises(ValueError):
        national_collection.run_next_batch(max_municipalities=limit)


@pytest.mark.parametrize("limit", [0, 11, -1])
def test_run_next_batch_rejects_unsafe_result_limits(limit):
    with pytest.raises(ValueError):
        national_collection.run_next_batch(limit_per_query=limit)


def test_pilot_contains_one_municipality_from_each_region():
    from app.municipality_pilot import PILOT_MUNICIPALITY_CODES

    assert len(PILOT_MUNICIPALITY_CODES) == 5
    assert len(set(PILOT_MUNICIPALITY_CODES)) == 5


def test_global_call_budget_is_optional_and_parsed(monkeypatch):
    monkeypatch.delenv("SEARCH_MAX_TOTAL_CALLS_PER_RUN", raising=False)
    assert national_collection._configured_global_call_budget() is None

    monkeypatch.setenv("SEARCH_MAX_TOTAL_CALLS_PER_RUN", "2")
    assert national_collection._configured_global_call_budget() == 2


@pytest.mark.parametrize("value", ["0", "-1", "two", "2.5"])
def test_global_call_budget_rejects_invalid_values(monkeypatch, value):
    monkeypatch.setenv("SEARCH_MAX_TOTAL_CALLS_PER_RUN", value)
    with pytest.raises(ValueError, match="SEARCH_MAX_TOTAL_CALLS_PER_RUN"):
        national_collection._configured_global_call_budget()
