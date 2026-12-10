from types import SimpleNamespace

import pytest

from app import extraction_worker as worker
from app import repository as repo
from app.candidate_triage_worker import run_worker as run_candidate_triage
from app.company_identification_review import list_company_identification_reviews
from app.models import ExtractedJobData


PAGE_URL = "https://empresa.example/vagas/sem-empresa"


@pytest.fixture
def isolated_repository(tmp_path, monkeypatch):
    monkeypatch.setattr(repo, "DATABASE_URL", "")
    monkeypatch.setattr(repo, "DB_PATH", tmp_path / "extraction-company-review.db")
    repo.init_db()
    return repo


def _claim(repository):
    discovery = repository.save_discovery_result(
        municipality_code="4305108",
        municipality_name="Caxias do Sul",
        state="RS",
        category="job_search",
        query="auxiliar administrativo",
        normalized_url=PAGE_URL,
        result={
            "title": "Contratando Auxiliar administrativo - Caxias do Sul/RS",
            "url": PAGE_URL,
            "snippet": "Vaga para auxiliar administrativo em Caxias do Sul, RS. Envie seu currículo.",
        },
    )
    repository.enqueue_extraction(discovery["id"])
    return repository.claim_next_extraction()


def _job(company=None):
    return ExtractedJobData(
        title="Auxiliar administrativo",
        company=company,
        description="Atividades administrativas, organização de documentos e atendimento ao público.",
        application_urls=["https://empresa.example/candidatar/123"],
        page_url=PAGE_URL,
        extraction_method="html_fallback",
    )


def _run_extraction(repository, monkeypatch, job):
    claimed = _claim(repository)
    monkeypatch.setattr(
        worker,
        "fetch_job_page",
        lambda _url: SimpleNamespace(html="<html><body>vaga</body></html>", final_url=PAGE_URL),
    )
    monkeypatch.setattr(worker, "extract_jobs_from_html", lambda *_args, **_kwargs: [job])
    monkeypatch.setattr(worker, "enrich_jobs_from_ats_html", lambda _html, _url, jobs, **_kwargs: jobs)
    monkeypatch.setattr(
        worker,
        "diagnose_extraction",
        lambda _html, _jobs: {"status": "extracted", "reason": "fixture"},
    )
    return worker.process_claimed_extraction(claimed)


def test_new_extraction_without_company_enters_identification_queue_and_not_candidate_queue(
    isolated_repository, monkeypatch
):
    outcome = _run_extraction(isolated_repository, monkeypatch, _job())

    assert outcome["status"] == "completed"
    assert outcome["company_review_pending"] == 1
    reviews = list_company_identification_reviews()
    assert len(reviews) == 1
    assert reviews[0]["status"] == "pending"
    assert reviews[0]["extracted_job"]["company"] is None

    triage = run_candidate_triage(batch_size=1, enqueue_limit=10, stale_after_seconds=0)
    assert triage.claimed == 0
    assert isolated_repository.list_candidates() == []
    assert isolated_repository.list_candidate_verification_queue() == []


def test_new_extraction_with_placeholder_company_enters_identification_queue(
    isolated_repository, monkeypatch
):
    outcome = _run_extraction(
        isolated_repository, monkeypatch, _job("Empresa Confidencial")
    )

    assert outcome["status"] == "completed"
    assert outcome["company_review_pending"] == 1
    reviews = list_company_identification_reviews()
    assert len(reviews) == 1
    assert reviews[0]["extracted_job"]["company"] == "Empresa Confidencial"


def test_new_extraction_with_named_company_does_not_enter_missing_company_queue(
    isolated_repository, monkeypatch
):
    outcome = _run_extraction(
        isolated_repository, monkeypatch, _job("Empresa Exemplo Ltda.")
    )

    assert outcome["status"] == "completed"
    assert outcome["company_review_pending"] == 0
    assert list_company_identification_reviews() == []
