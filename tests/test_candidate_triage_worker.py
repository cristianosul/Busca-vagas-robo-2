"""Testes SQLite isolados da transformação de extrações em candidatas de revisão."""

from datetime import datetime, timedelta, timezone

import pytest

from app import candidate_triage_worker as worker
from app import repository as repo
from app.models import ExtractedJobData


BASE_URL = "https://empresa.example/vagas/123"


@pytest.fixture
def isolated_repository(tmp_path, monkeypatch):
    monkeypatch.setattr(repo, "DATABASE_URL", "")
    monkeypatch.setattr(repo, "DB_PATH", tmp_path / "candidate-triage.db")
    repo.init_db()
    monkeypatch.delenv("PUBLISHING_ENABLED", raising=False)
    return repo


def add_extraction(repository, *, url=BASE_URL, **overrides):
    data = {
        "title": "Auxiliar administrativo",
        "company": "Empresa Exemplo",
        "description": "Atividades administrativas, organização de documentos e atendimento aos clientes.",
        "requirements": "Ensino médio completo e conhecimento básico de informática.",
        "location": "Caxias do Sul, RS, Brasil",
        "mode": "Presencial",
        "employment_type": "Efetivo (CLT)",
        "date_posted": "2026-12-01",
        "valid_through": "2026-12-31",
        "application_urls": ["https://empresa.example/candidatar/123"],
        "page_url": url,
        "extraction_method": "json-ld",
        "structured_data_found": True,
        "missing_fields": [],
        "warnings": [],
        "job_url": url,
    }
    data.update(overrides)
    discovery = repository.save_discovery_result(
        municipality_code="4305108",
        municipality_name="Caxias do Sul",
        state="RS",
        category="job_search",
        query="auxiliar administrativo",
        normalized_url=url,
        result={
            "title": "Contratando auxiliar administrativo",
            "url": url,
            "snippet": "Vaga em Caxias do Sul/RS.",
        },
    )
    saved = repository.save_extracted_job(
        ExtractedJobData(**data),
        discovery_result_id=discovery["id"],
        source_name="Página oficial",
        source_url="https://empresa.example/carreiras",
    )
    return saved


def enqueue_and_claim(repository, *, url=BASE_URL, **overrides):
    saved = add_extraction(repository, url=url, **overrides)
    repository.enqueue_candidate_verification(saved["id"])
    claimed = repository.claim_next_candidate_verification()
    return claimed, saved


def test_worker_creates_candidate_in_review_with_zero_evidence(
    isolated_repository,
):
    claimed, _ = enqueue_and_claim(isolated_repository)

    outcome = worker.process_claimed_candidate_verification(claimed)

    assert outcome["status"] == "completed"
    assert outcome["candidate_status"] == "review"
    assert outcome["score"] == 0
    candidates = isolated_repository.list_candidates()
    assert len(candidates) == 1
    candidate = candidates[0]
    assert candidate["title"] == "Auxiliar administrativo"
    assert candidate["company"] == "Empresa Exemplo"
    assert candidate["application_url"] == "https://empresa.example/candidatar/123"
    assert candidate["status"] == "review"
    assert candidate["score"] == 0
    assert all(
        candidate["evidence"][key] is False
        for key in (
            "company_verified",
            "original_page_verified",
            "application_link_verified",
            "job_content_verified",
            "date_verified",
        )
    )
    assert len(candidate["evidence"]["evidence_records"]) == 5
    assert {item["result"] for item in candidate["evidence"]["evidence_records"]} == {"inconclusive"}
    assert isolated_repository.list_candidate_verification_queue(status="completed")[0]["id"] == claimed["id"]


def test_candidate_is_reviewed_when_application_link_and_location_are_missing(
    isolated_repository,
):
    claimed, _ = enqueue_and_claim(
        isolated_repository,
        application_urls=[],
        location=None,
        date_posted=None,
        valid_through=None,
    )

    outcome = worker.process_claimed_candidate_verification(claimed)

    assert outcome["candidate_status"] == "review"
    candidate = isolated_repository.list_candidates()[0]
    assert candidate["application_url"] is None
    assert "location" in candidate["missing_fields"]
    warning_text = " ".join(candidate["extraction_warnings"])
    assert "Localidade" in warning_text
    assert "link de candidatura" in warning_text
    assert "Data de publicação" in warning_text


def test_wrong_extracted_city_is_flagged_but_not_auto_rejected(isolated_repository):
    claimed, _ = enqueue_and_claim(
        isolated_repository,
        location="Piracicaba, SP, Brasil",
        url="https://empresa.example/vagas/piracicaba",
    )

    outcome = worker.process_claimed_candidate_verification(claimed)

    assert outcome["candidate_status"] == "review"
    candidate = isolated_repository.list_candidates()[0]
    assert candidate["status"] == "review"
    assert any("diferente do município" in item for item in candidate["extraction_warnings"])


def test_placeholder_company_does_not_become_candidate_and_queue_is_completed(
    isolated_repository,
):
    claimed, _ = enqueue_and_claim(
        isolated_repository,
        company="Empresa Confidencial",
    )

    outcome = worker.process_claimed_candidate_verification(claimed)

    assert outcome["status"] == "skipped"
    assert any("confidencial" in reason for reason in outcome["reasons"])
    assert isolated_repository.list_candidates() == []
    assert isolated_repository.list_candidate_verification_queue(status="completed")[0]["id"] == claimed["id"]


