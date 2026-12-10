"""Fixtures sintéticas: nenhuma conexão externa é realizada."""
from dataclasses import dataclass
from app.ats_extractors import enrich_jobs_from_ats_html

@dataclass(frozen=True)
class Job:
    title: str | None = None
    company: str | None = None
    company_hint: str | None = None
    description: str | None = None
    requirements: str | None = None
    location: str | None = None
    mode: str = "Não informado"
    employment_type: str | None = None
    date_posted: str | None = None
    valid_through: str | None = None
    application_urls: tuple = ()
    page_url: str = ""
    extraction_method: str = "html-fallback"
    structured_data_found: bool = False
    missing_fields: tuple = ()
    warnings: tuple = ()
    canonical_url: str | None = None
    identifier: str | None = None
    job_url: str | None = None

def _base(url):
    return [Job(page_url=url, title="Título genérico", description="Descrição genérica suficientemente extensa para teste de extração.", application_urls=(url,))]

def test_greenhouse_html_fields_are_enriched_without_promoting_company_hint():
    html = '''<html><body><h1 class="app-title">Analista Financeiro</h1><div class="location">São Paulo, SP</div><div id="content"><div class="job__description"><p>Responsável por conciliações, relatórios financeiros e análise de indicadores da empresa.</p></div></div></body></html>'''
    url = "https://boards.greenhouse.io/acme/jobs/123"
    result = enrich_jobs_from_ats_html(html, url, _base(url), company_hint="Acme")
    assert result[0].title == "Analista Financeiro"
    assert "conciliações" in result[0].description
    assert result[0].location == "São Paulo, SP"
    assert result[0].company is None and result[0].company_hint == "Acme"
    assert result[0].extraction_method == "greenhouse-html"

def test_lever_html_fields_are_enriched():
    html = '''<html><body><div class="posting-headline"><h2>Desenvolvedor Python</h2></div><div class="posting-categories"><span class="location">Remoto - Brasil</span></div><div class="section-wrapper"><h3>Descrição</h3><div><p>Construir serviços Python, revisar código, manter APIs e colaborar com equipes multidisciplinares.</p></div></div></body></html>'''
    url = "https://jobs.lever.co/acme/abc"
    result = enrich_jobs_from_ats_html(html, url, _base(url))
    assert result[0].title == "Desenvolvedor Python"
    assert "serviços Python" in result[0].description
    assert "Remoto" in result[0].location
    assert result[0].extraction_method == "lever-html"

def test_gupy_html_fields_are_enriched():
    html = '''<html><body><h1 class="job-title">Assistente Administrativo</h1><div class="job-location">Caxias do Sul - RS</div><section class="job-description"><p>Atuar com atendimento, organização de documentos, planilhas e apoio às rotinas administrativas.</p></section></body></html>'''
    url = "https://empresa.gupy.io/candidates/jobs/123/apply"
    result = enrich_jobs_from_ats_html(html, url, _base(url))
    assert result[0].title == "Assistente Administrativo"
    assert "organização de documentos" in result[0].description
    assert result[0].location == "Caxias do Sul - RS"
    assert result[0].extraction_method == "gupy-html"

def test_non_ats_domain_is_not_processed():
    html = '<html><h1 class="app-title">Vaga falsa</h1><div class="job__description">Descrição suficientemente longa para não ser confundida com um título simples.</div></html>'
    url = "https://boards.greenhouse.io.evil.example/acme/jobs/123"
    jobs = _base(url)
    assert enrich_jobs_from_ats_html(html, url, jobs) == jobs

def test_json_ld_has_precedence_over_platform_html_fallback():
    html = '''<html><h1 class="app-title">Título da página</h1><div class="job__description">Texto alternativo extenso que não deve substituir JSON-LD.</div></html>'''
    url = "https://boards.greenhouse.io/acme/jobs/123"
    jobs = [Job(page_url=url, title="Título JSON-LD", description="Descrição oficial estruturada.", structured_data_found=True, extraction_method="json-ld")]
    result = enrich_jobs_from_ats_html(html, url, jobs)
    assert result[0].title == "Título JSON-LD"
    assert result[0].extraction_method == "json-ld"

def test_empty_javascript_shell_is_not_fabricated_into_job():
    html = '<html><div id="root"></div><script>window.__INITIAL_STATE__ = {}</script></html>'
    url = "https://empresa.gupy.io/candidates/jobs/123"
    assert enrich_jobs_from_ats_html(html, url, []) == []
