from collections import Counter
from datetime import date
from pathlib import Path

from app.manual_fallback_evidence import validate_and_extract


FIXTURES = Path(__file__).parent / "fixtures" / "caxias_fgtas_2026_12_14"
MANIFEST = FIXTURES / "manifesto-fallback-caxias-2026-12-14.json"
PDF = FIXTURES / "48c205d5-1e56-423d-af7f-198515b59797.pdf"


def test_robo1_to_robo2_handoff_parses_original_caxias_pdf_read_only():
    """Executa o fluxo real do manifesto + PDF original, sem persistência."""
    result = validate_and_extract(MANIFEST, PDF, today=date(2026, 12, 14))

    assert result["status"] == "validated_read_only"
    assert result["municipality"] == "Caxias do Sul"
    assert result["state"] == "RS"
    assert result["ibge_code"] == "4305108"
    assert result["sha256"] == (
        "928e3e00bef3768cd71681be509904a3b6b1ec52ed41d3f0b89f9b9616e98b06"
    )
    assert result["file_size_bytes"] == 285285
    assert result["pages_read"] == 11
    assert result["panel_reference_date"] == "2026-12-14"
    assert result["panel_reference_date_status"] == "current"

    records = result["records"]
    assert result["records_count"] == 71
    assert len(records) == 71
    by_code = {record["code"]: record for record in records}
    assert len(by_code) == 71

    statuses = Counter(record["municipality_status"] for record in records)
    assert statuses == {
        "confirmed_for_municipality": 68,
        "other_location_named": 3,
    }

    expected_other_cities = {
        "9323865": "GARIBALDI",
        "9266144": "FLORES DA CUNHA",
        "9349451": "FARROUPILHA",
    }
    for code, city in expected_other_cities.items():
        record = by_code[code]
        assert record["municipality_status"] == "other_location_named"
        assert record["other_municipality_named"] == city
        assert record["decision"] == "review"

    # Expressões de função e bairros do PDF não podem virar municípios.
    for code in ("9243862", "9337258", "9346531", "9374653"):
        record = by_code[code]
        assert record["municipality_status"] == "confirmed_for_municipality"
        assert record["other_municipality_named"] is None
        assert record["location_inherited_from_panel_header"] is True

    assert all(record["decision"] == "review" for record in records)
    assert all(record["application_url"] is None for record in records)
    assert result["decision"] == "review"
    assert result["persistence"] == "none"
    assert result["database_access"] is False
    assert result["queue_access"] is False
    assert result["candidate_creation"] is False
    assert result["publication"] is False
