"""Testes SQLite isolados para fila e persistência de extrações do Robô 2."""

from datetime import datetime, timedelta, timezone
import json

import pytest

from app import repository as repo
from app.models import (
    CandidateEvidence,
    CandidateIn,
    EvidenceRecord,
    ExtractedJobData,
)


BASE_URL = "https://empresa.example/vagas/123"


@pytest.fixture
def isolated_repository(tmp_path, monkeypatch):
    monkeypatch.setattr(repo, "DATABASE_URL", "")
    monkeypatch.setattr(repo, "DB_PATH", tmp_path / "repository-test.db")
    repo.init_db()
    return repo


def add_discovery(
    repository,
    *,
    url=BASE_URL,
    result=None,
    category="job_search",
):
    return repository.save_discovery_result(
        municipality_code="4305108",
        municipality_name="Caxias do Sul",
        state="RS",
        category=category,
        query="auxiliar administrativo",
        normalized_url=url,
        result=result or {
            "title": "Contratando Auxiliar administrativo - Caxias do Sul/RS",
            "url": url,
            "snippet": "Vaga para auxiliar administrativo em Caxias do Sul, RS. Envie seu currículo e confira os requisitos.",
        },
    )


def make_extracted(**overrides):
    data = {
        "title": "Auxiliar administrativo",
        "company": None,
        "company_hint": "Empresa Exemplo",
        "description": "Descrição inicial da vaga.",
        "page_url": BASE_URL,
        "extraction_method": "json_ld",
        "missing_fields": ["company"],
    }
    data.update(overrides)
    return ExtractedJobData(**data)


def make_candidate(**overrides):
    data = {
        "title": "Auxiliar administrativo",
        "company": "Empresa Exemplo",
        "source_name": "Página oficial",
        "source_url": "https://empresa.example/carreiras",
        "original_job_url": BASE_URL,
        "description": "Descrição completa da oportunidade.",
        "requirements": "Ensino médio completo.",
    }
    data.update(overrides)
    return CandidateIn(**data)


def verified_company_evidence(result="verified", checked_at=None):
    checked_at = checked_at or datetime.now(timezone.utc)
    record = EvidenceRecord(
        criterion="company_verified",
        evidence_url="https://empresa.example/sobre",
        method="manual_review",
        checked_at=checked_at,
        result=result,
    )
    return CandidateEvidence(
        company_verified=(result == "verified"),
        evidence_records=[record],
    )


def test_discovery_is_saved_without_creating_candidate(isolated_repository):
    saved = add_discovery(isolated_repository)

    assert saved["id"] > 0
    assert isolated_repository.list_discovery_results()[0]["result"]["title"] == "Contratando Auxiliar administrativo - Caxias do Sul/RS"
    assert isolated_repository.list_candidates() == []


def test_changed_discovery_archives_previous_version(isolated_repository):
    first = add_discovery(isolated_repository, result={"title": "Título antigo"})
    add_discovery(isolated_repository, result={"title": "Título atualizado"})

    history = isolated_repository.list_discovery_history(first["id"])
    current = isolated_repository.list_discovery_results()[0]

    assert len(history) == 1
    assert history[0]["previous_result"] == {"title": "Título antigo"}
    assert current["result"] == {"title": "Título atualizado"}


def test_enqueue_extraction_is_idempotent(isolated_repository):
    discovery = add_discovery(isolated_repository)

    first = isolated_repository.enqueue_extraction(discovery["id"])
    second = isolated_repository.enqueue_extraction(discovery["id"])

    assert first["id"] == second["id"]
    assert second["status"] == "pending"
    assert second["attempts"] == 0
    assert len(isolated_repository.list_extraction_queue()) == 1


