import json
from pathlib import Path
import importlib.util

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "validar_locais_trabalho_sinebahia_ibge.py"
spec = importlib.util.spec_from_file_location("validar_locais_sinebahia", SCRIPT)
validator = importlib.util.module_from_spec(spec)
spec.loader.exec_module(validator)


def _catalog():
    return [
        {"municipio": "Lauro de Freitas", "codigo_ibge": "2919207", "uf": "Bahia"},
        {"municipio": "Simões Filho", "codigo_ibge": "2930709", "uf": "Bahia"},
        {"municipio": "Itajuípe", "codigo_ibge": "2915502", "uf": "Bahia"},
        {"municipio": "Poções", "codigo_ibge": "2925105", "uf": "Bahia"},
        {"municipio": "Brumado", "codigo_ibge": "2904605", "uf": "Bahia"},
        {"municipio": "Vitória da Conquista", "codigo_ibge": "2933307", "uf": "Bahia"},
        {"municipio": "Barra do Choça", "codigo_ibge": "2902906", "uf": "Bahia"},
    ]


def test_exact_municipality_is_confirmed():
    result = validator.validate_workplace_evidence("Trabalhar em Lauro de Freitas", _catalog())
    assert result["status"] == "confirmado"
    assert result["municipio"] == "Lauro de Freitas"
    assert result["codigo_ibge"] == "2919207"


def test_accents_and_case_are_normalized():
    result = validator.validate_workplace_evidence("TRABALHAR EM SIMOES FILHO", _catalog())
    assert result["status"] == "confirmado"
    assert result["codigo_ibge"] == "2930709"


def test_abbreviated_lauro_is_ambiguous_not_confirmed():
    result = validator.validate_workplace_evidence("Trabalhar em Lauro", _catalog())
    assert result["status"] == "ambiguo"
    assert result["municipio"] is None
    assert [item["municipio"] for item in result["candidatos"]] == ["Lauro de Freitas"]


def test_two_municipalities_are_not_auto_selected():
    result = validator.validate_workplace_evidence(
        ["Trabalhar em Vitória da Conquista", "Trabalhar em Barra do Choça"], _catalog()
    )
    assert result["status"] == "ambiguo"
    assert result["municipio"] is None
    assert len(result["candidatos"]) == 2


def test_pipe_separated_evidence_is_validated_as_distinct_places():
    result = validator.validate_workplace_evidence(
        "Trabalhar em Itajuípe | Trabalhar em Barra do Choça", _catalog()
    )
    assert result["status"] == "ambiguo"
    assert result["municipio"] is None
    assert len(result["candidatos"]) == 2


def test_unknown_text_is_not_mapped():
    result = validator.validate_workplace_evidence(
        "Trabalhar em Estação da Embasa na BA-415", _catalog()
    )
    assert result["status"] == "ambiguo"
    assert result["municipio"] is None


def test_record_enrichment_does_not_change_section_city_or_status():
    row = {"municipality_name": "Salvador", "status": "review", "workplace_evidence": "Trabalhar em Itajuípe"}
    result = validator.validate_record_workplace(row, _catalog())
    assert result["municipality_name"] == "Salvador"
    assert result["status"] == "review"
    assert result["workplace_municipality"] == "Itajuípe"
    assert result["workplace_ibge_code"] == "2915502"


def test_empty_evidence_is_not_identified():
    result = validator.validate_workplace_evidence([], _catalog())
    assert result["status"] == "nao_identificado"


def test_catalog_loader_reads_repository_shape(tmp_path):
    path = tmp_path / "municipios.json"
    path.write_text(json.dumps({"municipios": _catalog()}), encoding="utf-8")
    loaded = validator.load_ibge_catalog(path)
    assert len(loaded) == 7


def test_real_repository_catalog_contains_itajuipe_and_lauro_de_freitas():
    path = ROOT / "data" / "ibge" / "municipios.json"
    if not path.exists():
        return
    loaded = validator.load_ibge_catalog(path)
    by_code = {row["codigo_ibge"]: row["municipio"] for row in loaded}
    assert by_code["2915502"] == "Itajuípe"
    assert by_code["2919207"] == "Lauro de Freitas"
