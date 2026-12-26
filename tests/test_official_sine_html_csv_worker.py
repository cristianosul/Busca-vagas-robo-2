from types import SimpleNamespace

from app import official_list_worker as worker

SINEBAHIA_URL = "https://www.ba.gov.br/trabalho/280/vagas-do-dia-sinebahia"
SETADES_URL = "https://dados.es.gov.br/dataset/vagas-de-emprego"
SETADES_CSV_URL = (
    "https://dados.es.gov.br/dataset/c43d6653-634a-4e6e-bd66-c9ca3f6ee106/"
    "resource/638f5cdd-b8ab-495d-990b-dbacce701ce2/download/vagas_anchieta.csv"
)


def _source(url, state, city, title):
    return {
        "id": 1,
        "state": state,
        "municipality_name": city,
        "category": f"municipality:{state}",
        "normalized_url": url,
        "result": {"title": title, "snippet": "Página oficial de vagas de emprego."},
    }


def _prepare(monkeypatch, source, city_index):
    saved = []
    monkeypatch.setenv("PUBLISHING_ENABLED", "false")
    monkeypatch.setattr(worker, "init_db", lambda: None)
    monkeypatch.setattr(worker, "_load_discoveries", lambda _limit: [source])
    monkeypatch.setattr(worker, "_municipalities_by_state", lambda: city_index)
    monkeypatch.setattr(
        worker,
        "save_official_vacancy_listing",
        lambda payload, source_key: saved.append(payload) or True,
    )
    return saved


def test_worker_processes_sinebahia_html_as_review_without_creating_candidates(monkeypatch):
    source = _source(SINEBAHIA_URL, "BA", "Feira de Santana", "Vagas do Dia - SineBahia")
    saved = _prepare(monkeypatch, source, {"feira de santana": {"BA"}})
    html = """
    <main>
      <h2>VAGAS PARA FEIRA DE SANTANA DIA 28/12/2026</h2>
      <h3>OPERADOR DE CAIXA</h3><p>01 VAGA</p>
    </main>
    """
    monkeypatch.setattr(
        worker,
        "fetch_job_page",
        lambda _url: SimpleNamespace(final_url=SINEBAHIA_URL, html=html),
    )
    summary = worker.run_worker(source_limit=1, max_documents_per_source=1)
    assert summary.documents_processed == 1
    assert summary.listings_saved == 1
    assert summary.failed == 0
    assert saved[0]["verified_sine_source_id"] == "sinebahia_ba_vagas"
    assert saved[0]["sine_source_verification_status"] == "verified_official_sine_source"
    assert saved[0]["availability_status"] == "not_confirmed"
    assert saved[0]["status"] == "review"
    assert saved[0]["publication_date"] == "2026-12-28"


def test_worker_discovers_and_processes_only_ibge_matched_setades_csv(monkeypatch):
    source = _source(SETADES_URL, "ES", "Anchieta", "Vagas das agências estaduais do trabalhador")
    saved = _prepare(monkeypatch, source, {"anchieta": {"ES"}})
    page_html = f'<a href="{SETADES_CSV_URL}">VAGAS_ANCHIETA</a>'
    csv_text = (
        "VAGA,CODIGO DA VAGA,DESCRICAO DA VAGA,EXIGENCIA DE QUALIFICACAO,"
        "EXIGENCIA DE ESCOLARIZACAO,QUANTIDADE,dataAtualizacao,posto\n"
        "AUXILIAR ADMINISTRATIVO,12345,Atender clientes,Experiência em atendimento,"
        "Ensino médio completo,2,2026-12-23T03:00:00,Agência do Trabalhador de Anchieta\n"
    )
    monkeypatch.setattr(
        worker,
        "fetch_job_page",
        lambda _url: SimpleNamespace(final_url=SETADES_URL, html=page_html),
    )
    monkeypatch.setattr(
        worker,
        "fetch_job_csv",
        lambda _url: SimpleNamespace(final_url=SETADES_CSV_URL, content=csv_text.encode("utf-8")),
    )
    summary = worker.run_worker(source_limit=1, max_documents_per_source=1)
    assert summary.documents_found == 1
    assert summary.documents_processed == 1
    assert summary.listings_saved == 1
    assert summary.failed == 0
    assert saved[0]["municipality_name"] == "Anchieta"
    assert saved[0]["state"] == "ES"
    assert saved[0]["verified_sine_source_id"] == "setades_es_vagas"
    assert saved[0]["sine_source_verification_status"] == "verified_official_sine_source"
    assert saved[0]["availability_status"] == "not_confirmed"
    assert saved[0]["status"] == "review"