def test_enqueue_extraction_deduplicates_same_url_across_municipalities(
    isolated_repository,
):
    url = "https://empresa.example/vagas/mesma-pagina?utm_source=municipio-a"
    first = isolated_repository.save_discovery_result(
        municipality_code="4305108",
        municipality_name="Caxias do Sul",
        state="RS",
        category="job_search",
        query="vagas Caxias do Sul",
        normalized_url=url,
        result={
            "title": "Contratando auxiliar administrativo",
            "url": url,
            "snippet": "Vaga para auxiliar em Caxias do Sul/RS. Envie seu currículo.",
        },
    )
    second_url = "https://empresa.example/vagas/mesma-pagina?utm_source=municipio-b"
    second = isolated_repository.save_discovery_result(
        municipality_code="4314407",
        municipality_name="Pelotas",
        state="RS",
        category="job_search",
        query="vagas Pelotas",
        normalized_url=second_url,
        result={
            "title": "Contratando auxiliar administrativo",
            "url": second_url,
            "snippet": "Vaga para auxiliar em Caxias do Sul/RS e Pelotas/RS. Envie seu currículo.",
        },
    )

    first_queue = isolated_repository.enqueue_extraction(first["id"])
    second_queue = isolated_repository.enqueue_extraction(second["id"])

    assert first_queue["id"] == second_queue["id"]
    assert len(isolated_repository.list_extraction_queue()) == 1
    assert first_queue["normalized_url"] == "https://empresa.example/vagas/mesma-pagina"


def test_bulk_enqueue_deduplicates_same_normalized_url_across_municipalities(
    isolated_repository,
):
    url = "https://empresa.example/vagas/compartilhada"
    first = isolated_repository.save_discovery_result(
        municipality_code="4305108",
        municipality_name="Caxias do Sul",
        state="RS",
        category="job_search",
        query="vagas Caxias do Sul",
        normalized_url=url,
        result={
            "title": "Contratando auxiliar administrativo",
            "url": url,
            "snippet": "Vaga para auxiliar em Caxias do Sul/RS. Envie seu currículo.",
        },
    )
    isolated_repository.save_discovery_result(
        municipality_code="4314407",
        municipality_name="Pelotas",
        state="RS",
        category="job_search",
        query="vagas Pelotas",
        normalized_url=url + "?utm_campaign=pelotas",
        result={
            "title": "Contratando auxiliar administrativo",
            "url": url + "?utm_campaign=pelotas",
            "snippet": "Vaga para auxiliar em Caxias do Sul/RS. Envie seu currículo.",
        },
    )

    added = isolated_repository.enqueue_pending_extractions(limit=10)
    queue = isolated_repository.list_extraction_queue()

    assert added == 1
    assert len(queue) == 1
    assert queue[0]["discovery_result_id"] == first["id"] or queue[0]["normalized_url"] == url


def test_enqueue_extraction_requires_existing_discovery(isolated_repository):
    with pytest.raises(ValueError, match="não encontrado"):
        isolated_repository.enqueue_extraction(999)


def test_enqueue_pending_extractions_adds_only_missing_items(isolated_repository):
    first = add_discovery(isolated_repository, url="https://empresa.example/vagas/1")
    add_discovery(isolated_repository, url="https://empresa.example/vagas/2")
    isolated_repository.enqueue_extraction(first["id"])

    added = isolated_repository.enqueue_pending_extractions(limit=10)

    assert added == 1
    assert len(isolated_repository.list_extraction_queue()) == 2
    assert isolated_repository.enqueue_pending_extractions(limit=10) == 0




