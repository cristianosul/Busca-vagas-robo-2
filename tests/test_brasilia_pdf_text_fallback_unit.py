from app.brasilia_pdf_text_fallback import parse_brasilia_six_column_text


TEXT = """Vagas atualizadas em 10/12/2026, às 16h26
VAGA: CIDADE: QUANTIDADE: SALÁRIO: EXPERIÊNCIA COMPROVADA: ESCOLARIDADE:
AÇOUGUEIRO CEILÂNDIA NORTE 10 R$ 2.590,00 + BENEFÍCIOS SIM NÃO EXIGIDA
AÇOUGUEIRO ASA NORTE 5 R$ 2.190,00 + BENEFÍCIOS NÃO FUNDAMENTAL COMPLETO
AUXILIAR DE LINHA DE PRODUÇÃO SAMAMBAIA SUL 5 R$ 1.621,00 + BENEFÍCIOS NÃO MÉDIO INCOMPLETOAUXILIAR DE LINHA DE PRODUÇÃO ASA SUL 5 R$ 1.778,71 + BENEFÍCIOS NÃO FUNDAMENTAL COMPLETO
INSTALADOR DE SISTEMAS ELETROELETRÔNICOS DE SEGURANÇA RIACHO FUNDO II 1 R$ 2.300,00 + BENEFÍCIOS NÃO MÉDIO COMPLETO
"""


def test_text_fallback_parses_rows_and_separates_concatenated_records():
    rows = parse_brasilia_six_column_text(TEXT)

    assert len(rows) == 5
    assert rows[0] == (
        "AÇOUGUEIRO", "CEILÂNDIA NORTE", 10,
        "R$ 2.590,00 + BENEFÍCIOS", "SIM", "NÃO EXIGIDA",
    )
    assert rows[2][0] == "AUXILIAR DE LINHA DE PRODUÇÃO"
    assert rows[2][1] == "SAMAMBAIA SUL"
    assert rows[3][1] == "ASA SUL"
    assert rows[4][1] == "RIACHO FUNDO II"


def test_text_fallback_rejects_missing_header_and_unrecognized_location():
    assert parse_brasilia_six_column_text("AÇOUGUEIRO ASA NORTE 2 R$ 1.000,00") == []

    text = """VAGA: CIDADE: QUANTIDADE: SALÁRIO: EXPERIÊNCIA COMPROVADA: ESCOLARIDADE:
CARGO SEM LOCALIDADE 2 R$ 1.000,00 + BENEFÍCIOS NÃO MÉDIO COMPLETO
AÇOUGUEIRO ASA NORTE 1 R$ 1.200,00 + BENEFÍCIOS NÃO FUNDAMENTAL COMPLETO
"""
    rows = parse_brasilia_six_column_text(text)
    assert len(rows) == 1
    assert rows[0][0] == "AÇOUGUEIRO"
