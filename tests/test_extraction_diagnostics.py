from types import SimpleNamespace
from app.extraction_diagnostics import diagnose_extraction

def test_identifies_server_rendered_job_fields():
    job = SimpleNamespace(title="Analista", company="Empresa X", description="Descrição da oportunidade")
    assert diagnose_extraction("<h1>Analista</h1>", [job])["status"] == "extracted"

def test_identifies_javascript_shell_without_job_data():
    html = '<html><script src="/assets/app.js"></script><div id="root"></div><script>window.__NEXT_DATA__ = {};</script></html>'
    assert diagnose_extraction(html, [])["status"] == "javascript_render_required"

def test_script_tag_alone_is_not_enough_to_classify_javascript_shell():
    html = "<html><script>console.log('hello')</script></html>"
    assert diagnose_extraction(html, [])["status"] == "no_job_content"

def test_identifies_page_without_job_content():
    assert diagnose_extraction("<html><h1>Bem-vindo</h1></html>", [])["status"] == "no_job_content"

def test_application_link_counts_as_material_extraction():
    job = SimpleNamespace(title=None, company=None, description=None, requirements=None,
        location=None, date_posted=None, valid_through=None,
        application_urls=("https://jobs.example/apply/1",), identifier=None, job_url=None)
    assert diagnose_extraction("<html></html>", [job])["status"] == "extracted"