def test_automatic_extraction_skips_news_generic_social_stale_and_wrong_location(
    isolated_repository,
):
    eligible = add_discovery(
        isolated_repository,
        url="https://empresa.example/vagas/eligible",
        result={
            "title": "Contratando auxiliar administrativo",
            "url": "https://empresa.example/vagas/eligible",
            "snippet": "Vaga em Caxias do Sul/RS. Envie seu currículo.",
        },
    )
    add_discovery(
        isolated_repository,
        url="https://news.example/noticia/1",
        result={
            "title": "Notícia: mais de 300 vagas de emprego",
            "url": "https://news.example/noticia/1",
            "snippet": "Reportagem sobre vagas divulgadas no estado.",
        },
    )
    add_discovery(
        isolated_repository,
        url="https://www.indeed.com/",
        result={
            "title": "Busca grátis de vagas de emprego | Indeed",
            "url": "https://www.indeed.com/",
            "snippet": "Consulte oportunidades em várias cidades.",
        },
    )
    add_discovery(
        isolated_repository,
        url="https://www.facebook.com/groups/x/posts/123",
        result={
            "title": "Contratando auxiliar",
            "url": "https://www.facebook.com/groups/x/posts/123",
            "snippet": "Vaga em Caxias do Sul/RS.",
        },
    )
    add_discovery(
        isolated_repository,
        url="https://empresa.example/vagas/old",
        result={
            "title": "Contratando auxiliar",
            "url": "https://empresa.example/vagas/old",
            "snippet": "Vaga em Caxias do Sul/RS. Publicado em 10/01/2025.",
        },
    )
    add_discovery(
        isolated_repository,
        url="https://empresa.example/vagas/wrong-city",
        result={
            "title": "Contratando vendedor",
            "url": "https://empresa.example/vagas/wrong-city",
            "snippet": "Vaga para vendedor em Piracicaba/SP.",
        },
    )

    added = isolated_repository.enqueue_pending_extractions(limit=10)

    queue = isolated_repository.list_extraction_queue()
    assert added == 1
    assert [item["discovery_result_id"] for item in queue] == [eligible["id"]]


def test_manual_extraction_also_requires_an_individual_vacancy_page(
    isolated_repository,
):
    news = add_discovery(
        isolated_repository,
        url="https://news.example/noticia/2",
        result={
            "title": "Notícia: vagas no SINE",
            "url": "https://news.example/noticia/2",
            "snippet": "Reportagem sobre vagas em Caxias do Sul.",
        },
    )

    with pytest.raises(ValueError, match="não é vaga individual"):
        isolated_repository.enqueue_extraction(news["id"])

    assert isolated_repository.list_extraction_queue() == []


def test_social_discoveries_are_not_added_to_automatic_extraction_queue(
    isolated_repository,
):
    social = add_discovery(
        isolated_repository,
        url="https://www.facebook.com/groups/vagas/posts/123",
        category="social:facebook",
    )
    ordinary = add_discovery(
        isolated_repository,
        url="https://empresa.example/vagas/456",
        category="municipality:RS",
    )

    added = isolated_repository.enqueue_pending_extractions(limit=10)

    queued = isolated_repository.list_extraction_queue()
    assert added == 1
    assert len(queued) == 1
    assert queued[0]["discovery_result_id"] == ordinary["id"]
    assert queued[0]["discovery_result_id"] != social["id"]


def test_social_discovery_cannot_be_manually_enqueued_for_page_fetch(
    isolated_repository,
):
    social = add_discovery(
        isolated_repository,
        url="https://www.facebook.com/groups/vagas/posts/123",
        category="social:facebook",
    )

    with pytest.raises(ValueError, match="redes sociais"):
        isolated_repository.enqueue_extraction(social["id"])

    assert isolated_repository.list_extraction_queue() == []


def test_list_discovery_results_filters_by_category(isolated_repository):
    add_discovery(
        isolated_repository,
        url="https://empresa.example/vagas/1",
        category="municipality:RS",
    )
    add_discovery(
        isolated_repository,
        url="https://www.facebook.com/groups/vagas/posts/123",
        category="social:facebook",
    )

    rows = isolated_repository.list_discovery_results(
        state="RS",
        category="social:facebook",
    )

    assert len(rows) == 1
    assert rows[0]["category"] == "social:facebook"


def test_claim_next_extraction_returns_lease_and_discovery(isolated_repository):
    discovery = add_discovery(isolated_repository)
    queue = isolated_repository.enqueue_extraction(discovery["id"])

    claimed = isolated_repository.claim_next_extraction(lease_seconds=60)

    assert claimed["id"] == queue["id"]
    assert isolated_repository.list_extraction_queue()[0]["status"] == "running"
    assert claimed["attempts"] == 1
    assert claimed["lease_token"]
    assert claimed["discovery_result"]["id"] == discovery["id"]
    assert claimed["discovery_result"]["result"]["title"] == "Contratando Auxiliar administrativo - Caxias do Sul/RS"


