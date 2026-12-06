
from types import SimpleNamespace

import pytest

from app.discovery_quality import result_matches_municipality


def result(title, url, snippet):
    return SimpleNamespace(title=title, url=url, snippet=snippet)


def test_confirms_individual_vacancy_with_city_and_state():
    item = result(
        "Auxiliar administrativo em Caxias do Sul - RS",
        "https://empresa.example/vaga/123",
        "Vaga para auxiliar administrativo em Caxias do Sul/RS. Envie seu currículo.",
    )
    assert result_matches_municipality(item, "Caxias do Sul", "RS")


@pytest.mark.parametrize(
    "item",
    [
        result(
            "Vagas de Emprego - Caxias do Sul",
            "https://jornal.example/noticia/vagas-caxias",
            "Sine anuncia oportunidades em Caxias do Sul, RS.",
        ),
        result(
            "Vagas em Caxias do Sul",
            "https://facebook.com/groups/123456",
            "Grupo de empregos de Caxias do Sul, RS.",
        ),
        result(
            "Vagas de emprego em Caxias do Sul - RS",
            "https://www.infojobs.com.br/vagas-de-emprego-em-caxias-do-sul-rs.aspx",
            "Consulte vagas em Caxias do Sul e região.",
        ),
        result(
            "Agência FGTAS/Sine de Caxias do Sul tem 162 vagas",
            "https://fgtas.rs.gov.br/vagas",
            "Agências do Sine de todo o estado do Rio Grande do Sul.",
        ),
    ],
)
def test_does_not_confirm_news_group_listing_or_statewide_source(item):
    assert not result_matches_municipality(item, "Caxias do Sul", "RS")


def test_does_not_confirm_city_mentioned_only_in_national_portal():
    item = result(
        "Buscar Emprego no Sistema Nacional de Emprego (Sine)",
        "https://www.gov.br/pt-br/servicos/buscar-emprego-no-sistema-nacional-de-emprego-sine",
        "Cidadãos podem buscar vagas em Caxias do Sul, RS e outras cidades.",
    )
    assert not result_matches_municipality(item, "Caxias do Sul", "RS")


def test_does_not_confirm_vacancy_in_another_city_of_same_state():
    item = result(
        "Contratando vendedor",
        "https://empresa.example/vaga/456",
        "Vaga para vendedor em Porto Alegre/RS.",
    )
    assert not result_matches_municipality(item, "Caxias do Sul", "RS")


def test_does_not_use_search_query_as_location_evidence():
    item = result(
        "Oportunidades de emprego",
        "https://empresa.example/vagas",
        "Consulte nossas oportunidades e cadastre seu currículo.",
    )
    assert not result_matches_municipality(item, "Caxias do Sul", "RS")

def test_does_not_confirm_city_without_state_uf():
    item = result(
        "Auxiliar administrativo em Caxias do Sul",
        "https://empresa.example/vaga/789",
        "Vaga para auxiliar administrativo em Caxias do Sul.",
    )
    assert not result_matches_municipality(item, "Caxias do Sul", "RS")


def test_confirms_city_with_full_state_name():
    item = result(
        "Auxiliar administrativo em Caxias do Sul",
        "https://empresa.example/vaga/790",
        "Vaga para auxiliar administrativo em Caxias do Sul, Rio Grande do Sul.",
    )
    assert result_matches_municipality(item, "Caxias do Sul", "RS")


def test_does_not_confuse_city_name_with_state_evidence():
    item = result(
        "Auxiliar administrativo em São Paulo",
        "https://empresa.example/vaga/791",
        "Vaga para auxiliar administrativo na cidade de São Paulo.",
    )
    assert not result_matches_municipality(item, "São Paulo", "SP")
    
