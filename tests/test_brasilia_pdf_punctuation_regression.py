from app.brasilia_pdf_text_fallback import parse_brasilia_six_column_text

def test_both_official_local_trabalho_nao_fixo_rows_are_parsed():
    text = (
        "VAGA: CIDADE: QUANTIDADE: SALÁRIO: EXPERIÊNCIA COMPROVADA: ESCOLARIDADE:\n"
        "ATENDENTE DE LOJAS LOCAL DE TRABALHO NÃO FIXO. 5 R$ 1.790,26 + BENEFÍCIOS SIM MÉDIO COMPLETO "
        "VENDEDOR INTERNO LOCAL DE TRABALHO NÃO FIXO. 10 R$ 1.790,26 + BENEFÍCIOS SIM MÉDIO COMPLETO"
    )
    rows = parse_brasilia_six_column_text(text)
    assert len(rows) == 2
    assert rows[0][:3] == ("ATENDENTE DE LOJAS", "LOCAL DE TRABALHO NÃO FIXO", 5)
    assert rows[1][:3] == ("VENDEDOR INTERNO", "LOCAL DE TRABALHO NÃO FIXO", 10)
    assert sum(row[2] for row in rows) == 15