def test_claim_revalidates_old_queued_discovery_and_blocks_without_attempt(
    isolated_repository,
):
    discovery = add_discovery(isolated_repository)
    queue = isolated_repository.enqueue_extraction(discovery["id"])

    # Simula uma descoberta que entrou na fila antes da regra atual de qualidade.
    with repo.db_session(immediate=True) as conn:
        repo.execute(
            conn,
            "UPDATE discovery_results SET result_json = ? WHERE id = ?",
            (
                json.dumps({
                    "title": "Sines contratam para 1.732 vagas no Espírito Santo",
                    "url": "https://www.agazeta.com.br/empregos/sines-contratam-vagas-no-espirito-santo",
                    "snippet": "As agências do Sine abrem oportunidades no Espírito Santo.",
                }),
                discovery["id"],
            ),
        )

    assert isolated_repository.claim_next_extraction() is None
    blocked = isolated_repository.list_extraction_queue()[0]
    assert blocked["id"] == queue["id"]
    assert blocked["status"] == "failed"
    assert blocked["attempts"] == 0
    with repo.db_session() as conn:
        stored_queue = repo.execute(
            conn,
            "SELECT lease_token, lease_expires_at FROM extraction_queue WHERE id = ?",
            (queue["id"],),
        ).fetchone()
    assert stored_queue["lease_token"] is None
    assert stored_queue["lease_expires_at"] is None
    assert "revalidação de elegibilidade" in blocked["last_error"]
    assert "result_type_news" in blocked["last_error"] or "news" in blocked["last_error"]
    # A descoberta bruta continua preservada para auditoria.
    stored = isolated_repository.list_discovery_results()[0]
    assert stored["id"] == discovery["id"]
    assert "Espírito Santo" in stored["result"]["title"]


def test_claim_blocks_the_five_legacy_false_positive_queue_records(
    isolated_repository,
):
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
    now = repo.utc_now()
    saved_discoveries = []
    for case in cases:
        saved = isolated_repository.save_discovery_result(
            municipality_code=case["code"],
            municipality_name=case["city"],
            state=case["state"],
            category=f"municipality:{case['state']}",
            query=f"vagas {case['city']} {case['state']}",
            normalized_url=case["url"],
            result={
                "provider": "tavily",
                "title": case["title"],
                "url": case["url"],
                "snippet": case["snippet"],
            },
        )
        saved_discoveries.append(saved)

    with repo.db_session(immediate=True) as conn:
        for saved, case in zip(saved_discoveries, cases):
            repo.execute(
                conn,
                """INSERT INTO extraction_queue (
                    discovery_result_id, normalized_url, status, attempts,
                    max_attempts, available_at, created_at, updated_at
                ) VALUES (?, ?, 'pending', 0, 5, ?, ?, ?)""",
                (saved["id"], case["url"], now, now, now),
            )

    assert isolated_repository.claim_next_extraction() is None
    queue = isolated_repository.list_extraction_queue()
    assert len(queue) == 5
    assert all(row["status"] == "failed" for row in queue)
    assert all(row["attempts"] == 0 for row in queue)
    assert all("revalidação de elegibilidade" in row["last_error"] for row in queue)
    assert len(isolated_repository.list_discovery_results()) == 5


