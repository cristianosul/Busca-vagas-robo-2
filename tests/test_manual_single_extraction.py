from app import manual_single_extraction as manual


def test_run_single_extraction_targets_only_requested_discovery(monkeypatch):
    events = []
    claimed = {
        "id": 77,
        "discovery_result_id": 2221,
        "discovery_result": {"id": 2221},
    }

    monkeypatch.setattr(manual, "init_db", lambda: events.append("init"))
    monkeypatch.setattr(
        manual,
        "enqueue_single_extraction",
        lambda discovery_result_id, max_attempts: (
            events.append(("enqueue", discovery_result_id, max_attempts))
            or {"id": 77, "discovery_result_id": discovery_result_id, "created": True}
        ),
    )
    monkeypatch.setattr(
        manual,
        "claim_next_extraction",
        lambda lease_seconds, discovery_result_id: (
            events.append(("claim", lease_seconds, discovery_result_id))
            or claimed
        ),
    )
    monkeypatch.setattr(
        manual,
        "process_claimed_extraction",
        lambda task, retry_delay_seconds: (
            events.append(("process", task["id"], retry_delay_seconds))
            or {
                "status": "completed",
                "extracted_count": 1,
                "extraction_ids": [501],
                "diagnostic": {"status": "extracted"},
            }
        ),
    )

    result = manual.run_single_extraction(2221)

    assert result["status"] == "completed"
    assert result["discovery_result_id"] == 2221
    assert result["queue_id"] == 77
    assert result["extracted_count"] == 1
    assert events == [
        "init",
        ("enqueue", 2221, manual.MAX_ATTEMPTS),
        ("claim", manual.LEASE_SECONDS, 2221),
        ("process", 77, 300),
    ]


def test_run_single_extraction_stops_when_target_cannot_be_claimed(monkeypatch):
    events = []
    monkeypatch.setattr(manual, "init_db", lambda: None)
    monkeypatch.setattr(
        manual,
        "enqueue_single_extraction",
        lambda discovery_result_id, max_attempts: {
            "id": 77,
            "discovery_result_id": discovery_result_id,
            "created": True,
        },
    )
    monkeypatch.setattr(
        manual,
        "claim_next_extraction",
        lambda lease_seconds, discovery_result_id: None,
    )
    monkeypatch.setattr(
        manual,
        "process_claimed_extraction",
        lambda *args, **kwargs: events.append("must-not-run"),
    )

    try:
        manual.run_single_extraction(2221)
    except RuntimeError as exc:
        assert "Nenhuma outra tarefa" in str(exc)
    else:
        raise AssertionError("Era esperado interromper sem processar outra tarefa.")
    assert events == []


def test_run_single_extraction_rejects_invalid_ids():
    for invalid in (0, -1, True, "2221"):
        try:
            manual.run_single_extraction(invalid)
        except ValueError:
            pass
        else:
            raise AssertionError(f"ID inválido aceito: {invalid!r}")
