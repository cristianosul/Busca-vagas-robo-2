from app import municipality_scheduler as scheduler


def test_release_for_quota_pause_returns_reservation_to_pending_without_attempt():
    captured = {}

    class FakeConnection:
        pass

    class FakeSession:
        def __enter__(self):
            return FakeConnection()

        def __exit__(self, exc_type, exc, tb):
            return False

    expected = {
        "municipality_code": "4305108",
        "status": "pending",
        "attempts": 0,
        "lease_token": None,
    }

    class FakeCursor:
        def fetchone(self):
            return expected

    def fake_execute(conn, statement, params):
        captured["statement"] = statement
        captured["params"] = params
        return FakeCursor()

    scheduler_session = scheduler._scheduler_db_session
    execute = scheduler.execute
    try:
        scheduler._scheduler_db_session = lambda immediate=False: FakeSession()
        scheduler.execute = fake_execute
        result = scheduler.release_municipality_for_quota_pause(
            "4305108",
            "lease-123",
            "Todos os buscadores indisponíveis",
        )
    finally:
        scheduler._scheduler_db_session = scheduler_session
        scheduler.execute = execute

    assert result == expected
    assert "status = 'pending'" in captured["statement"]
    assert "attempts = CASE WHEN attempts > 0 THEN attempts - 1 ELSE 0 END" in captured["statement"]
    assert "status = 'running' AND lease_token = ?" in captured["statement"]
    assert captured["params"] == (
        "Todos os buscadores indisponíveis",
        captured["params"][1],
        "4305108",
        "lease-123",
    )