def test_claim_skips_ineligible_legacy_task_and_claims_next_valid_task(
    isolated_repository,
):
    invalid = add_discovery(
        isolated_repository,
        url="https://www.agazeta.com.br/empregos/sines-contratam-vagas-no-espirito-santo",
        result={
            "title": "Sines contratam para 1.732 vagas no Espírito Santo",
            "url": "https://www.agazeta.com.br/empregos/sines-contratam-vagas-no-espirito-santo",
            "snippet": "As agências do Sine abrem oportunidades no Espírito Santo.",
        },
    )
    valid = add_discovery(
        isolated_repository,
        url="https://empresa.example/vagas/validada",
        result={
            "title": "Contratando Auxiliar administrativo - Caxias do Sul/RS",
            "url": "https://empresa.example/vagas/validada",
            "snippet": "Vaga para auxiliar em Caxias do Sul/RS. Envie seu currículo.",
        },
    )

    # Inserção direta simula tarefas antigas que já estavam na fila.
    now = repo.utc_now()
    with repo.db_session(immediate=True) as conn:
        for item in (invalid, valid):
            repo.execute(
                conn,
                """INSERT INTO extraction_queue (
                    discovery_result_id, normalized_url, status, attempts,
                    max_attempts, available_at, created_at, updated_at
                ) VALUES (?, ?, 'pending', 0, 5, ?, ?, ?)""",
                (item["id"], item["normalized_url"], now, now, now),
            )

    claimed = isolated_repository.claim_next_extraction()
    assert claimed is not None
    assert claimed["discovery_result"]["id"] == valid["id"]
    queue = isolated_repository.list_extraction_queue()
    invalid_row = next(row for row in queue if row["discovery_result_id"] == invalid["id"])
    valid_row = next(row for row in queue if row["discovery_result_id"] == valid["id"])
    assert invalid_row["status"] == "failed"
    assert invalid_row["attempts"] == 0
    assert valid_row["status"] == "running"
    assert valid_row["attempts"] == 1


def test_claim_does_not_return_same_running_task_twice(isolated_repository):
    discovery = add_discovery(isolated_repository)
    isolated_repository.enqueue_extraction(discovery["id"])

    first = isolated_repository.claim_next_extraction()
    second = isolated_repository.claim_next_extraction()

    assert first is not None
    assert second is None


def test_heartbeat_requires_current_lease_token(isolated_repository):
    discovery = add_discovery(isolated_repository)
    isolated_repository.enqueue_extraction(discovery["id"])
    claimed = isolated_repository.claim_next_extraction(lease_seconds=300)

    assert isolated_repository.heartbeat_extraction(
        claimed["id"], "token-incorreto", lease_seconds=120
    ) is None
    renewed = isolated_repository.heartbeat_extraction(
        claimed["id"], claimed["lease_token"], lease_seconds=600
    )

    assert renewed["id"] == claimed["id"]
    assert renewed["lease_expires_at"] > claimed["lease_expires_at"]


def test_completed_extraction_clears_lease(isolated_repository):
    discovery = add_discovery(isolated_repository)
    isolated_repository.enqueue_extraction(discovery["id"])
    claimed = isolated_repository.claim_next_extraction()

    completed = isolated_repository.mark_extraction_completed(
        claimed["id"], claimed["lease_token"]
    )

    assert completed["status"] == "completed"
    listed = isolated_repository.list_extraction_queue(status="completed")[0]
    assert listed["completed_at"]
    assert "lease_token" not in listed
    assert isolated_repository.claim_next_extraction() is None


