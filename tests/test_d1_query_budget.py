from types import SimpleNamespace

import pytest

from app import national_collection
from app.search_engine import SearchProviderError, TavilySearchProvider


def _fake_http_client(monkeypatch, calls, status_code=200):
    class FakeClient:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, *args, **kwargs):
            calls.append((args, kwargs))
            return SimpleNamespace(
                status_code=status_code,
                json=lambda: {"results": []},
            )

    monkeypatch.setattr("app.search_engine.httpx.Client", FakeClient)


def test_tavily_provider_enforces_hard_call_budget(monkeypatch):
    calls = []
    _fake_http_client(monkeypatch, calls)
    provider = TavilySearchProvider(api_key="test-key", max_calls=1)

    assert provider.search("vagas em Caxias do Sul", limit=3) == []
    assert provider.calls_made == 1

    with pytest.raises(SearchProviderError, match="Teto de chamadas"):
        provider.search("vagas em Recife", limit=3)

    assert provider.calls_made == 1
    assert len(calls) == 1


def test_tavily_provider_counts_http_errors_as_attempts(monkeypatch):
    calls = []
    _fake_http_client(monkeypatch, calls, status_code=429)
    provider = TavilySearchProvider(api_key="test-key", max_calls=2)

    with pytest.raises(SearchProviderError, match="Limite de utilização"):
        provider.search("vagas em Recife", limit=3)

    assert provider.calls_made == 1
    assert len(calls) == 1


def test_tavily_provider_reads_budget_from_environment(monkeypatch):
    monkeypatch.setenv("TAVILY_MAX_CALLS_PER_RUN", "7")
    provider = TavilySearchProvider(api_key="test-key")
    assert provider.max_calls == 7
    assert provider.calls_made == 0


@pytest.mark.parametrize("value", ["0", "-1", "abc"])
def test_tavily_provider_rejects_invalid_environment_budget(monkeypatch, value):
    monkeypatch.setenv("TAVILY_MAX_CALLS_PER_RUN", value)
    with pytest.raises(ValueError):
        TavilySearchProvider(api_key="test-key")


@pytest.mark.parametrize("value", [0, -1, True, 1.5])
def test_tavily_provider_rejects_invalid_explicit_budget(value):
    with pytest.raises(ValueError):
        TavilySearchProvider(api_key="test-key", max_calls=value)


def _municipality(code, name, state):
    return SimpleNamespace(code=code, name=name, state=state)


def _prepare_lazy_scheduler(monkeypatch, count=120, initial_states=None):
    municipalities = [
        _municipality(f"430{index:04d}", f"Município {index:03d}", "RS")
        for index in range(count)
    ]
    batch_count = (count + 59) // 60
    states = dict(initial_states or {})
    registrations = []
    recoveries = []

    def progress(batch_index):
        state = states.get(batch_index)
        if state is None:
            return {
                "batch_index": batch_index,
                "total": 0,
                "pending": 0,
                "running": 0,
                "completed": 0,
                "failed": 0,
            }
        return {"batch_index": batch_index, **state}

    def register(batch_index, batch):
        registrations.append((batch_index, len(batch)))
        states[batch_index] = {
            "total": len(batch),
            "pending": len(batch),
            "running": 0,
            "completed": 0,
            "failed": 0,
        }
        return progress(batch_index)

    monkeypatch.setattr(national_collection, "load_brazilian_municipalities", lambda: municipalities)
    monkeypatch.setattr(national_collection, "municipality_batch_count", lambda: batch_count)
    monkeypatch.setattr(national_collection, "get_batch_progress", progress)
    monkeypatch.setattr(national_collection, "register_municipality_batch", register)
    monkeypatch.setattr(
        national_collection,
        "recover_interrupted_municipalities",
        lambda **kwargs: recoveries.append(kwargs) or 0,
    )
    return states, registrations, recoveries


def test_run_next_registers_only_the_first_batch_needed(monkeypatch):
    states, registrations, _ = _prepare_lazy_scheduler(monkeypatch)
    worker_calls = []

    monkeypatch.setenv("EXA_API_KEY", "test-key")
    
    def fake_run_worker(coordinator, **kwargs):
        worker_calls.append((coordinator, kwargs))
        states[0]["pending"] -= kwargs["max_municipalities"]
        states[0]["completed"] += kwargs["max_municipalities"]
        return {"failed": 0, "processed": kwargs["max_municipalities"]}

    monkeypatch.setattr(national_collection, "run_worker", fake_run_worker)

    result = national_collection.run_next_batch(
        max_municipalities=20,
        max_queries=10,
    )

    assert registrations == [(0, 60)]
    assert [item[0] for item in registrations] == [0]
    assert result["status"] == "completed"
    assert result["registration"]["municipalities_registered_this_run"] == 60
    assert worker_calls[0][1]["max_municipalities"] == 5
    provider = worker_calls[0][0].search_engine.providers[0]
    assert provider.max_calls == 10
    assert result["worker"]["query_budget"] == 10


def test_run_next_does_not_skip_a_batch_with_active_reservations(monkeypatch):

    monkeypatch.setenv("EXA_API_KEY", "test-key")
    
    initial = {
        0: {
            "total": 60,
            "pending": 0,
            "running": 1,
            "completed": 59,
            "failed": 0,
        }
    }
    _, registrations, _ = _prepare_lazy_scheduler(
        monkeypatch,
        initial_states=initial,
    )
    worker_calls = []
    monkeypatch.setattr(
        national_collection,
        "run_worker",
        lambda *args, **kwargs: worker_calls.append((args, kwargs)),
    )

    result = national_collection.run_next_batch(max_municipalities=5, max_queries=10)

    assert result["status"] == "batch_in_progress"
    assert result["batch_index"] == 0
    assert registrations == []
    assert worker_calls == []


@pytest.mark.parametrize("max_queries", [0, 1, 3, 41, -2, True])
def test_run_next_rejects_unsafe_query_budgets(max_queries):
    with pytest.raises(ValueError):
        national_collection.run_next_batch(max_queries=max_queries)
