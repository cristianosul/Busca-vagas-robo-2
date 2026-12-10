"""Testes isolados de integração entre descoberta, worker e extratores ATS."""
from dataclasses import dataclass

import pytest

from app import extraction_worker as worker


@dataclass(frozen=True)
class FakeJob:
    title: str = "Analista de suporte"
    company: str | None = None
    company_hint: str | None = None
    description: str = "Atender usuários, registrar chamados e solucionar problemas técnicos."
    requirements: str | None = None
    location: str | None = "Remoto - Brasil"
    mode: str = "Não informado"
    employment_type: str | None = None
    date_posted: str | None = None
    valid_through: str | None = None
    application_urls: tuple = ("https://jobs.example/apply/123",)
    page_url: str = "https://jobs.example/123"
    extraction_method: str = "html-fallback"
    structured_data_found: bool = False
    missing_fields: tuple = ()
    warnings: tuple = ()
    canonical_url: str | None = None
    identifier: str | None = None
    job_url: str | None = None


@pytest.mark.parametrize(
    ("url", "hint"),
    [
        ("https://empresa.gupy.io/jobs/123", "Empresa indicada na descoberta"),
        ("https://boards.greenhouse.io/acme/jobs/123", "Acme"),
        ("https://jobs.lever.co/acme/123", "Acme Brasil"),
    ],
)
def test_worker_forwards_explicit_company_hint_without_confirming_company(
    monkeypatch, url, hint
):
    calls = {"extract": None, "ats": None, "saved": []}
    job = FakeJob(page_url=url)

    monkeypatch.setattr(
        worker,
        "fetch_job_page",
        lambda _url: type(
            "Fetched", (), {"html": "<html>vaga</html>", "final_url": url}
        )(),
    )

    def extract(html, *, page_url, company_hint=None):
        calls["extract"] = company_hint
        from dataclasses import replace
        return [replace(job, company_hint=company_hint)]

    def enrich(html, page_url, jobs, company_hint=None):
        calls["ats"] = company_hint
        return jobs

    monkeypatch.setattr(worker, "extract_jobs_from_html", extract)
    monkeypatch.setattr(worker, "enrich_jobs_from_ats_html", enrich)
    monkeypatch.setattr(
        worker,
        "diagnose_extraction",
        lambda _html, _jobs: {"status": "extracted", "reason": "fixture"},
    )
    # Este teste isola o repasse do hint; os testes dedicados cobrem a persistência
    # real e o encaminhamento da extração à fila de identificação.
    monkeypatch.setattr(worker, "ensure_company_review_table", lambda: None)
    monkeypatch.setattr(
        worker, "sync_company_identification_review_for_job", lambda _id: "ignored"
    )

    def save(item, **kwargs):
        calls["saved"].append(item)
        return {"id": 501}

    monkeypatch.setattr(worker, "save_extracted_job", save)
    monkeypatch.setattr(worker, "mark_extraction_completed", lambda *_: {"id": 1})
    monkeypatch.setattr(worker, "mark_extraction_failed", lambda *_args, **_kwargs: None)

    claimed = {
        "id": 1,
        "lease_token": "lease",
        "discovery_result": {
            "id": 77,
            "normalized_url": url,
            "company_hint": hint,
            "result": {"url": url, "provider": "Busca oficial"},
        },
    }

    outcome = worker.process_claimed_extraction(claimed)

    assert outcome["status"] == "completed"
    assert calls["extract"] == hint
    assert calls["ats"] == hint
    assert len(calls["saved"]) == 1
    assert calls["saved"][0].company is None
    assert calls["saved"][0].company_hint == hint


def test_company_hint_is_not_inferred_from_title_domain_or_snippet():
    discovery = {
        "normalized_url": "https://empresa-conhecida.gupy.io/jobs/1",
        "result": {
            "title": "Vagas na Empresa Conhecida",
            "snippet": "Empresa Conhecida está contratando",
            "url": "https://empresa-conhecida.gupy.io/jobs/1",
            "provider": "Tavily",
        },
    }
    assert worker._company_hint_from_discovery(discovery) is None


def test_blank_or_oversized_company_hint_is_ignored():
    assert worker._company_hint_from_discovery(
        {"company_hint": "   ", "result": {}}
    ) is None
    assert worker._company_hint_from_discovery(
        {"company_hint": "X" * 201, "result": {}}
    ) is None


def test_explicit_company_hint_is_normalized_and_bounded():
    assert worker._company_hint_from_discovery(
        {"company_hint": "  Empresa   Exemplo  ", "result": {}}
    ) == "Empresa Exemplo"