def test_old_worker_cannot_complete_after_lease_recovery(isolated_repository):
    discovery = add_discovery(isolated_repository)
    isolated_repository.enqueue_extraction(discovery["id"])
    old_claim = isolated_repository.claim_next_extraction()

    with repo.db_session(immediate=True) as conn:
        repo.execute(
            conn,
            "UPDATE extraction_queue SET lease_expires_at = ? WHERE id = ?",
            ((datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(), old_claim["id"]),
        )

    assert isolated_repository.recover_interrupted_extractions() == 1
    assert isolated_repository.mark_extraction_completed(
        old_claim["id"], old_claim["lease_token"]
    ) is None

    new_claim = isolated_repository.claim_next_extraction()
    assert new_claim["id"] == old_claim["id"]
    assert new_claim["lease_token"] != old_claim["lease_token"]
    assert new_claim["attempts"] == 2


def test_failed_extraction_is_requeued_before_max_attempts(isolated_repository):
    discovery = add_discovery(isolated_repository)
    isolated_repository.enqueue_extraction(discovery["id"], max_attempts=2)
    claimed = isolated_repository.claim_next_extraction()

    failed = isolated_repository.mark_extraction_failed(
        claimed["id"], claimed["lease_token"], "Falha temporária", retry_delay_seconds=1
    )

    assert failed["status"] == "pending"
    assert failed["last_error"] == "Falha temporária"
    assert isolated_repository.list_extraction_queue()[0]["lease_expires_at"] is None


def test_failed_extraction_stops_after_max_attempts(isolated_repository):
    discovery = add_discovery(isolated_repository)
    isolated_repository.enqueue_extraction(discovery["id"], max_attempts=1)
    claimed = isolated_repository.claim_next_extraction()

    failed = isolated_repository.mark_extraction_failed(
        claimed["id"], claimed["lease_token"], "Erro definitivo", retry_delay_seconds=1
    )

    assert failed["status"] == "failed"
    assert isolated_repository.claim_next_extraction() is None


def test_extraction_queue_listing_never_exposes_lease_token(isolated_repository):
    discovery = add_discovery(isolated_repository)
    isolated_repository.enqueue_extraction(discovery["id"])
    isolated_repository.claim_next_extraction()

    row = isolated_repository.list_extraction_queue()[0]

    assert row["status"] == "running"
    assert "lease_token" not in row


def test_extracted_job_keeps_all_municipality_discovery_associations(
    isolated_repository,
):
    url = "https://empresa.example/vagas/proveniencia"
    first = isolated_repository.save_discovery_result(
        municipality_code="4305108",
        municipality_name="Caxias do Sul",
        state="RS",
        category="job_search",
        query="consulta Caxias",
        normalized_url=url,
        result={"title": "Vaga em Caxias", "url": url},
    )
    second = isolated_repository.save_discovery_result(
        municipality_code="4314407",
        municipality_name="Pelotas",
        state="RS",
        category="job_search",
        query="consulta Pelotas",
        normalized_url=url + "?utm_source=pelotas",
        result={"title": "Vaga em Caxias", "url": url},
    )

    saved = isolated_repository.save_extracted_job(
        make_extracted(page_url=url),
        discovery_result_id=first["id"],
        source_url=url,
    )
    with repo.db_session() as conn:
        rows = repo.execute(
            conn,
            """
            SELECT discovery_result_id
            FROM extracted_job_discoveries
            WHERE extracted_job_id = ?
            ORDER BY discovery_result_id
            """,
            (saved["id"],),
        ).fetchall()

    assert {row["discovery_result_id"] for row in rows} == {
        first["id"],
        second["id"],
    }


def test_incomplete_extraction_is_saved_without_candidate_or_score(isolated_repository):
    saved = isolated_repository.save_extracted_job(make_extracted())
    fetched = isolated_repository.get_extracted_job(BASE_URL)

    assert saved["status"] == "incomplete"
    assert fetched["extracted_job"]["company"] is None
    assert fetched["extracted_job"]["company_hint"] == "Empresa Exemplo"
    assert isolated_repository.list_candidates() == []


def test_extraction_can_be_enriched_from_incomplete_to_complete(isolated_repository):
    first = isolated_repository.save_extracted_job(make_extracted())
    second = isolated_repository.save_extracted_job(
        make_extracted(company="Empresa Exemplo", missing_fields=[])
    )

    fetched = isolated_repository.get_extracted_job(BASE_URL)

    assert first["id"] == second["id"]
    assert second["result"] == "updated"
    assert fetched["status"] == "complete"
    assert fetched["extracted_job"]["company"] == "Empresa Exemplo"
    assert len(isolated_repository.list_extracted_jobs()) == 1


def test_incomplete_update_does_not_erase_existing_description(isolated_repository):
    long_description = "Descrição detalhada da vaga. " * 20
    isolated_repository.save_extracted_job(make_extracted(description=long_description))
    isolated_repository.save_extracted_job(make_extracted(description=None))

    fetched = isolated_repository.get_extracted_job(BASE_URL)

    assert fetched["extracted_job"]["description"] == long_description.strip()


def test_extraction_merge_keeps_unique_application_urls_and_warnings(isolated_repository):
    isolated_repository.save_extracted_job(
        make_extracted(
            application_urls=["https://empresa.example/candidatar/1"],
            warnings=["Página parcial"],
        )
    )
    isolated_repository.save_extracted_job(
        make_extracted(
            application_urls=[
                "https://empresa.example/candidatar/1",
                "https://empresa.example/candidatar/2",
            ],
            warnings=["Página parcial", "Data ausente"],
        )
    )

    extracted = isolated_repository.get_extracted_job(BASE_URL)["extracted_job"]

    assert extracted["application_urls"] == [
        "https://empresa.example/candidatar/1",
        "https://empresa.example/candidatar/2",
    ]
    assert extracted["warnings"] == ["Página parcial", "Data ausente"]


def test_extraction_uses_canonical_url_for_deduplication(isolated_repository):
    first = make_extracted(canonical_url="https://empresa.example/vagas/canonica")
    second = make_extracted(
        page_url="https://empresa.example/vagas/espelho",
        canonical_url="https://empresa.example/vagas/canonica",
        company="Empresa Exemplo",
    )

    saved_first = isolated_repository.save_extracted_job(first)
    saved_second = isolated_repository.save_extracted_job(second)

    assert saved_first["id"] == saved_second["id"]
    assert len(isolated_repository.list_extracted_jobs()) == 1


def test_candidate_duplicate_enriches_payload_without_losing_existing_data(isolated_repository):
    first = make_candidate(description="Descrição inicial.", requirements=None)
    second = make_candidate(
        original_job_url=BASE_URL + "?utm_source=campanha",
        description="Descrição mais completa da oportunidade e das atividades.",
        requirements="Ensino médio completo e experiência administrativa.",
        application_urls=["https://empresa.example/candidatar/123"],
    )

    inserted = isolated_repository.save_candidate(first)
    duplicate = isolated_repository.save_candidate(second)
    stored = isolated_repository.list_candidates()[0]
    payload = stored

    assert duplicate["status"] == "duplicate"
    assert duplicate["id"] == inserted["id"]
    assert payload["description"] == second.description
    assert payload["requirements"] == second.requirements
    assert payload["application_url"] == "https://empresa.example/candidatar/123"


def test_candidate_duplicate_preserves_existing_fields_when_new_payload_is_empty(isolated_repository):
    first = make_candidate(
        description="Descrição que não pode ser apagada.",
        requirements="Requisito que não pode ser apagado.",
    )
    second = make_candidate(description=None, requirements=None)

    isolated_repository.save_candidate(first)
    isolated_repository.save_candidate(second)
    payload = isolated_repository.list_candidates()[0]

    assert payload["description"] == first.description
    assert payload["requirements"] == first.requirements


def test_candidate_duplicate_merges_evidence_and_recalculates_score(isolated_repository):
    first = make_candidate()
    second = make_candidate(original_job_url=BASE_URL + "?utm_campaign=teste")

    isolated_repository.save_candidate(first, verified_company_evidence())
    result = isolated_repository.save_candidate(
        second,
        CandidateEvidence(
            original_page_verified=True,
            evidence_records=[EvidenceRecord(
                criterion="original_page_verified",
                evidence_url=BASE_URL,
                method="manual_review",
                checked_at=datetime.now(timezone.utc),
                result="verified",
            )],
        ),
    )

    stored = isolated_repository.list_candidates()[0]
    evidence = stored["evidence"]

    assert result["status"] == "duplicate"
    assert result["score"] == 50
    assert evidence["company_verified"] is True
    assert evidence["original_page_verified"] is True
    assert len(evidence["evidence_records"]) == 2



def test_init_db_migrates_legacy_extraction_queue_deduplicating_urls(
    tmp_path, monkeypatch
):
    """Keeps legacy rows while allowing only one task per normalized URL."""
    import sqlite3

    db_path = tmp_path / "legacy_extraction_queue.db"
    monkeypatch.setattr(repo, "DATABASE_URL", "")
    monkeypatch.setattr(repo, "DB_PATH", db_path)

    url = "https://empresa.example/vagas/compartilhada"
    now = "2026-12-05T10:00:00+00:00"
    with sqlite3.connect(db_path) as conn:
        conn.execute("""
            CREATE TABLE discovery_results (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                municipality_code TEXT NOT NULL,
                municipality_name TEXT NOT NULL,
                state TEXT NOT NULL,
                category TEXT NOT NULL,
                query TEXT NOT NULL,
                normalized_url TEXT NOT NULL,
                result_json TEXT NOT NULL,
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE extraction_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                discovery_result_id INTEGER NOT NULL UNIQUE,
                status TEXT NOT NULL DEFAULT 'pending',
                attempts INTEGER NOT NULL DEFAULT 0,
                max_attempts INTEGER NOT NULL DEFAULT 5,
                available_at TEXT NOT NULL,
                lease_token TEXT,
                lease_expires_at TEXT,
                last_error TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                completed_at TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE extracted_jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                normalized_url TEXT NOT NULL UNIQUE,
                page_url TEXT NOT NULL,
                canonical_url TEXT,
                job_url TEXT,
                identifier TEXT,
                discovery_result_id INTEGER,
                source_name TEXT,
                source_url TEXT,
                status TEXT NOT NULL,
                extraction_json TEXT NOT NULL,
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)
        for code, city, query in (
            ("4305108", "Caxias do Sul", "vagas Caxias"),
            ("4314407", "Pelotas", "vagas Pelotas"),
        ):
            conn.execute(
                """INSERT INTO discovery_results (
                    municipality_code, municipality_name, state, category,
                    query, normalized_url, result_json, first_seen_at, last_seen_at
                ) VALUES (?, ?, 'RS', 'job_search', ?, ?, ?, ?, ?)""",
                (code, city, query, url, '{"title":"Contratando auxiliar"}', now, now),
            )
        conn.executemany(
            """INSERT INTO extraction_queue (
                discovery_result_id, status, attempts, max_attempts,
                available_at, created_at, updated_at
            ) VALUES (?, 'pending', 0, 5, ?, ?, ?)""",
            [(1, now, now, now), (2, now, now, now)],
        )
        conn.execute(
            """INSERT INTO extracted_jobs (
                normalized_url, page_url, discovery_result_id, source_url,
                status, extraction_json, first_seen_at, last_seen_at,
                created_at, updated_at
            ) VALUES (?, ?, 1, ?, 'incomplete', '{}', ?, ?, ?, ?)""",
            (url, url, url, now, now, now, now),
        )

    repo.init_db()

    with repo.db_session() as conn:
        queue = repo.execute(
            conn,
            "SELECT id, discovery_result_id, normalized_url, status, last_error "
            "FROM extraction_queue ORDER BY id",
        ).fetchall()
        associations = repo.execute(
            conn,
            """SELECT discovery_result_id FROM extracted_job_discoveries
               WHERE extracted_job_id = 1 ORDER BY discovery_result_id""",
        ).fetchall()
        index_rows = repo.execute(
            conn,
            "SELECT name FROM sqlite_master WHERE type = 'index' "
            "AND name = 'ux_extraction_queue_normalized_url'",
        ).fetchall()

    assert len(queue) == 2  # no historical queue row was deleted
    assert {row["normalized_url"] for row in queue} == {url}
    assert sum(row["status"] == "pending" for row in queue) == 1
    suppressed = [row for row in queue if row["status"] == "completed"]
    assert len(suppressed) == 1
    assert "Deduplicada por URL" in suppressed[0]["last_error"]
    assert [row["discovery_result_id"] for row in associations] == [1, 2]
    assert len(index_rows) == 1

    # Re-running migrations keeps the original pending task as the keeper.
    repo.init_db()
    with repo.db_session() as conn:
        second_pass = repo.execute(
            conn,
            "SELECT id, status, last_error FROM extraction_queue ORDER BY id",
        ).fetchall()
    assert sum(row["status"] == "pending" for row in second_pass) == 1
    assert any(row["status"] == "completed" and "Deduplicada por URL" in (row["last_error"] or "") for row in second_pass)
