"""Testes do executor direcionado de uma fonte oficial no D5."""
import json
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from app import official_list_targeted_worker as targeted
from app import official_list_worker as worker


SOURCE_URL = "https://www.sedepe.pe.gov.br/vaga-de-emprego"


def test_loader_rejects_non_government_url_before_database_access():
    with pytest.raises(ValueError, match=r"\.gov\.br"):
        targeted.load_target_discovery("https://example.com/vagas.pdf")


def test_loader_selects_one_exact_official_discovery(monkeypatch):
    row = {
        "id": 14,
        "municipality_code": "2611606",
        "municipality_name": "Recife",
        "state": "PE",
        "category": "municipality:PE",
        "query": "vagas SINE Recife PE",
        "normalized_url": SOURCE_URL,
        "result_json": json.dumps(
            {
                "title": "Vaga de Emprego - Sedepe",
                "url": SOURCE_URL,
                "snippet": (
                    "A SEDEPE disponibiliza diariamente vagas de emprego. "
                    "As listas são atualizadas diariamente."
                ),
            }
        ),
        "last_seen_at": "2026-12-04T16:37:08.282998+00:00",
    }
    monkeypatch.setattr(targeted, "connect", lambda: nullcontext(object()))
    monkeypatch.setattr(targeted, "execute", lambda *_args: SimpleNamespace(fetchone=lambda: row))
    monkeypatch.setattr(worker, "init_db", lambda: None)
    monkeypatch.setattr(worker, "_is_official_list_discovery", lambda _item: True)

    selected = targeted.load_target_discovery(SOURCE_URL)

    assert selected["id"] == 14
    assert selected["normalized_url"] == SOURCE_URL
    assert selected["state"] == "PE"
    assert selected["result"]["title"] == "Vaga de Emprego - Sedepe"


def test_runner_fixes_limits_and_restores_original_loader(monkeypatch):
    summary = SimpleNamespace(
        sources_eligible=1,
        documents_found=1,
        documents_processed=1,
        listings_saved=107,
        listings_stale=0,
        listings_location_mismatch=0,
        failed=0,
    )
    captured = {}
    original_loader = worker._load_discoveries

    monkeypatch.setenv("DATABASE_URL", "postgresql://d5-test")
    monkeypatch.setenv("PUBLISHING_ENABLED", "false")
    monkeypatch.setattr(
        targeted,
        "load_target_discovery",
        lambda _url: {"id": 14, "normalized_url": SOURCE_URL},
    )

    def fake_run_worker(**kwargs):
        captured.update(kwargs)
        return summary

    monkeypatch.setattr(worker, "run_worker", fake_run_worker)

    result = targeted.run_targeted_worker(source_url=SOURCE_URL)

    assert result is summary
    assert captured == {
        "source_limit": 1,
        "max_documents_per_source": 1,
        "stale_after_days": 14,
    }
    assert worker._load_discoveries is original_loader


def test_runner_refuses_when_publication_is_enabled(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://d5-test")
    monkeypatch.setenv("PUBLISHING_ENABLED", "true")
    with pytest.raises(RuntimeError, match="false"):
        targeted.run_targeted_worker(source_url=SOURCE_URL)
