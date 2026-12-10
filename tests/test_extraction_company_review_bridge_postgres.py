"""Valida a ponte de identificação de empresa em PostgreSQL temporário."""
from __future__ import annotations

import os
import uuid

import pytest

from app import repository as repo
from app.company_identification_bridge import sync_company_identification_review_for_job
from app.company_identification_review import (
    ensure_company_review_table,
    list_company_identification_reviews,
)
from app.models import ExtractedJobData


@pytest.fixture
def postgres_repository(monkeypatch):
    database_url = os.getenv("TEST_DATABASE_URL", "").strip()
    if not database_url:
        pytest.skip("TEST_DATABASE_URL não configurada; PostgreSQL temporário indisponível.")

    psycopg = pytest.importorskip("psycopg")
    from psycopg import sql
    from psycopg.rows import dict_row

    schema = f"extraction_company_bridge_{uuid.uuid4().hex}"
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
    ensure_company_review_table()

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


def save_extraction(repository, *, company=None):
    job = ExtractedJobData(
        title="Auxiliar administrativo",
        company=company,
        description="Atividades administrativas, organização de documentos e atendimento ao público.",
        application_urls=["https://empresa.example/candidatar/pg-123"],
        page_url="https://empresa.example/vagas/pg-123",
        extraction_method="html_fallback",
    )
    return repository.save_extracted_job(
        job,
        source_name="Página da fonte",
        source_url="https://empresa.example/carreiras",
    )


def test_postgres_bridge_sends_missing_company_to_human_review(postgres_repository):
    saved = save_extraction(postgres_repository)

    result = sync_company_identification_review_for_job(saved["id"])

    assert result == "pending"
    pending = list_company_identification_reviews()
    assert len(pending) == 1
    assert pending[0]["extracted_job_id"] == saved["id"]
    assert pending[0]["extracted_job"]["company"] is None
    assert postgres_repository.list_candidates() == []


def test_postgres_bridge_reconciles_pending_item_when_source_later_names_company(
    postgres_repository,
):
    saved = save_extraction(postgres_repository)
    assert sync_company_identification_review_for_job(saved["id"]) == "pending"

    save_extraction(postgres_repository, company="Empresa Exemplo Ltda.")
    result = sync_company_identification_review_for_job(saved["id"])

    assert result == "resolved"
    assert list_company_identification_reviews() == []
    resolved = list_company_identification_reviews(status="resolved")
    assert len(resolved) == 1
    assert resolved[0]["resolved_company"] == "Empresa Exemplo Ltda."
    assert resolved[0]["resolution_method"] == "source_extraction"
    assert resolved[0]["reviewed_by"] is None
    assert "não foi verificada" in resolved[0]["resolution_note"]
