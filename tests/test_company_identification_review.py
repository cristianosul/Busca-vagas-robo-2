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
    return repository.save_extracted_job(job, source_name="Página da fonte", source_url=url)


def test_unknown_company_is_added_to_separate_human_review_queue(isolated_repository):
    saved = save_extraction(
        isolated_repository,
        url="https://empresa.example/vagas/sem-empresa",
        title="Auxiliar administrativo",
    )

    result = sync_company_identification_review()
    pending = list_company_identification_reviews()

    assert result["created"] == 1
    assert result["pending_total"] == 1
    assert len(pending) == 1
    assert pending[0]["extracted_job_id"] == saved["id"]
    assert pending[0]["status"] == "pending"
    assert pending[0]["extracted_job"]["title"] == "Auxiliar administrativo"
    assert pending[0]["extracted_job"]["company"] is None
    assert pending[0]["extracted_job"]["application_urls"]
    assert isolated_repository.list_candidates() == []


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


def test_placeholder_company_that_was_saved_as_complete_is_still_queued(isolated_repository):
    saved = save_extraction(
        isolated_repository,
        url="https://empresa.example/vagas/confidencial",
        title="Auxiliar de produção",
        company="Empresa Confidencial",
    )
    assert saved["status"] == "complete"

    result = sync_company_identification_review()

    assert result["created"] == 1
    assert len(list_company_identification_reviews()) == 1


def test_list_is_read_only_and_does_not_create_review_table(isolated_repository):
    with isolated_repository.db_session() as conn:
        before = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            ("company_identification_review",),
        ).fetchone()
    assert before is None

    assert list_company_identification_reviews() == []

    with isolated_repository.db_session() as conn:
        after = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            ("company_identification_review",),
        ).fetchone()
    assert after is None


def test_manual_resolution_updates_extraction_and_enqueues_safe_triage(isolated_repository):
    saved = save_extraction(
        isolated_repository,
        url="https://empresa.example/vagas/sem-empresa",
        title="Assistente de logística",
    )
    sync_company_identification_review()

    with pytest.raises(TypeError):
        mark_company_identification_resolved(saved["id"])

    assert mark_company_identification_resolved(
        saved["id"],
        company_name="Empresa Exemplo Ltda.",
        evidence_url="https://empresa.example/sobre",
        reviewed_by="revisao humana",
        note="Nome informado após conferência da página institucional.",
    ) is True
    assert mark_company_identification_resolved(
        saved["id"],
        company_name="Empresa Exemplo Ltda.",
        evidence_url="https://empresa.example/sobre",
        reviewed_by="revisao humana",
    ) is False

    resolved = list_company_identification_reviews(status="resolved")
    assert len(resolved) == 1
    assert resolved[0]["resolved_company"] == "Empresa Exemplo Ltda."
    assert resolved[0]["resolution_evidence_url"] == "https://empresa.example/sobre"
    assert resolved[0]["reviewed_by"] == "revisao humana"
    assert resolved[0]["original_company"] is None
    assert resolved[0]["triage_enqueued_at"]
    assert resolved[0]["extracted_job"]["company"] == "Empresa Exemplo Ltda."

    queue = isolated_repository.list_candidate_verification_queue(status="pending")
    assert len(queue) == 1
    assert queue[0]["extracted_job_id"] == saved["id"]
    # A triagem subsequente continua sendo revisão humana; a identificação não aprova.
    assert isolated_repository.list_candidates() == []


def test_manual_resolution_rejects_placeholder_company_and_non_https_evidence(isolated_repository):
    saved = save_extraction(
        isolated_repository,
        url="https://empresa.example/vagas/sem-empresa",
        title="Assistente comercial",
    )
    sync_company_identification_review()

    with pytest.raises(ValueError, match="nome real"):
        mark_company_identification_resolved(
            saved["id"], company_name="Empresa Confidencial",
            evidence_url="https://empresa.example/empresa", reviewed_by="revisor",
        )
    with pytest.raises(ValueError, match="HTTPS"):
        mark_company_identification_resolved(
            saved["id"], company_name="Empresa Exemplo",
            evidence_url="http://empresa.example", reviewed_by="revisor",
        )
    assert list_company_identification_reviews()  # Continua pendente.
    assert isolated_repository.list_candidates() == []


def test_completed_candidate_queue_is_reopened_after_manual_identification(isolated_repository):
    saved = save_extraction(
        isolated_repository,
        url="https://empresa.example/vagas/confidencial",
        title="Técnico de manutenção",
        company="Empresa Confidencial",
    )
    sync_company_identification_review()
    queue = isolated_repository.enqueue_candidate_verification(saved["id"])
    with isolated_repository.db_session(immediate=True) as conn:
        conn.execute(
            "UPDATE candidate_verification_queue SET status='completed', completed_at='2026-12-01T00:00:00+00:00' WHERE id=?",
            (queue["id"],),
        )

    assert mark_company_identification_resolved(
        saved["id"],
        company_name="Empresa Exemplo",
        evidence_url="https://empresa.example/sobre",
        reviewed_by="revisor",
    ) is True
    pending = isolated_repository.list_candidate_verification_queue(status="pending")
    assert len(pending) == 1
    assert pending[0]["id"] == queue["id"]
    assert pending[0]["attempts"] == 0


def test_sync_resolves_only_after_company_appears_in_complete_extraction(isolated_repository):
    url = "https://empresa.example/vagas/retorno"
    saved = save_extraction(
        isolated_repository,
        url=url,
        title="Técnico de manutenção",
    )
    sync_company_identification_review()
    assert len(list_company_identification_reviews()) == 1

    save_extraction(
        isolated_repository,
        url=url,
        title="Técnico de manutenção",
        company="Empresa Exemplo",
    )
    result = sync_company_identification_review()

    assert result["resolved_from_extraction"] == 1
    assert list_company_identification_reviews() == []
    resolved = list_company_identification_reviews(status="resolved")
    assert len(resolved) == 1
    assert resolved[0]["resolved_company"] == "Empresa Exemplo"
    assert resolved[0]["resolution_method"] == "source_extraction"
    assert resolved[0]["extracted_job"]["company"] == "Empresa Exemplo"
    assert saved["id"] == resolved[0]["extracted_job_id"]


def test_invalid_status_and_limit_are_rejected(isolated_repository):
    with pytest.raises(ValueError):
        list_company_identification_reviews(status="approved")
    with pytest.raises(ValueError):
        list_company_identification_reviews(limit=0)
