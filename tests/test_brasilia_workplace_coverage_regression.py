import pytest

from app.brasilia_pdf_text_fallback import parse_brasilia_six_column_text


HEADER = (
    "VAGA: CIDADE: QUANTIDADE: SALÁRIO: "
    "EXPERIÊNCIA COMPROVADA: ESCOLARIDADE:\n"
)


@pytest.mark.parametrize(
    "workplace",
    [
        "LOCAL DE TRABALHO NÃO FIXO",
        "ÁREA DE DESENVOLVIMENTO ECO",
        "SETOR HABITACIONAL MESTRE D",
        "SETOR HABITACIONAL VICENTE",
        "AREAL",
        "PONTE ALTA NORTE (GAMA)",
        "SETOR RESIDENCIAL MESTRE D",
        "ZONA INDUSTRIAL (GUARÁ)",
        "REGIÃO DOS LAGOS (SOBRADINH",
        "SETOR DE HABITAÇÕES INDIVID",
        "NOVA COLINA (SOBRADINHO)",
    ],
)
def test_text_fallback_recognizes_additional_official_workplaces(workplace):
    text = (
        HEADER
        + f"AUXILIAR DE SERVIÇOS {workplace} 3 "
          "R$ 1.621,00 + BENEFÍCIOS NÃO MÉDIO COMPLETO"
    )

    rows = parse_brasilia_six_column_text(text)

    assert len(rows) == 1
    assert rows[0][0] == "AUXILIAR DE SERVIÇOS"
    assert rows[0][1] == workplace
    assert rows[0][2] == 3
    assert rows[0][3] == "R$ 1.621,00 + BENEFÍCIOS"
    assert rows[0][4] == "NÃO"
    assert rows[0][5] == "MÉDIO COMPLETO"


def test_text_fallback_normalizes_multiline_job_title_and_keeps_following_row():
    text = (
        HEADER
        + "INSTALADOR DE TUBULAÇÕES DE GÁS COMBUSTÍVEL (PRODUÇÃO E\n"
          "DISTRIBUIÇÃO) CRUZEIRO VELHO 2 R$ 2.300,00 + BENEFÍCIOS "
          "NÃO MÉDIO COMPLETO\n"
        + "AÇOUGUEIRO AREAL 4 R$ 2.190,00 + BENEFÍCIOS "
          "SIM FUNDAMENTAL COMPLETO"
    )

    rows = parse_brasilia_six_column_text(text)

    assert len(rows) == 2
    assert rows[0][0] == (
        "INSTALADOR DE TUBULAÇÕES DE GÁS COMBUSTÍVEL (PRODUÇÃO E DISTRIBUIÇÃO)"
    )
    assert rows[0][1] == "CRUZEIRO VELHO"
    assert rows[0][2] == 2
    assert rows[1][0] == "AÇOUGUEIRO"
    assert rows[1][1] == "AREAL"


def test_text_fallback_still_rejects_arbitrary_unknown_workplace():
    text = (
        HEADER
        + "CARGO SEM LOCALIDADE 2 R$ 1.000,00 + BENEFÍCIOS NÃO MÉDIO COMPLETO"
    )

    assert parse_brasilia_six_column_text(text) == []
