import csv
import json
import os
from pathlib import Path
import importlib.util
import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "enriquecer_auditoria_sinebahia_ibge.py"
spec = importlib.util.spec_from_file_location("enriquecer_sinebahia_ibge", SCRIPT)
enricher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(enricher)


def catalog():
    return [
        {"municipio": "Lauro de Freitas", "codigo_ibge": "2919207", "uf": "Bahia"},
        {"municipio": "Itajuípe", "codigo_ibge": "2915502", "uf": "Bahia"},
    ]


def make_report():
    return {
        "records": 3,
        "status_counts": {"review": 3},
        "rows": [
            {"record_number": 1, "municipality_name": "Jequié", "status": "review", "workplace": None,
             "workplace_evidence": "Trabalhar em Itajuípe", "audit_flags": "explicit_workplace_evidence_requires_ibge_validation"},
            {"record_number": 2, "municipality_name": "Salvador", "status": "review", "workplace": None,
             "workplace_evidence": "Trabalhar em Lauro", "audit_flags": "explicit_workplace_evidence_requires_ibge_validation"},
            {"record_number": 3, "municipality_name": "Salvador", "status": "review", "workplace": None,
             "workplace_evidence": "", "audit_flags": "pcd_opportunity"},
        ],
    }


def test_itajuipe_confirmed_and_lauro_ambiguous_without_approving_rows():
    report = enricher.enrich_report(make_report(), catalog())
    itajuipe, lauro, empty = report["rows"]
    assert itajuipe["workplace_ibge_status"] == "confirmado"
    assert itajuipe["workplace_municipality"] == "Itajuípe"
    assert itajuipe["workplace_ibge_code"] == "2915502"
    assert lauro["workplace_ibge_status"] == "ambiguo"
    assert lauro["workplace_municipality"] is None
    assert lauro["workplace_ibge_candidates"] == "Lauro de Freitas"
    assert empty["workplace_ibge_status"] == "nao_identificado"
    assert all(row["status"] == "review" for row in report["rows"])
    assert report["workplace_validation_counts"] == {
        "confirmado": 1, "ambiguo": 1, "nao_identificado": 1
    }
    assert itajuipe["municipality_name"] == "Jequié"
    assert lauro["municipality_name"] == "Salvador"


def test_multiple_evidence_items_remain_ambiguous():
    report = {"rows": [{
        "municipality_name": "Salvador", "status": "review", "workplace": None,
        "workplace_evidence": "Trabalhar em Itajuípe | Trabalhar em Lauro",
        "audit_flags": "",
    }]}
    result = enricher.enrich_report(report, catalog())["rows"][0]
    assert result["workplace_ibge_status"] == "ambiguo"
    assert result["workplace_municipality"] is None


def test_enrich_files_updates_json_and_csv_only(tmp_path, monkeypatch):
    monkeypatch.setenv("PUBLISHING_ENABLED", "false")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("NEON_DATABASE_URL", raising=False)
    json_path = tmp_path / "report.json"
    csv_path = tmp_path / "report.csv"
    catalog_path = tmp_path / "municipios.json"
    json_path.write_text(json.dumps(make_report()), encoding="utf-8")
    with csv_path.open("w", encoding="utf-8-sig", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=["record_number", "municipality_name", "status", "workplace", "workplace_evidence", "audit_flags"])
        writer.writeheader()
        writer.writerows(make_report()["rows"])
    catalog_path.write_text(json.dumps({"ano_referencia": 2025, "total_municipios": 2, "municipios": catalog()}), encoding="utf-8")

    result = enricher.enrich_files(json_path, csv_path, catalog_path)
    saved = json.loads(json_path.read_text(encoding="utf-8"))
    with csv_path.open(encoding="utf-8-sig", newline="") as source:
        rows = list(csv.DictReader(source))
    assert result["workplace_ibge_catalog"]["ano_referencia"] == 2025
    assert saved["rows"][0]["workplace_ibge_code"] == "2915502"
    assert len(rows) == 3
    assert rows[1]["workplace_ibge_status"] == "ambiguo"


def test_refuses_publication_enabled(monkeypatch, tmp_path):
    monkeypatch.setenv("PUBLISHING_ENABLED", "true")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("NEON_DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError, match="PUBLISHING_ENABLED=false"):
        enricher.enrich_files(tmp_path / "x.json", tmp_path / "x.csv", tmp_path / "ibge.json")


def test_refuses_database_credentials(monkeypatch, tmp_path):
    monkeypatch.setenv("PUBLISHING_ENABLED", "false")
    monkeypatch.setenv("DATABASE_URL", "postgresql://must-not-be-used")
    monkeypatch.delenv("NEON_DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError, match="credenciais de banco"):
        enricher.enrich_files(tmp_path / "x.json", tmp_path / "x.csv", tmp_path / "ibge.json")


def test_refuses_approved_or_other_statuses():
    report = {"rows": [{"municipality_name": "Salvador", "status": "approved", "workplace": None,
                        "workplace_evidence": "Trabalhar em Itajuípe", "audit_flags": ""}]}
    with pytest.raises(RuntimeError, match="fora de review/stale"):
        enricher.enrich_report(report, catalog())
