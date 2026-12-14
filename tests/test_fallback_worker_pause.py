from threading import Event
from types import SimpleNamespace

from app import municipality_worker as worker
from app.search_engine import SearchProvidersUnavailable


class FakeThread:
    def __init__(self):
        self.joined = False

    def join(self):
        self.joined = True


class FakeCoordinator:
    def search_municipality(self, municipality, limit_per_query=10):
        return SimpleNamespace(
            matches=(),
            errors=(SimpleNamespace(
                message=f"{SearchProvidersUnavailable.marker} Tavily, Exa e Firecrawl sem cota"
            ),),
        )


def test_worker_releases_municipality_without_using_attempt_when_providers_unavailable(monkeypatch):
    claimed = {
        "municipality_code": "4305108",
        "municipality_name": "Caxias do Sul",
        "state": "RS",
        "attempts": 1,
        "lease_token": "lease-1",
    }
    released = []
    failed = []
    completed = []
    stop_event = Event()
    thread = FakeThread()

    monkeypatch.setattr(worker, "recover_interrupted_municipalities", lambda **kwargs: 0)
    monkeypatch.setattr(worker, "claim_next_municipality", lambda batch: claimed)
    monkeypatch.setattr(worker, "heartbeat_municipality", lambda code, token: {"ok": True})
    monkeypatch.setattr(
        worker,
        "_start_heartbeat",
        lambda code, token, interval: (stop_event, thread, []),
    )
    monkeypatch.setattr(
        worker,
        "release_municipality_for_quota_pause",
        lambda code, token, reason: released.append((code, token, reason)),
    )
    monkeypatch.setattr(
        worker,
        "mark_municipality_failed",
        lambda *args: failed.append(args),
    )
    monkeypatch.setattr(
        worker,
        "mark_municipality_completed",
        lambda *args: completed.append(args),
    )

    stats = worker.run_worker(FakeCoordinator(), batch_index=0, max_municipalities=3)

    assert stats["processed"] == 1
    assert stats["failed"] == 0
    assert stats["completed"] == 0
    assert stats["retried"] == 0
    assert stats["paused_due_to_quota"] is True
    assert len(released) == 1
    assert released[0][0:2] == ("4305108", "lease-1")
    assert failed == []
    assert completed == []
    assert stop_event.is_set()
    assert thread.joined
