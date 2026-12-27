from datetime import date
from pathlib import Path
from types import SimpleNamespace
import importlib.util
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
SCRIPT = ROOT / "scripts" / "auditar_sinebahia_sem_gravacao.py"
spec = importlib.util.spec_from_file_location("auditar_sinebahia_sem_gravacao_test", SCRIPT)
audit = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = audit
spec.loader.exec_module(audit)


def _row(**overrides):
    values = dict(
        municipality_name="Salvador", state="BA", title="AUXILIAR DE LIMPEZA",
        quantity=2, status="review", publication_date="2026-12-23",
        source_published_date="2024-02-22", source_updated_date="2026-12-23",
        source_updated_at="2026-12-23T16:35", service_date="2026-12-28",
        special_category=None, salary=None, education="Ensino médio",
        experience=None, section_municipality_name="Salvador", service_unit=None,
        workplace=None, workplace_evidence=(), source_row_occurrence=None,
        warnings=("Disponibilidade não confirmada",), details="Requisitos da vaga",
        source_url="https://www.ba.gov.br/trabalho/280/vagas-do-dia-sinebahia",
        document_url="https://www.ba.gov.br/trabalho/280/vagas-do-dia-sinebahia",
    )
    values.update(overrides)
    return SimpleNamespace(**values)


def test_audit_counts_all_records_and_preserves_duplicate_occurrences():
    first = _row(source_row_occurrence=1, details="Requisitos da vaga\nOcorrência repetida no documento: 1/2")
    second = _row(source_row_occurrence=2, details="Requisitos da vaga\nOcorrência repetida no documento: 2/2")
    report = audit.audit_records([first, second], today=date(2026, 12, 27))
    assert report["records"] == 2
    assert report["vacancy_quantity_sum"] == 4
    assert report["duplicate_groups"] == 1
    assert report["duplicate_occurrences"] == 2
    assert [row["record_number"] for row in report["rows"]] == [1, 2]
    assert [row["duplicate_group_size"] for row in report["rows"]] == [2, 2]
    assert report["all_records_review_or_stale"] is True


def test_audit_separates_page_update_and_service_date_and_flags_future_service():
    row = _row(service_date="2026-12-28", source_updated_date="2026-12-23")
    report = audit.audit_records([row], today=date(2026, 12, 27))
    flags = report["rows"][0]["audit_flags"]
    assert report["rows"][0]["publication_date"] == "2026-12-23"
    assert report["rows"][0]["service_date"] == "2026-12-28"
    assert "future_service_date" in flags
    assert "future_page_update_date" not in flags


def test_audit_marks_workplace_evidence_without_reassigning_city():
    row = _row(workplace_evidence=("Trabalhar em Lauro de Freitas",))
    report = audit.audit_records([row], today=date(2026, 12, 27))
    audited = report["rows"][0]
    assert audited["municipality_name"] == "Salvador"
    assert audited["workplace"] is None
    assert "explicit_workplace_evidence_requires_ibge_validation" in audited["audit_flags"]
    assert report["records_with_workplace_evidence"] == 1


def test_audit_refuses_any_status_outside_review_or_stale():
    import pytest
    with pytest.raises(RuntimeError, match="fora de review/stale"):
        audit.audit_records([_row(status="approved")], today=date(2026, 12, 27))


def test_artifacts_include_every_record_and_csv_columns(tmp_path):
    report = audit.audit_records([_row(), _row(municipality_name="Jequié", title="RECEPCIONISTA")], today=date(2026, 12, 27))
    json_path, csv_path = audit.write_artifacts(report, tmp_path)
    import csv
    import json
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    with csv_path.open(encoding="utf-8-sig", newline="") as source:
        rows = list(csv.DictReader(source))
    assert len(payload["rows"]) == 2
    assert len(rows) == 2
    assert rows[1]["municipality_name"] == "Jequié"


def test_audit_script_does_not_import_worker_or_repository():
    import ast
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
        elif isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
    assert "app.official_list_worker" not in imported
    assert "app.repository" not in imported


def test_run_audit_requires_publishing_disabled_and_no_database(monkeypatch):
    monkeypatch.setenv("PUBLISHING_ENABLED", "false")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("NEON_DATABASE_URL", raising=False)
    monkeypatch.setattr(audit.BASE, "_fetch_sinebahia", lambda today, stale: ({"http_status": 200}, [_row()]))
    report, metadata = audit.run_audit(today=date(2026, 12, 27))
    assert report["records"] == 1
    assert report["persistence"] == "disabled"
    assert report["candidate_creation"] == "disabled"
    assert report["publication"] == "disabled"
    assert metadata["http_status"] == 200


def test_run_audit_refuses_database_credentials(monkeypatch):
    import pytest
    monkeypatch.setenv("PUBLISHING_ENABLED", "false")
    monkeypatch.setenv("DATABASE_URL", "postgresql://must-not-be-used")
    monkeypatch.delenv("NEON_DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError, match="não pode receber credenciais"):
        audit.run_audit(today=date(2026, 12, 27))


def test_run_audit_refuses_enabled_publication(monkeypatch):
    import pytest
    monkeypatch.setenv("PUBLISHING_ENABLED", "true")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("NEON_DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError, match="PUBLISHING_ENABLED=false"):
        audit.run_audit(today=date(2026, 12, 27))
