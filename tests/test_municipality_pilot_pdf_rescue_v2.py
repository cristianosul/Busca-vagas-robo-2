from app import pilot_pdf_panel
from app.municipality_pilot_pdf_rescue_v2 import _broaden_code_detection


def test_variable_length_code_is_extracted_and_original_code_preserved(monkeypatch):
    text = (
        "14/12/2026\n"
        "A FGTAS/SINE de Caxias do Sul - RS oferece vagas para 14/12/2026.\n"
        "123456 - AUXILIAR DE PRODUÇÃO - OBRIGATÓRIO ENSINO FUNDAMENTAL.\n"
        "12345678 - OPERADOR DE MÁQUINAS - EXPERIÊNCIA COMPROVADA.\n"
    )
    records = _broaden_code_detection(
        text, "Caxias do Sul", "RS",
        "https://gcpstorage.caxias.rs.gov.br/painel.pdf",
    )
    assert [item["code"] for item in records] == ["123456", "12345678"]
    assert all(item["decision"] == "review" for item in records)
    assert all(
        "variable_length_job_code_normalized" in item["flags"]
        for item in records
    )


def test_seven_digit_code_keeps_original_parser_behavior():
    text = (
        "14/12/2026\n"
        "A FGTAS/SINE de Caxias do Sul - RS oferece vagas para 14/12/2026.\n"
        "9374268 - AÇOUGUEIRO - OBRIGATÓRIO ENSINO FUNDAMENTAL.\n"
    )
    records = _broaden_code_detection(
        text, "Caxias do Sul", "RS",
        "https://gcpstorage.caxias.rs.gov.br/painel.pdf",
    )
    assert len(records) == 1
    assert records[0]["code"] == "9374268"
    assert records[0]["municipality_status"] == "confirmed_for_municipality"
    assert records[0]["decision"] == "review"