def test_generic_page_title_does_not_become_candidate(isolated_repository):
    claimed, _ = enqueue_and_claim(
        isolated_repository,
        title="Vagas de emprego",
        url="https://empresa.example/vagas/lista",
    )

    outcome = worker.process_claimed_candidate_verification(claimed)

    assert outcome["status"] == "skipped"
    assert isolated_repository.list_candidates() == []


def test_run_worker_processes_only_requested_batch(isolated_repository, monkeypatch):
    add_extraction(isolated_repository, url="https://empresa.example/vagas/1")
    add_extraction(isolated_repository, url="https://empresa.example/vagas/2")
    initialized = []
    monkeypatch.setattr(worker, "init_db", lambda: initialized.append(True))

    summary = worker.run_worker(batch_size=1, enqueue_limit=10)

    assert initialized == [True]
    assert summary.enqueued == 2
    assert summary.claimed == 1
    assert summary.completed == 1
    assert summary.created == 1
    assert summary.failed == 0
    assert len(isolated_repository.list_candidate_verification_queue(status="pending")) == 1
    assert len(isolated_repository.list_candidates()) == 1


def test_worker_refuses_to_run_when_publication_flag_is_enabled(
    isolated_repository, monkeypatch
):
    monkeypatch.setenv("PUBLISHING_ENABLED", "true")
    monkeypatch.setattr(worker, "init_db", lambda: pytest.fail("não deveria acessar o banco"))

    with pytest.raises(RuntimeError, match="deve permanecer false"):
        worker.run_worker()


@pytest.mark.parametrize(
    "kwargs",
    [
        {"batch_size": 0},
        {"batch_size": 101},
        {"enqueue_limit": 0},
        {"enqueue_limit": 5001},
        {"max_attempts": 0},
        {"lease_seconds": 0},
        {"retry_delay_seconds": 0},
        {"stale_after_seconds": -1},
    ],
)
def test_worker_rejects_invalid_limits(kwargs):
    with pytest.raises(ValueError):
        worker.run_worker(**kwargs)


def test_parse_datetime_accepts_iso_date_and_timezone():
    assert worker._parse_datetime("2026-12-01").isoformat() == "2026-12-01T00:00:00+00:00"
    assert worker._parse_datetime("2026-12-01T12:30:00Z").isoformat() == "2026-12-01T12:30:00+00:00"
    assert worker._parse_datetime("data incerta") is None


def test_full_manual_pipeline_extracts_then_creates_review_candidate(
    isolated_repository, monkeypatch
):
    from types import SimpleNamespace
    from app import extraction_worker

    url = "https://empresa.example/vagas/pipeline-1"
    isolated_repository.save_discovery_result(
        municipality_code="4305108",
        municipality_name="Caxias do Sul",
        state="RS",
        category="job_search",
        query="auxiliar administrativo",
        normalized_url=url,
        result={
            "title": "Contratando auxiliar administrativo",
            "url": url,
            "snippet": "Vaga em Caxias do Sul/RS. Envie seu currículo.",
        },
    )
    html = '''
    <html><head>
      <script type="application/ld+json">
      {
        "@context": "https://schema.org",
        "@type": "JobPosting",
        "title": "Auxiliar administrativo",
        "description": "Atividades administrativas, organização de documentos e atendimento ao público.",
        "datePosted": "2026-12-01",
        "validThrough": "2026-12-31",
        "hiringOrganization": {"@type": "Organization", "name": "Empresa Exemplo"},
        "jobLocation": {"@type": "Place", "address": {"addressLocality": "Caxias do Sul", "addressRegion": "RS", "addressCountry": "BR"}},
        "applicationUrl": "https://empresa.example/candidatar/pipeline-1",
        "url": "https://empresa.example/vagas/pipeline-1"
      }
      </script>
    </head><body><h1>Auxiliar administrativo</h1></body></html>
    '''
    monkeypatch.setattr(
        extraction_worker,
        "fetch_job_page",
        lambda requested_url: SimpleNamespace(html=html, final_url=requested_url),
    )

    extraction_summary = extraction_worker.run_worker(
        batch_size=1,
        enqueue_limit=10,
        stale_after_seconds=0,
    )
    triage_summary = worker.run_worker(
        batch_size=1,
        enqueue_limit=10,
        stale_after_seconds=0,
    )

    assert extraction_summary.claimed == 1
    assert extraction_summary.completed == 1
    assert extraction_summary.extracted == 1
    assert triage_summary.claimed == 1
    assert triage_summary.created == 1
    candidate = isolated_repository.list_candidates()[0]
    assert candidate["status"] == "review"
    assert candidate["score"] == 0
    assert candidate["company"] == "Empresa Exemplo"
    assert candidate["application_url"] == "https://empresa.example/candidatar/pipeline-1"
    assert all(
        candidate["evidence"][criterion] is False
        for criterion in (
            "company_verified", "original_page_verified", "application_link_verified",
            "job_content_verified", "date_verified",
        )
    )
