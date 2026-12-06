"""Integração PostgreSQL temporário para a proteção da extraction_queue.

Nunca usa DATABASE_URL de produção. Exige TEST_DATABASE_URL local e cria
um schema exclusivo por teste, removido ao final.
"""

import os
import uuid
from urllib.parse import urlsplit

import psycopg
import pytest
from psycopg import sql
from psycopg.rows import dict_row

from app import repository


TEST_DATABASE_NAME = "busca_vagas_test"
ALLOWED_TEST_HOSTS = {"localhost", "127.0.0.1", "::1", "postgres"}


def _test_database_url():
    value = os.getenv("TEST_DATABASE_URL", "").strip()
    if not value:
        pytest.skip("TEST_DATABASE_URL não configurada; testes PostgreSQL ignorados.")
    try:
        parsed = urlsplit(value)
        hostname = (parsed.hostname or "").lower()
        database_name = parsed.path.lstrip("/")
        port = parsed.port
    except ValueError as exc:
        pytest.fail(f"TEST_DATABASE_URL inválida: {exc}")
    if parsed.scheme not in {"postgres", "postgresql"}:
        pytest.fail("TEST_DATABASE_URL deve usar PostgreSQL.")
    if hostname not in ALLOWED_TEST_HOSTS:
        pytest.fail("Por segurança, somente PostgreSQL local é permitido; Neon e URLs externas são bloqueados.")
    if port not in {None, 5432}:
        pytest.fail("O PostgreSQL de testes deve usar a porta 5432.")
    if parsed.query or parsed.fragment:
        pytest.fail("TEST_DATABASE_URL não pode conter parâmetros extras ou fragmentos.")
    if database_name != TEST_DATABASE_NAME:
        pytest.fail(f"O banco de testes deve se chamar '{TEST_DATABASE_NAME}'.")
    if not parsed.username or not parsed.password:
        pytest.fail("TEST_DATABASE_URL precisa informar usuário e senha.")
    return value


@pytest.fixture
def postgres_repository(monkeypatch):
    database_url = _test_database_url()
    schema_name = f"test_extraction_{uuid.uuid4().hex}"
    with psycopg.connect(
        database_url, sslmode="disable", connect_timeout=10, autocommit=True
    ) as admin_conn:
        admin_conn.execute(
            sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema_name))
        )

    def isolated_connect():
        return psycopg.connect(
            database_url,
            sslmode="disable",
            connect_timeout=10,
            row_factory=dict_row,
            options=f"-c search_path={schema_name}",
        )

    monkeypatch.setattr(repository, "DATABASE_URL", database_url)
    monkeypatch.setattr(repository, "connect", isolated_connect)
    try:
        repository.init_db()
        yield repository
    finally:
        with psycopg.connect(
            database_url, sslmode="disable", connect_timeout=10, autocommit=True
        ) as admin_conn:
            admin_conn.execute(
                sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(
                    sql.Identifier(schema_name)
                )
            )


def add_discovery(repo, *, code="4305108", city="Caxias do Sul", state="RS",
                  url="https://empresa.example/vagas/123", title=None, snippet=None):
    title = title or f"Contratando Auxiliar administrativo - {city}/{state}"
    snippet = snippet or f"Vaga para auxiliar administrativo em {city}, {state}. Envie seu currículo e confira os requisitos."
    return repo.save_discovery_result(
        municipality_code=code,
        municipality_name=city,
        state=state,
        category=f"municipality:{state}",
        query=f"vagas {city} {state}",
        normalized_url=url,
        result={"provider": "tavily", "title": title, "url": url, "snippet": snippet},
    )


def insert_legacy_pending(repo, discovery, *, available_at=None):
    now = available_at or repo.utc_now()
    with repo.db_session(immediate=True) as conn:
        row = repo.execute(
            conn,
            """INSERT INTO extraction_queue (
                discovery_result_id, normalized_url, status, attempts,
                max_attempts, available_at, created_at, updated_at
            ) VALUES (?, ?, 'pending', 0, 5, ?, ?, ?)
            RETURNING id""",
            (discovery["id"], discovery["normalized_url"], now, now, now),
        ).fetchone()
    return row["id"]


