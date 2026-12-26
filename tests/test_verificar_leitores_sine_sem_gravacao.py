from datetime import date
from types import SimpleNamespace

import pytest
import importlib.util
from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))
SCRIPT_PATH = REPO_ROOT / "scripts" / "verificar_leitores_sine_sem_gravacao.py"
_spec = importlib.util.spec_from_file_location("verificar_leitores_sine_sem_gravacao", SCRIPT_PATH)
check = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = check
_spec.loader.exec_module(check)


SINEBAHIA_URL = check.SINEBAHIA_URL
SETADES_URL = check.SETADES_URL
CSV_URL = (
    "https://dados.es.gov.br/dataset/c43d6653-634a-4e6e-bd66-c9ca3f6ee106/"
    "resource/638f5cdd-b8ab-495d-990b-dbacce701ce2/download/vagas_anchieta.csv"
)


def _listing(city, title, quantity=2, status="review", published="2026-12-23"):
    return SimpleNamespace(
        municipality_name=city,
        title=title,
        quantity=quantity,
        status=status,
        publication_date=published,
    )


def test_verification_reads_both_sources_without_worker_or_database(monkeypatch):
    sine_html = "<main><h2>VAGAS PARA SALVADOR DIA 28/12/2026</h2><h3>ATENDENTE</h3><p>02 VAGAS</p></main>"
    csv_html = f'<a href="{CSV_URL}">VAGAS_ANCHIETA</a>'
    csv_body = (
        "VAGA,CODIGO DA VAGA,DESCRICAO DA VAGA,EXIGENCIA DE QUALIFICACAO,"
        "EXIGENCIA DE ESCOLARIZACAO,QUANTIDADE,dataAtualizacao,posto\n"
        "AUXILIAR ADMINISTRATIVO,123,Atendimento,,Ensino médio,2,2026-12-23,Agência de Anchieta\n"
    ).encode()

    def fake_page(url):
        html = sine_html if url == SINEBAHIA_URL else csv_html
        return SimpleNamespace(
            final_url=url,
            html=html,
            status_code=200,
            robots_checked=True,
            redirects=(),
        )

    monkeypatch.setattr(check, "fetch_job_page", fake_page)
    monkeypatch.setattr(check, "fetch_job_csv", lambda url: SimpleNamespace(
        final_url=url, content=csv_body, status_code=200, robots_checked=True, redirects=()
    ))
    monkeypatch.setattr(check, "_load_es_municipalities", lambda: ["Anchieta"])
    monkeypatch.setattr(check, "parse_sinebahia_html", lambda *a, **k: [_listing("Salvador", "ATENDENTE")])
    monkeypatch.setattr(check, "parse_setades_es_csv", lambda *a, **k: [_listing("Anchieta", "AUXILIAR ADMINISTRATIVO")])

    report = check.run_verification(today=date(2026, 12, 26))

    assert report["ok"] is True
    assert report["sources"]["SineBahia"]["stats"]["records"] == 1
    assert report["sources"]["SETADES/ES"]["stats"]["records"] == 1
    assert report["persistence"].startswith("disabled")
    assert report["candidate_creation"] == "disabled"
    assert report["publication"] == "disabled"


def test_sinebahia_redirect_outside_registered_path_is_rejected(monkeypatch):
    monkeypatch.setattr(check, "fetch_job_page", lambda _url: SimpleNamespace(
        final_url="https://www.ba.gov.br/noticias/outro-assunto",
        html="<main>conteúdo</main>",
        status_code=200,
        robots_checked=True,
        redirects=("https://www.ba.gov.br/noticias/outro-assunto",),
    ))
    with pytest.raises(RuntimeError, match="redirecionou para URL fora do cadastro"):
        check._fetch_sinebahia(date(2026, 12, 26), 14)


def test_setades_is_limited_to_three_resources(monkeypatch):
    urls = [CSV_URL.replace("anchieta", city).replace("638f5cdd-b8ab-495d-990b-dbacce701ce2", f"{i:08d}-b8ab-495d-990b-dbacce701ce2") for i, city in enumerate(("anchieta", "serra", "vitoria", "guarapari", "linhares"), start=1)]
    page_html = "".join(f'<a href="{url}">csv</a>' for url in urls)
    monkeypatch.setattr(check, "fetch_job_page", lambda _url: SimpleNamespace(
        final_url=SETADES_URL, html=page_html, status_code=200, robots_checked=True, redirects=()
    ))
    monkeypatch.setattr(check, "_load_es_municipalities", lambda: ["Anchieta", "Serra", "Vitória", "Guarapari", "Linhares"])
    called = []
    monkeypatch.setattr(check, "fetch_job_csv", lambda url: called.append(url) or SimpleNamespace(
        final_url=url, content=b"csv", status_code=200, robots_checked=True, redirects=()
    ))
    monkeypatch.setattr(check, "parse_setades_es_csv", lambda *a, **k: [_listing("Anchieta", "AUXILIAR")])

    metadata, records = check._fetch_setades(date(2026, 12, 26), 14, 3)

    assert len(called) == 3
    assert metadata["resources_selected"] == 3
    assert metadata["resources_processed"] == 3
    assert len(records) == 3


def test_sinebahia_parser_output_must_remain_review_or_stale(monkeypatch):
    monkeypatch.setattr(check, "fetch_job_page", lambda _url: SimpleNamespace(
        final_url=SINEBAHIA_URL,
        html="<main>placeholder</main>",
        status_code=200,
        robots_checked=True,
        redirects=(),
    ))
    monkeypatch.setattr(check, "parse_sinebahia_html", lambda *a, **k: [_listing("Salvador", "ATENDENTE", status="approved")])
    with pytest.raises(RuntimeError, match="fora de review/stale"):
        check._fetch_sinebahia(date(2026, 12, 26), 14)


def test_script_does_not_import_worker_or_repository():
    import ast
    from pathlib import Path

    source = Path(check.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
        elif isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)

    assert "app.official_list_worker" not in imported
    assert "app.repository" not in imported
