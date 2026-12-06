"""Proteções do modo de extração de uma única descoberta."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from app import extraction_worker
from app import repository as repo
from app import safe_single_extraction as safe


BASE_URL = "https://empresa.example/vagas/controle-unico"
JOB_HTML = '''
<html><head>
<script type="application/ld+json">
{
  "@context": "https://schema.org",
  "@type": "JobPosting",
  "title": "Auxiliar administrativo",
  "description": "Atividades administrativas e organização de documentos.",
  "hiringOrganization": {"@type": "Organization", "name": "Empresa Exemplo"},
  "jobLocation": {"@type": "Place", "address": {"addressLocality": "Caxias do Sul", "addressRegion": "RS", "addressCountry": "BR"}},
  "url": "https://empresa.example/vagas/controle-unico"
}
</script>
</head><body><h1>Auxiliar administrativo</h1></body></html>
'''


@pytest.fixture
def isolated_repository(tmp_path, monkeypatch):
    monkeypatch.setattr(repo, "DATABASE_URL", "")
    monkeypatch.setattr(repo, "DB_PATH", tmp_path / "safe-single-test.db")
    repo.init_db()
    return repo


def add_discovery(repository, *, url=BASE_URL, city="Caxias do Sul", state="RS",
                  title=None, snippet=None, category="job_search"):
    return repository.save_discovery_result(
        municipality_code="4305108" if state == "RS" else "3550308",
        municipality_name=city,
        state=state,
        category=category,
        query=f"vagas {city} {state}",
        normalized_url=url,
        result={
            "title": title or f"Contratando Auxiliar administrativo - {city}/{state}",
            "url": url,
            "snippet": snippet or f"Vaga para auxiliar administrativo em {city}, {state}. Envie seu currículo e confira os requisitos.",
            "provider": "Página oficial",
        },
    )


def fake_fetch(url, seen):
    seen.append(url)
    return SimpleNamespace(html=JOB_HTML, final_url=url)


def test_single_run_processes_only_requested_discovery_and_one_page(
    isolated_repository, monkeypatch
):
    requested = add_discovery(isolated_repository)
    unrelated = add_discovery(
        isolated_repository,
        url="https://outra-empresa.example/vagas/na-fila",
        city="São Paulo",
        state="SP",
    )
    unrelated_queue = isolated_repository.enqueue_extraction(unrelated["id"])
    fetched_urls = []
    monkeypatch.setattr(
        extraction_worker,
        "fetch_job_page",
        lambda url: fake_fetch(url, fetched_urls),
    )

    result = safe.run_single_extraction(requested["id"])

    assert result["status"] == "completed"
    assert result["discovery_result_id"] == requested["id"]
    assert result["queue_created"] is True
    assert result["extracted_count"] == 1
    assert fetched_urls == [BASE_URL]
    queue = {item["id"]: item for item in isolated_repository.list_extraction_queue(limit=10)}
    assert queue[result["queue_id"]]["status"] == "completed"
    assert queue[unrelated_queue["id"]]["status"] == "pending"
    assert len(isolated_repository.list_extracted_jobs()) == 1
    assert isolated_repository.list_candidates() == []


def test_single_run_never_initializes_recovers_or_enqueues_in_bulk(
    isolated_repository, monkeypatch
):
    discovery = add_discovery(isolated_repository)
    seen = []
    monkeypatch.setattr(
        extraction_worker,
        "fetch_job_page",
        lambda url: fake_fetch(url, seen),
    )

    def forbidden(*_args, **_kwargs):
        raise AssertionError("operação em lote/inicialização não permitida")

    monkeypatch.setattr(repo, "init_db", forbidden)
    monkeypatch.setattr(repo, "recover_interrupted_extractions", forbidden)
    monkeypatch.setattr(repo, "enqueue_pending_extractions", forbidden)

    result = safe.run_single_extraction(discovery["id"])

    assert result["status"] == "completed"
    assert len(seen) == 1


@pytest.mark.parametrize(
    "url,title,snippet",
    [
        (
            "https://noticias.example/sine-abre-vagas-no-estado",
            "SINE abre milhares de vagas no estado",
            "O SINE abriu oportunidades em várias cidades do estado.",
        ),
    ],
)
def test_ineligible_discovery_is_rejected_before_network_and_queue_write(
    isolated_repository, monkeypatch, url, title, snippet
):
    discovery = add_discovery(
        isolated_repository,
        url=url,
        title=title,
        snippet=snippet,
    )
    seen = []
    monkeypatch.setattr(
        extraction_worker,
        "fetch_job_page",
        lambda requested_url: fake_fetch(requested_url, seen),
    )

    with pytest.raises(ValueError, match="não elegível"):
        safe.run_single_extraction(discovery["id"])

    assert seen == []
    assert isolated_repository.list_extraction_queue() == []
    assert isolated_repository.list_extracted_jobs() == []
    assert isolated_repository.list_candidates() == []


def test_single_run_refuses_url_already_owned_by_another_discovery(
    isolated_repository, monkeypatch
):
    first = add_discovery(isolated_repository, url=BASE_URL)
    second = add_discovery(
        isolated_repository,
        url=BASE_URL,
        city="São Paulo",
        state="SP",
        title="Contratando Auxiliar administrativo - São Paulo/SP",
        snippet="Vaga para auxiliar administrativo em São Paulo, SP. Envie seu currículo.",
    )
    existing = isolated_repository.enqueue_extraction(first["id"])
    seen = []
    monkeypatch.setattr(
        extraction_worker,
        "fetch_job_page",
        lambda url: fake_fetch(url, seen),
    )

    with pytest.raises(ValueError, match="outra descoberta"):
        safe.run_single_extraction(second["id"])

    assert seen == []
    queue = isolated_repository.list_extraction_queue(limit=10)
    assert len(queue) == 1
    assert queue[0]["id"] == existing["id"]
    assert queue[0]["status"] == "pending"


def test_single_run_refuses_non_pending_or_exhausted_target_without_network(
    isolated_repository, monkeypatch
):
    discovery = add_discovery(isolated_repository)
    queue = isolated_repository.enqueue_extraction(discovery["id"], max_attempts=1)
    claimed = isolated_repository.claim_next_extraction(
        discovery_result_id=discovery["id"]
    )
    assert claimed["id"] == queue["id"]
    isolated_repository.mark_extraction_failed(
        claimed["id"], claimed["lease_token"], "falha simulada", retry_delay_seconds=30
    )
    seen = []
    monkeypatch.setattr(
        extraction_worker,
        "fetch_job_page",
        lambda url: fake_fetch(url, seen),
    )

    with pytest.raises(ValueError, match="limite de tentativas"):
        safe.run_single_extraction(discovery["id"])

    assert seen == []


def test_claim_filter_never_claims_an_unrelated_pending_discovery(isolated_repository):
    first = add_discovery(isolated_repository, url="https://one.example/vagas/1")
    second = add_discovery(
        isolated_repository,
        url="https://two.example/vagas/2",
        city="São Paulo",
        state="SP",
        title="Contratando Assistente financeiro - São Paulo/SP",
        snippet="Vaga para assistente financeiro em São Paulo, SP. Envie seu currículo.",
    )
    first_queue = isolated_repository.enqueue_extraction(first["id"])
    second_queue = isolated_repository.enqueue_extraction(second["id"])

    claimed = isolated_repository.claim_next_extraction(
        discovery_result_id=second["id"]
    )

    assert claimed["id"] == second_queue["id"]
    assert claimed["discovery_result"]["id"] == second["id"]
    queue = {item["id"]: item for item in isolated_repository.list_extraction_queue(limit=10)}
    assert queue[first_queue["id"]]["status"] == "pending"
    assert queue[second_queue["id"]]["status"] == "running"


def test_cli_requires_explicit_discovery_id():
    parser = safe._build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args([])


def test_main_refusal_returns_nonzero(monkeypatch):
    monkeypatch.setattr(
        safe,
        "run_single_extraction",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(ValueError("não elegível")),
    )

    assert safe.main(["--discovery-result-id", "123"]) == 2


def test_single_run_persists_at_most_one_job_from_the_page(
    isolated_repository, monkeypatch
):
    discovery = add_discovery(isolated_repository)
    from app.job_extraction import extract_jobs_from_html

    base = extract_jobs_from_html(JOB_HTML, page_url=BASE_URL)[0]
    second = replace(
        base,
        title="Assistente financeiro",
        page_url="https://empresa.example/vagas/controle-unico-2",
        canonical_url="https://empresa.example/vagas/controle-unico-2",
        job_url="https://empresa.example/vagas/controle-unico-2",
    )
    monkeypatch.setattr(
        extraction_worker,
        "fetch_job_page",
        lambda url: SimpleNamespace(html=JOB_HTML, final_url=url),
    )
    monkeypatch.setattr(
        extraction_worker,
        "extract_jobs_from_html",
        lambda *_args, **_kwargs: [base, second],
    )

    result = safe.run_single_extraction(discovery["id"])

    assert result["extracted_count"] == 1
    assert len(isolated_repository.list_extracted_jobs()) == 1


def test_single_run_refuses_when_publication_flag_is_enabled(
    isolated_repository, monkeypatch
):
    discovery = add_discovery(isolated_repository)
    monkeypatch.setenv("PUBLISHING_ENABLED", "true")
    monkeypatch.setattr(
        safe,
        "enqueue_single_extraction",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("não deve tocar no banco")
        ),
    )

    with pytest.raises(RuntimeError, match="PUBLISHING_ENABLED"):
        safe.run_single_extraction(discovery["id"])
