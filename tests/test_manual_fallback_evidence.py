import hashlib
import json
from datetime import date

from app import manual_fallback_evidence as handoff


def _fixture(tmp_path, monkeypatch, retrieval_path="tailscale_exit_node_br"):
    pdf = b"%PDF-1.4 fixture bytes"
    pdf_path = tmp_path / "painel.pdf"
    pdf_path.write_bytes(pdf)
    manifest = {
        "schema_version": "1.0",
        "source_robot": "robo1",
        "destination_robot": "robo2",
        "municipality": "Caxias do Sul",
        "state": "RS",
        "ibge_code": "4305108",
        "original_source_url": "https://gcpstorage.caxias.rs.gov.br/painel.pdf",
        "retrieved_at": "2026-12-14T10:00:00-03:00",
        "retrieval_path": retrieval_path,
        "retrieval_status": "downloaded",
        "file_name": "painel.pdf",
        "content_type": "application/pdf",
        "file_size_bytes": len(pdf),
        "sha256": hashlib.sha256(pdf).hexdigest(),
    }
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    monkeypatch.setattr(handoff, "extract_pdf_text", lambda content: {
        "text": "14/12/2026\nFGTAS/SINE de Caxias do Sul - RS\n9374268 - AÇOUGUEIRO",
        "parser": "pypdf", "pages_read": 1,
    })
    monkeypatch.setattr(handoff, "extract_panel_reference_date", lambda text: "2026-12-14")
    monkeypatch.setattr(handoff, "assess_panel_reference_date", lambda panel_date, today=None: ("current", 0))
    monkeypatch.setattr(handoff, "extract_panel_vacancy_records", lambda *args, **kwargs: [{
        "code": "9374268", "title": "AÇOUGUEIRO", "decision": "review", "flags": [],
    }])
    return manifest_path, pdf_path, manifest


def _save_manifest(path, manifest):
    path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")


def test_valid_handoff_extracts_review_only_without_persistence(tmp_path, monkeypatch):
    manifest_path, pdf_path, _ = _fixture(tmp_path, monkeypatch)
    result = handoff.validate_and_extract(manifest_path, pdf_path, today=date(2026, 12, 14))
    assert result["status"] == "validated_read_only"
    assert result["records_count"] == 1
    assert result["records"][0]["decision"] == "review"
    assert "received_via_manual_robo1_handoff" in result["records"][0]["flags"]
    assert result["persistence"] == "none"
    assert result["database_access"] is False
    assert result["queue_access"] is False
    assert result["candidate_creation"] is False
    assert result["publication"] is False


def test_accepts_direct_brazilian_mobile_retrieval(tmp_path, monkeypatch):
    manifest_path, pdf_path, _ = _fixture(
        tmp_path, monkeypatch, retrieval_path="direct_brazilian_mobile_ip"
    )
    result = handoff.validate_and_extract(manifest_path, pdf_path)
    assert result["status"] == "validated_read_only"
    assert result["retrieval_path"] == "direct_brazilian_mobile_ip"
    assert result["persistence"] == "none"
    assert result["database_access"] is False
    assert result["queue_access"] is False


def test_accepts_valid_non_caxias_municipality_manifest(tmp_path, monkeypatch):
    manifest_path, pdf_path, manifest = _fixture(tmp_path, monkeypatch)
    manifest.update({"municipality": "Camaquã", "state": "RS", "ibge_code": "4303509"})
    _save_manifest(manifest_path, manifest)

    result = handoff.validate_and_extract(manifest_path, pdf_path)

    assert result["status"] == "validated_read_only"
    assert result["municipality"] == "Camaquã"
    assert result["state"] == "RS"
    assert result["ibge_code"] == "4303509"
    assert result["persistence"] == "none"


def test_rejects_municipality_and_ibge_code_mismatch(tmp_path, monkeypatch):
    manifest_path, pdf_path, manifest = _fixture(tmp_path, monkeypatch)
    manifest["municipality"] = "Camaquã"
    _save_manifest(manifest_path, manifest)

    result = handoff.validate_and_extract(manifest_path, pdf_path)

    assert result["status"] == "rejected"
    assert result["reason"] == "municipality_state_ibge_code_mismatch"
    assert result["records"] == []
    assert result["persistence"] == "none"


def test_rejects_state_and_ibge_code_mismatch(tmp_path, monkeypatch):
    manifest_path, pdf_path, manifest = _fixture(tmp_path, monkeypatch)
    manifest["state"] = "SC"
    _save_manifest(manifest_path, manifest)

    result = handoff.validate_and_extract(manifest_path, pdf_path)

    assert result["status"] == "rejected"
    assert result["reason"] == "municipality_state_ibge_code_mismatch"


def test_rejects_unknown_ibge_code(tmp_path, monkeypatch):
    manifest_path, pdf_path, manifest = _fixture(tmp_path, monkeypatch)
    manifest["ibge_code"] = "9999999"
    _save_manifest(manifest_path, manifest)

    result = handoff.validate_and_extract(manifest_path, pdf_path)

    assert result["status"] == "rejected"
    assert result["reason"] == "municipality_state_ibge_code_mismatch"


def test_rejects_wrong_robot_direction(tmp_path, monkeypatch):
    manifest_path, pdf_path, manifest = _fixture(tmp_path, monkeypatch)
    manifest["destination_robot"] = "robo1"
    _save_manifest(manifest_path, manifest)
    result = handoff.validate_and_extract(manifest_path, pdf_path)
    assert result["status"] == "rejected"
    assert result["reason"] == "invalid_robot_direction"


def test_rejects_non_gov_source(tmp_path, monkeypatch):
    manifest_path, pdf_path, manifest = _fixture(tmp_path, monkeypatch)
    manifest["original_source_url"] = "https://example.com/painel.pdf"
    _save_manifest(manifest_path, manifest)
    result = handoff.validate_and_extract(manifest_path, pdf_path)
    assert result["reason"] == "original_source_must_be_official_https_gov_br"


def test_rejects_hash_mismatch(tmp_path, monkeypatch):
    manifest_path, pdf_path, manifest = _fixture(tmp_path, monkeypatch)
    manifest["sha256"] = "a" * 64
    _save_manifest(manifest_path, manifest)
    result = handoff.validate_and_extract(manifest_path, pdf_path)
    assert result["reason"] == "sha256_mismatch"


def test_rejects_unsupported_retrieval_path(tmp_path, monkeypatch):
    manifest_path, pdf_path, manifest = _fixture(tmp_path, monkeypatch)
    manifest["retrieval_path"] = "direct_runner"
    _save_manifest(manifest_path, manifest)
    result = handoff.validate_and_extract(manifest_path, pdf_path)
    assert result["reason"] == "unsupported_retrieval_path"


def test_rejects_pdf_name_mismatch(tmp_path, monkeypatch):
    manifest_path, pdf_path, manifest = _fixture(tmp_path, monkeypatch)
    manifest["file_name"] = "other.pdf"
    _save_manifest(manifest_path, manifest)
    result = handoff.validate_and_extract(manifest_path, pdf_path)
    assert result["reason"] == "file_name_mismatch"
