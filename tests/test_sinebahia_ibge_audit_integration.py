from datetime import date
from pathlib import Path
from types import SimpleNamespace
import csv
import importlib.util
import json
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
SCRIPT = ROOT / "scripts" / "auditar_sinebahia_sem_gravacao.py"
spec = importlib.util.spec_from_file_location("auditar_sinebahia_ibge_integration_test", SCRIPT)
audit = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = audit
spec.loader.exec_module(audit)


def _row(*, title, workplace_evidence, status="review"):
    return SimpleNamespace(
        municipality_name="Salvador", state="BA", title=title, quantity=2,
        status=status, publication_date="2026-12-28", source_published_date="2026-12-28",
        source_updated_date="2026-12-28", source_updated_at="2026-12-28T16:35",
        service_date="2026-12-29", special_category=None, salary=None,
        education=None, experience=None, section_municipality_name="Salvador",
        service_unit=None, workplace=None, workplace_evidence=(workplace_evidence,),
        source_row_occurrence=None, warnings=(), details="Detalhes da vaga",
        source_url="https://www.ba.gov.br/trabalho/280/vagas-do-dia-sinebahia",
        document_url="https://www.ba.gov.br/trabalho/280/vagas-do-dia-sinebahia",
    )


def test_real_ibge_catalog_loads_5571_municipalities_and_target_codes():
    catalog = audit.IBGE_VALIDATOR.load_ibge_catalog(audit.IBGE_CATALOG_PATH)
    assert len(catalog) >= 2
    by_code = {row["codigo_ibge"]: row["municipio"] for row in catalog}
    assert by_code["2915502"] == "Itajuípe"
    assert by_code["2919207"] == "Lauro de Freitas"


def test_audit_report_confirms_itajuipe_and_keeps_lauro_ambiguous():
    catalog = audit.IBGE_VALIDATOR.load_ibge_catalog(audit.IBGE_CATALOG_PATH)
    report = audit.audit_records(
        [
            _row(title="SUPERVISOR DE COSTURA", workplace_evidence="Trabalhar em Itajuípe"),
            _row(title="OPERADOR DE EMPILHADEIRA", workplace_evidence="Trabalhar em Lauro"),
        ],
        today=date(2026, 12, 28),
        ibge_catalog=catalog,
    )
    itajuipe, lauro = report["rows"]

    assert itajuipe["workplace_ibge_status"] == "confirmado"
    assert itajuipe["workplace_municipality"] == "Itajuípe"
    assert itajuipe["workplace_ibge_code"] == "2915502"

    assert lauro["workplace_ibge_status"] == "ambiguo"
    assert lauro["workplace_municipality"] is None
    assert lauro["workplace_ibge_candidates"] == "Lauro de Freitas"

    for row in report["rows"]:
        assert row["municipality_name"] == "Salvador"
        assert row["workplace"] is None
        assert row["status"] == "review"

    assert report["workplace_ibge_validation_counts"] == {
        "confirmado": 1, "ambiguo": 1, "nao_identificado": 0
    }
    assert report["records_with_ibge_confirmed_workplace"] == 1
    assert report["records_with_ambiguous_workplace"] == 1
    assert report["all_records_review_or_stale"] is True


def test_json_csv_and_markdown_expose_ibge_validation(tmp_path):
    catalog = audit.IBGE_VALIDATOR.load_ibge_catalog(audit.IBGE_CATALOG_PATH)
    report = audit.audit_records(
        [_row(title="AUXILIAR DE PRODUÇÃO", workplace_evidence="Trabalhar em Itajuípe")],
        today=date(2026, 12, 28), ibge_catalog=catalog,
    )
    json_path, csv_path = audit.write_artifacts(report, tmp_path)
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    with csv_path.open(encoding="utf-8-sig", newline="") as source:
        rows = list(csv.DictReader(source))

    assert payload["rows"][0]["workplace_ibge_code"] == "2915502"
    assert rows[0]["workplace_municipality"] == "Itajuípe"
    assert rows[0]["workplace_ibge_status"] == "confirmado"
    markdown = audit.render_markdown(report)
    assert "Validação IBGE dos locais de trabalho" in markdown
    assert "IBGE 2915502" in markdown
    assert "Todos permanecem em review/stale: **SIM**" in markdown
