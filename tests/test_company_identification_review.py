import json

import pytest

from app import repository as repo
from app.company_identification_review import (
    list_company_identification_reviews,
    mark_company_identification_resolved,
    sync_company_identification_review,
)
from app.models import ExtractedJobData


@pytest.fixture
def isolated_repository(tmp_path, monkeypatch):
    monkeypatch.setattr(repo, "DATABASE_URL", "")
    monkeypatch.setattr(repo, "DB_PATH", tmp_path / "company-review.db")
    repo.init_db()
    return repo


def save_extraction(repository, *, url, title, company=None):
    job = ExtractedJobData(
        title=title,
        company=company,
        description="Descrição completa da oportunidade e das atividades.",
        application_urls=["https://empresa.example/candidatar/123"],
        page_url=url,
        extraction_method="html_fallback",
    )
    return repository.save_extracted_job(job)


def test_unknown_company_is_added_to_separate_human_review_queue(isolated_repository):
    saved = save_extraction(
        isolated_repository,
        url="https://empresa.example/vagas/sem-empresa",
        title="Auxiliar administrativo",
        company=None,
    )

    result = sync_company_identification_review()
    pending = list_company_identification_reviews()

    assert result["created"] == 1
    assert len(pending) == 1
    assert pending[0]["extracted_job_id"] == saved["id"]
    assert pending[0]["status"] == "pending"
    assert pending[0]["extracted_job"]["title"] == "Auxiliar administrativo"
    assert pending[0]["extracted_job"]["company"] is None
    assert pending[0]["extracted_job"]["application_urls"]


def test_sync_is_idempotent_and_does_not_duplicate_review_items(isolated_repository):
    save_extraction(
        isolated_repository,
        url="https://empresa.example/vagas/sem-empresa",
        title="Operador de produção",
        company="",
    )

    first = sync_company_identification_review()
    second = sync_company_identification_review()

    assert first["created"] == 1
    assert second["created"] == 0
    assert len(list_company_identification_reviews()) == 1


def test_generic_title_is_not_added_to_company_review_queue(isolated_repository):
    save_extraction(
        isolated_repository,
        url="https://empresa.example/vagas/lista",
        title="Vagas de emprego",
        company=None,
    )

    result = sync_company_identification_review()

    assert result["created"] == 0
    assert list_company_identification_reviews() == []


def test_known_company_is_not_added_to_company_review_queue(isolated_repository):
    save_extraction(
        isolated_repository,
        url="https://empresa.example/vagas/123",
        title="Analista de sistemas",
        company="Empresa Exemplo",
    )

    result = sync_company_identification_review()

    assert result["created"] == 0
    assert list_company_identification_reviews() == []


def test_manual_resolution_changes_only_review_status(isolated_repository):
    saved = save_extraction(
        isolated_repository,
        url="https://empresa.example/vagas/sem-empresa",
        title="Assistente de logística",
        company=None,
    )
    sync_company_identification_review()

    assert mark_company_identification_resolved(saved["id"]) is True
    assert mark_company_identification_resolved(saved["id"]) is False
    assert list_company_identification_reviews(status="pending") == []
    resolved = list_company_identification_reviews(status="resolved")
    assert len(resolved) == 1
    assert resolved[0]["extracted_job"]["company"] is None


def test_invalid_status_and_limit_are_rejected(isolated_repository):
    with pytest.raises(ValueError):
        list_company_identification_reviews(status="approved")
    with pytest.raises(ValueError):
        list_company_identification_reviews(limit=0)
