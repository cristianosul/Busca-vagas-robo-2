from types import SimpleNamespace

from app import discovery_quality
from app.municipality_pilot_verified import (
    _apply_verified_individual_type,
    _is_employment_roundup_result,
)


def test_verified_original_vacancy_page_corrects_false_news_type():
    quality = {
        "result_type": "news",
        "geographic_scope": "state",
        "location_status": "consistent",
        "flags": ["result_type_news", "source_scope_state"],
    }
    verification = {
        "purpose": "individual_vacancy",
        "vacancy_signals": True,
        "city_evidence": ["Workplace: Caxias do Sul - RS"],
    }
    updated = _apply_verified_individual_type(quality, verification)
    assert updated["result_type"] == "individual_vacancy"
    assert updated["location_status"] == "consistent"
    assert "result_type_news" not in updated["flags"]
    assert "source_scope_state" in updated["flags"]


def test_verified_page_without_city_evidence_is_not_reclassified():
    quality = {"result_type": "news", "flags": ["result_type_news"]}
    verification = {
        "purpose": "individual_vacancy",
        "vacancy_signals": True,
        "city_evidence": [],
    }
    assert _apply_verified_individual_type(quality, verification)["result_type"] == "news"


def test_roundup_result_requires_locality_and_employment_context(monkeypatch):
    monkeypatch.setattr(discovery_quality, "classify_type", lambda *args: "news")
    match = SimpleNamespace(
        title="Vagas de emprego em Caxias do Sul: FGTAS/Sine",
        url="https://www.radiocaxias.com.br/vagas-de-emprego-caxias-do-sul/",
        snippet="A agência FGTAS/Sine divulga vagas em Caxias do Sul.",
    )
    municipality = SimpleNamespace(name="Caxias do Sul", state="RS")
    assert _is_employment_roundup_result(match, municipality)

    wrong_city = SimpleNamespace(**{**match.__dict__, "snippet": "Vagas em Recife no SINE."})
    assert not _is_employment_roundup_result(wrong_city, municipality)
