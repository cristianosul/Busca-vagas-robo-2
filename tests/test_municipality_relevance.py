import pytest

from app.municipality_relevance import result_matches_municipality


@pytest.mark.parametrize("result", [
    {
        "title": "SINE Maracanaú tem 139 vagas de emprego",
        "snippet": "Oportunidades em Maracanaú, Ceará.",
        "url": "https://www.maracanau.ce.gov.br/sine-municipal-tem-vagas",
    },
    {
        "title": "Buscar emprego no Sistema Nacional de Emprego (SINE)",
        "snippet": "Serviço público para todo o Brasil.",
        "url": "https://www.gov.br/pt-br/servicos/buscar-emprego-no-sistema-nacional-de-emprego-sine",
    },
])
def test_rejects_other_city_or_national_service_for_bahia_municipality(result):
    assert not result_matches_municipality(result, "Ibotirama", "BA")


def test_accepts_matching_city_and_state_in_title():
    result = {
        "title": "Vaga de auxiliar em Ibotirama - BA",
        "snippet": "Empresa contrata em Ibotirama/BA.",
        "url": "https://empresa.example/vagas/123",
    }
    assert result_matches_municipality(result, "Ibotirama", "BA")


def test_accepts_state_abbreviation_in_official_hostname():
    result = {
        "title": "SINE Maracanaú tem vagas",
        "snippet": "Oportunidades disponíveis em Maracanaú.",
        "url": "https://www.maracanau.ce.gov.br/vagas",
    }
    assert result_matches_municipality(result, "Maracanaú", "CE")


def test_rejects_city_name_without_state_evidence():
    result = {
        "title": "Vagas em Caxias do Sul",
        "snippet": "Oportunidades abertas na cidade.",
        "url": "https://empresa.example/vagas",
    }
    assert not result_matches_municipality(result, "Caxias do Sul", "RS")
