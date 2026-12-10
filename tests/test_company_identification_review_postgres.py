"""Testes da fila de identificação executados em PostgreSQL isolado."""
from __future__ import annotations

import os
import uuid

import pytest

from app import repository as repo
from app.company_identification_review import (
    list_company_identification_reviews,
    mark_company_identification_resolved,
    sync_company_identification_review,
)
from app.models import ExtractedJobData


@pytest.fixture
def postgres_repository(monkeypatch):
    database_url = os.getenv("TEST_DATABASE_URL", "").strip()
    if not database_url:
        pytest.skip("TEST_DATABASE_URL não configurada; PostgreSQL isolado não disponível.")

    psycopg = pytest.importorskip("psycopg")
    from psycopg import sql
    from psycopg.rows import dict_row

    schema = f"company_review_test_{uuid.uuid4().hex}"
    admin = psycopg.connect(database_url, sslmode="disable", connect_timeout=10)
    admin.autocommit = True
    try:
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    finally:
        admin.close()

    def isolated_connect():
        return psycopg.connect(
            database_url,
            sslmode="disable",
            connect_timeout=10,
            options=f"-c search_path={schema}",
            row_factory=dict_row,
        )

    monkeypatch.setattr(repo, "DATABASE_URL", database_url)
    monkeypatch.setattr(repo, "connect", isolated_connect)
    repo.init_db()

    try:
        yield repo
    finally:
        cleanup = psycopg.connect(database_url, sslmode="disable", connect_timeout=10)
        cleanup.autocommit = True
        try:
            cleanup.execute(
                sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema))
            )
        finally:
            cleanup.close()


def save_extraction(repository, *, url, title, company=None):
    job = ExtractedJobData(
        title=title,
        company=company,
        description="Descrição completa da oportunidade e das atividades.",
        application_urls=["https://empresa.example/candidatar/123"],
        page_url=url,
        extraction_method="html_fallback",
    )
    return repository.save_extracted_job(
        job, source_name="Página da fonte", source_url=url
    )


def test_postgres_review_table_sync_is_idempotent_and_list_is_read_only(postgres_repository):
    saved = save_extraction(
        postgres_repository,
        url="https://empresa.example/vagas/postgres-sem-empresa",
        title="Auxiliar administrativo",
    )

    assert list_company_identification_reviews() == []
    with postgres_repository.db_session() as conn:
        before = postgres_repository.execute(
            conn,
            """SELECT 1 FROM information_schema.tables
               WHERE table_schema = current_schema()
                 AND table_name = ?""",
            ("company_identification_review",),
        ).fetchone()
    assert before is None

    first = sync_company_identification_review()
    second = sync_company_identification_review()
    pending = list_company_identification_reviews()

    assert first == {"created": 1, "resolved_from_extraction": 0, "pending_total": 1}
    assert second == {"created": 0, "resolved_from_extraction": 0, "pending_total": 1}
    assert len(pending) == 1
    assert pending[0]["extracted_job_id"] == saved["id"]
    assert pending[0]["extracted_job"]["company"] is None


def test_postgres_placeholder_company_saved_as_complete_is_queued(postgres_repository):
    saved = save_extraction(
        postgres_repository,
        url="https://empresa.example/vagas/postgres-confidencial",
        title="Operador de produção",
        company="Empresa Confidencial",
    )
    assert saved["status"] == "complete"

    result = sync_company_identification_review()
    pending = list_company_identification_reviews()

    assert result["created"] == 1
    assert result["pending_total"] == 1
    assert len(pending) == 1
    assert pending[0]["extracted_job_id"] == saved["id"]


def test_postgres_manual_resolution_updates_extraction_and_enqueues_review(postgres_repository):
    saved = save_extraction(
        postgres_repository,
        url="https://empresa.example/vagas/postgres-resolucao",
        title="Assistente de logística",
    )
    sync_company_identification_review()

    assert mark_company_identification_resolved(
        saved["id"],
        company_name="Empresa Exemplo Ltda.",
        evidence_url="https://empresa.example/sobre",
        reviewed_by="revisao humana",
        note="Identificação conferida manualmente.",
    ) is True

    resolved = list_company_identification_reviews(status="resolved")
    queue = postgres_repository.list_candidate_verification_queue(status="pending")

    assert len(resolved) == 1
    assert resolved[0]["resolved_company"] == "Empresa Exemplo Ltda."
    assert resolved[0]["reviewed_by"] == "revisao humana"
    assert resolved[0]["triage_enqueued_at"]
    assert resolved[0]["extracted_job"]["company"] == "Empresa Exemplo Ltda."
    assert len(queue) == 1
    assert queue[0]["extracted_job_id"] == saved["id"]
    assert postgres_repository.list_candidates() == []


def test_postgres_sync_resolves_pending_only_when_complete_extraction_has_company(postgres_repository):
    url = "https://empresa.example/vagas/postgres-retorno"
    saved = save_extraction(
        postgres_repository,
        url=url,
        title="Técnico de manutenção",
    )
    sync_company_identification_review()
    assert len(list_company_identification_reviews()) == 1

    save_extraction(
        postgres_repository,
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
    assert resolved[0]["extracted_job_id"] == saved["id"]