def test_postgres_claim_blocks_five_legacy_false_positives_without_attempts(
    postgres_repository,
):
    repo = postgres_repository
    cases = [
        {
            "code": "2911600", "city": "Governador Mangabeira", "state": "BA",
            "url": "https://www.infojobs.com.br/vagas-de-gerente-relacionamento-pj-em-governador-mangabeira,-ba.aspx",
            "title": "Vagas de Emprego de Gerente de Relacionamento PJ em Governador Mangabeira - BA",
            "snippet": "PJ em Governador Mangabeira - BA Relevantes Recentes Próximas",
        },
        {
            "code": "2908903", "city": "Coração de Maria", "state": "BA",
            "url": "https://empregos.com.br/vagas/oportunidades-em-coracao-de-maria-ba",
            "title": "152 vagas de emprego em Coração de Maria, BA",
            "snippet": "Coração de Maria, BA Até Distância Salário Tipo de vaga",
        },
        {
            "code": "2908507", "city": "Conceição do Jacuípe", "state": "BA",
            "url": "https://www.agazeta.com.br/concursos-e-empregos/empregos/sines-abrem-1541-vagas-de-emprego-e-estagio-no-es-1221",
            "title": "Sines abrem 1.541 vagas de emprego e estágio no ES",
            "snippet": "SINE DA SERRA Como se candidatar",
        },
        {
            "code": "1600055", "city": "Serra do Navio", "state": "AP",
            "url": "https://www.bne.com.br/vagas-de-emprego-em-serra-do-navio-ap",
            "title": "Vagas de emprego em Serra do Navio / AP",
            "snippet": "Abrir Vaga Vaga De Atendente Comercial",
        },
        {
            "code": "1600154", "city": "Pedra Branca do Amapari", "state": "AP",
            "url": "https://www.agazeta.com.br/empregos/sines-contratam-para-1732-vagas-de-emprego-no-espirito-santo-0521",
            "title": "Sines contratam para 1.732 vagas de emprego no Espírito Santo",
            "snippet": "As agências do Sine abrem a semana com 1.732 oportunidades no Espírito Santo",
        },
    ]
    saved = []
    queued_ids = []
    for case in cases:
        discovery = add_discovery(
            repo, code=case["code"], city=case["city"], state=case["state"],
            url=case["url"], title=case["title"], snippet=case["snippet"],
        )
        saved.append(discovery)
        queued_ids.append(insert_legacy_pending(repo, discovery))

    assert repo.claim_next_extraction() is None

    queue = repo.list_extraction_queue(limit=20)
    assert {row["id"] for row in queue} == set(queued_ids)
    assert all(row["status"] == "failed" for row in queue)
    assert all(row["attempts"] == 0 for row in queue)
    assert all(row["lease_expires_at"] is None for row in queue)
    assert all("revalidação de elegibilidade" in row["last_error"] for row in queue)
    with repo.db_session() as conn:
        lease_rows = repo.execute(
            conn,
            "SELECT id, lease_token FROM extraction_queue WHERE id = ANY(?)",
            (queued_ids,),
        ).fetchall()
    assert all(row["lease_token"] is None for row in lease_rows)

    raw = repo.list_discovery_results(limit=20)
    assert {row["id"] for row in raw} == {item["id"] for item in saved}
    assert len(raw) == 5


def test_postgres_claim_skips_invalid_legacy_task_and_claims_next_valid_task(
    postgres_repository,
):
    repo = postgres_repository
    invalid = add_discovery(
        repo,
        url="https://www.agazeta.com.br/empregos/sines-contratam-vagas-no-espirito-santo",
        title="Sines contratam para 1.732 vagas no Espírito Santo",
        snippet="As agências do Sine abrem oportunidades no Espírito Santo.",
    )
    valid = add_discovery(
        repo,
        url="https://empresa.example/vagas/validada",
        title="Contratando Auxiliar administrativo - Caxias do Sul/RS",
        snippet="Vaga para auxiliar administrativo em Caxias do Sul, RS. Envie seu currículo.",
    )
    timestamp = repo.utc_now()
    invalid_id = insert_legacy_pending(repo, invalid, available_at=timestamp)
    valid_id = insert_legacy_pending(repo, valid, available_at=timestamp)

    claimed = repo.claim_next_extraction(lease_seconds=60)

    assert claimed is not None
    assert claimed["id"] == valid_id
    assert claimed["discovery_result"]["id"] == valid["id"]
    assert claimed["attempts"] == 1
    assert claimed["lease_token"]

    rows = {row["id"]: row for row in repo.list_extraction_queue(limit=20)}
    assert rows[invalid_id]["status"] == "failed"
    assert rows[invalid_id]["attempts"] == 0
    assert "revalidação de elegibilidade" in rows[invalid_id]["last_error"]
    assert rows[valid_id]["status"] == "running"
    assert rows[valid_id]["attempts"] == 1
    assert len(repo.list_discovery_results(limit=20)) == 2


def test_postgres_single_enqueue_creates_only_the_requested_discovery(
    postgres_repository,
):
    repo = postgres_repository
    target = add_discovery(repo)
    unrelated = add_discovery(
        repo, code="3550308", city="São Paulo", state="SP",
        url="https://empresa.example/vagas/sao-paulo",
        title="Contratando Analista financeiro - São Paulo/SP",
        snippet="Vaga para analista financeiro em São Paulo, SP. Envie seu currículo.",
    )

    created = repo.enqueue_single_extraction(target["id"])
    repeated = repo.enqueue_single_extraction(target["id"])

    assert created["created"] is True
    assert repeated["created"] is False
    assert repeated["id"] == created["id"]
    rows = repo.list_extraction_queue(limit=10)
    assert len(rows) == 1
    assert rows[0]["discovery_result_id"] == target["id"]
    assert rows[0]["status"] == "pending"
    assert unrelated["id"] != target["id"]


def test_postgres_claim_filter_never_claims_an_unrelated_discovery(
    postgres_repository,
):
    repo = postgres_repository
    unrelated = add_discovery(
        repo, code="3550308", city="São Paulo", state="SP",
        url="https://empresa.example/vagas/sao-paulo",
        title="Contratando Analista financeiro - São Paulo/SP",
        snippet="Vaga para analista financeiro em São Paulo, SP. Envie seu currículo.",
    )
    target = add_discovery(repo)
    unrelated_queue_id = insert_legacy_pending(repo, unrelated)
    target_queue_id = insert_legacy_pending(repo, target)

    claimed = repo.claim_next_extraction(
        lease_seconds=60, discovery_result_id=target["id"]
    )

    assert claimed is not None
    assert claimed["id"] == target_queue_id
    assert claimed["discovery_result"]["id"] == target["id"]
    rows = {row["id"]: row for row in repo.list_extraction_queue(limit=10)}
    assert rows[target_queue_id]["status"] == "running"
    assert rows[unrelated_queue_id]["status"] == "pending"
