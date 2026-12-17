from datetime import date
from types import SimpleNamespace

import pytest

from app import job_page_fetcher
from app.pilot_pdf_panel import (
    _get_limited_bytes,
    _is_official_https_url,
    assess_panel_reference_date,
    extract_gov_pdf_links,
    extract_panel_reference_date,
    extract_panel_vacancy_records,
    fetch_official_html,
    read_official_panel_pdf,
)


def test_html_anchor_download_button_finds_official_pdf():
    html = '<a href="https://gcpstorage.caxias.rs.gov.br/documents/2026/12/painel.pdf">Abrir no navegador</a>'
    found = extract_gov_pdf_links("", [], "https://caxias.rs.gov.br/vagas", raw_html=html)
    assert found == ["https://gcpstorage.caxias.rs.gov.br/documents/2026/12/painel.pdf"]


def test_pdf_link_extractor_rejects_non_government_hosts():
    html = '<a href="https://example.com/painel.pdf">Painel PDF</a>'
    assert extract_gov_pdf_links("", [], "https://caxias.rs.gov.br/vagas", raw_html=html) == []
    assert not _is_official_https_url("http://caxias.rs.gov.br/painel.pdf")


def test_panel_reference_date_is_not_the_page_publication_date():
    assert extract_panel_reference_date("14/12/2026 (Segunda-feira)\nFGTAS/SINE oferece vagas.") == "2026-12-14"
    assert extract_panel_reference_date("Vagas de Emprego para 14 de dezembro de 2026.") == "2026-12-14"
    assert extract_panel_reference_date(
        "A FGTAS/SINE oferece 166 vagas para o dia\n14/12/2026."
    ) == "2026-12-14"


def test_panel_date_is_checked_for_current_stale_and_future_values():
    assert assess_panel_reference_date("2026-12-14", today=date(2026, 12, 14)) == ("current", 0)
    assert assess_panel_reference_date("2026-12-01", today=date(2026, 12, 14)) == ("stale", 13)
    assert assess_panel_reference_date("2026-12-20", today=date(2026, 12, 14)) == ("future", -6)
    assert assess_panel_reference_date(None, today=date(2026, 12, 14)) == ("unknown", None)


def test_records_inherit_explicit_city_from_panel_header_but_not_other_city():
    text = (
        "14/12/2026 (Segunda-feira)\n"
        "A FGTAS/SINE de Caxias do Sul - RS oferece 166 vagas para o dia 14/12/2026.\n"
        "9374268 - AÇOUGUEIRO - OBRIGATÓRIO: ENSINO FUNDAMENTAL. EXPERIÊNCIA COMPROVADA.\n"
        "9374324 - AUXILIAR DE PRODUÇÃO - TRABALHAR EM GARIBALDI. SALÁRIO R$ 2.100,00.\n"
    )
    records = extract_panel_vacancy_records(
        text, "Caxias do Sul", "RS", "https://gcpstorage.caxias.rs.gov.br/painel.pdf",
        source_publication_date="2026-12-11",
    )
    assert len(records) == 2
    assert records[0]["code"] == "9374268"
    assert records[0]["title"] == "AÇOUGUEIRO"
    assert records[0]["municipality_status"] == "confirmed_for_municipality"
    assert records[0]["location_inherited_from_panel_header"] is True
    assert "municipality_inherited_from_explicit_panel_header" in records[0]["flags"]
    assert records[1]["municipality_status"] == "other_location_named"
    assert records[1]["other_municipality_named"] == "GARIBALDI"
    assert records[0]["panel_reference_date"] == "2026-12-14"
    assert records[0]["source_publication_date"] == "2026-12-11"
    assert records[0]["job_publication_date"] is None
    assert records[0]["decision"] == "review"
    assert records[0]["application_url"] is None


def test_without_locality_in_header_record_remains_unconfirmed():
    records = extract_panel_vacancy_records(
        "14/12/2026\n9374268 - AÇOUGUEIRO - OBRIGATÓRIO ENSINO FUNDAMENTAL.",
        "Caxias do Sul", "RS", "https://gcpstorage.caxias.rs.gov.br/painel.pdf",
    )
    assert len(records) == 1
    assert records[0]["municipality_status"] == "not_confirmed"


def test_html_fallback_uses_shared_secure_fetcher_and_preserves_two_mb_limit(monkeypatch):
    calls = []

    def fake_fetch(url, *, max_bytes):
        calls.append((url, max_bytes))
        return SimpleNamespace(
            html='<a href="/painel.pdf">Painel PDF</a>',
            final_url=url,
            redirects=(),
        )

    monkeypatch.setattr(job_page_fetcher, "fetch_job_page", fake_fetch)
    html = fetch_official_html("https://caxias.rs.gov.br/vagas")
    assert 'href="/painel.pdf"' in html
    assert calls == [("https://caxias.rs.gov.br/vagas", 2_000_000)]


def test_pdf_reader_uses_shared_secure_fetcher_with_original_fifteen_mb_limit(monkeypatch):
    class FakePage:
        def extract_text(self, **kwargs):
            return (
                "14/12/2026 (Segunda-feira)\n"
                "A FGTAS/SINE de Caxias do Sul - RS oferece vagas para o dia 14/12/2026.\n"
                "9374268 - AÇOUGUEIRO - OBRIGATÓRIO: ENSINO FUNDAMENTAL."
            )

    class FakeReader:
        def __init__(self, stream, strict=False):
            self.pages = [FakePage()]

    monkeypatch.setattr("pypdf.PdfReader", FakeReader)
    calls = []

    def fake_fetch(url, *, max_bytes):
        calls.append((url, max_bytes))
        return SimpleNamespace(
            content=b"%PDF-1.4 test fixture",
            final_url=url,
            redirects=(),
        )

    monkeypatch.setattr(job_page_fetcher, "fetch_job_pdf", fake_fetch)
    result = read_official_panel_pdf(
        "https://gcpstorage.caxias.rs.gov.br/painel.pdf",
        "Caxias do Sul", "RS", source_publication_date="2026-12-11",
        today=date(2026, 12, 14),
    )
    assert calls == [("https://gcpstorage.caxias.rs.gov.br/painel.pdf", 15_000_000)]
    assert result["status"] == "fetched"
    assert result["extraction_status"] == "fetched_with_records"
    assert result["parser"] == "pypdf"
    assert result["panel_reference_date"] == "2026-12-14"
    assert result["panel_reference_date_status"] == "current"
    assert result["source_publication_date"] == "2026-12-11"
    assert result["vacancy_records_count"] == 1
    assert result["records"][0]["municipality_status"] == "confirmed_for_municipality"
    assert result["records"][0]["decision"] == "review"


def test_html_fetch_preserves_http_403_diagnostic(monkeypatch):
    def forbidden(*args, **kwargs):
        raise job_page_fetcher.JobPageFetchError("forbidden", code="http_403")

    monkeypatch.setattr(job_page_fetcher, "fetch_job_page", forbidden)
    with pytest.raises(job_page_fetcher.JobPageFetchError) as error:
        fetch_official_html("https://caxias.rs.gov.br/vagas")
    assert error.value.code == "HTTP_403"


def test_pdf_reader_preserves_http_429_diagnostic(monkeypatch):
    def limited(*args, **kwargs):
        raise job_page_fetcher.JobPageFetchError("rate limited", code="http_429")

    monkeypatch.setattr(job_page_fetcher, "fetch_job_pdf", limited)
    result = read_official_panel_pdf(
        "https://gcpstorage.caxias.rs.gov.br/painel.pdf", "Caxias do Sul", "RS"
    )
    assert result["status"] == "unavailable"
    assert result["error"] == "HTTP_429"
    assert result["records"] == []


def test_pdf_reader_rejects_non_official_hosts_without_network():
    result = read_official_panel_pdf(
        "https://example.com/painel.pdf", "Caxias do Sul", "RS",
    )
    assert result["status"] == "rejected_url"
    assert result["error"] == "non_official_host"


def test_pdf_reader_downloads_and_extracts_with_bounded_page_parser(monkeypatch):
    class FakePage:
        def extract_text(self, **kwargs):
            return (
                "14/12/2026 (Segunda-feira)\n"
                "A FGTAS/SINE de Caxias do Sul - RS oferece vagas para o dia 14/12/2026.\n"
                "9374268 - AÇOUGUEIRO - OBRIGATÓRIO: ENSINO FUNDAMENTAL."
            )

    class FakeReader:
        def __init__(self, stream, strict=False):
            self.pages = [FakePage()]

    monkeypatch.setattr("pypdf.PdfReader", FakeReader)
    monkeypatch.setattr(
        job_page_fetcher,
        "fetch_job_pdf",
        lambda url, *, max_bytes: SimpleNamespace(
            content=b"%PDF-1.4 test fixture", final_url=url, redirects=()
        ),
    )
    result = read_official_panel_pdf(
        "https://gcpstorage.caxias.rs.gov.br/painel.pdf",
        "Caxias do Sul", "RS", source_publication_date="2026-12-11",
        today=date(2026, 12, 14),
    )
    assert result["status"] == "fetched"
    assert result["extraction_status"] == "fetched_with_records"
    assert result["parser"] == "pypdf"
    assert result["panel_reference_date"] == "2026-12-14"
    assert result["panel_reference_date_status"] == "current"
    assert result["source_publication_date"] == "2026-12-11"
    assert result["vacancy_records_count"] == 1
    assert result["records"][0]["municipality_status"] == "confirmed_for_municipality"
    assert result["records"][0]["decision"] == "review"


@pytest.mark.parametrize(
    ("description", "expected"),
    [
        ("LOCAL DE TRABALHO EM GARIBALDI", "GARIBALDI"),
        ("TRABALHAR EM FLORES DA CUNHA", "FLORES DA CUNHA"),
        ("VAGA NA CIDADE DE FARROUPILHA", "FARROUPILHA"),
    ],
)
def test_other_location_accepts_only_ibge_municipalities(description, expected):
    from app.pilot_pdf_panel import _other_location

    assert _other_location(description) == expected


@pytest.mark.parametrize(
    "description",
    [
        "TRABALHAR EM ROTAS DE MÉDIA E LONGA DISTÂNCIA",
        "TRABALHAR EM FRIGORÍFICO",
        "TRABALHAR EM EQUIPE E DISPOSIÇÃO",
        "TRABALHAR EM MONTE BÉRICO",
        "TRABALHAR EM ANA RECH",
    ],
)
def test_other_location_rejects_job_descriptions_and_neighborhoods(description):
    from app.pilot_pdf_panel import _other_location

    assert _other_location(description) is None


def test_city_state_evidence_matches_municipality_without_diacritics():
    from app.pilot_pdf_panel import _city_state_evidence_text

    evidence = _city_state_evidence_text(
        "LOCAL DE TRABALHO EM CAMAQUA\nRS", "Camaquã", "RS",
    )
    assert evidence == "LOCAL DE TRABALHO EM CAMAQUA | RS"


def test_accentless_variant_of_panel_municipality_is_not_other_city():
    records = extract_panel_vacancy_records(
        "Painel FGTAS CAMAQUA - RS\n"
        "9374268 - AÇOUGUEIRO\n"
        "LOCAL DE TRABALHO EM CAMAQUA",
        "Camaquã", "RS", "https://fgtas.rs.gov.br/painel.pdf",
    )
    assert len(records) == 1
    assert records[0]["municipality_status"] == "confirmed_for_municipality"
    assert records[0]["location_inherited_from_panel_header"] is True
    assert "different_work_municipality_explicitly_named" not in records[0]["flags"]


def test_explicit_other_work_municipality_overrides_incidental_panel_city_reference():
    text = (
        "Painel FGTAS de Caxias do Sul - RS\n"
        "9374324 - AUXILIAR DE PRODUÇÃO\n"
        "LOCAL DE TRABALHO EM GARIBALDI\n"
        "Referência administrativa do painel: Caxias do Sul - RS\n"
    )
    records = extract_panel_vacancy_records(
        text, "Caxias do Sul", "RS",
        "https://gcpstorage.caxias.rs.gov.br/painel.pdf",
    )
    assert len(records) == 1
    assert records[0]["code"] == "9374324"
    assert records[0]["municipality_status"] == "other_location_named"
    assert records[0]["other_municipality_named"] == "GARIBALDI"
    assert records[0]["location_inherited_from_panel_header"] is False
    assert "different_work_municipality_explicitly_named" in records[0]["flags"]
    assert records[0]["decision"] == "review"


# --- Novos testes: tabela da Agência Brasília/DF ---


def test_agencia_brasilia_update_date_format_is_recognized():
    text = "Vagas atualizadas em 10/12/2026, às 16h26 sujeitas a alterações."
    assert extract_panel_reference_date(text) == "2026-12-10"


def test_brasilia_markdown_table_extracts_rows_without_inventing_official_code():
    text = """Vagas atualizadas em 10/12/2026, às 16h26.
Secretaria de Desenvolvimento Econômico, Trabalho e Renda - Governo do Distrito Federal
| VAGA | CIDADE | QUANTIDADE | SALÁRIO | BENEFÍCIOS | EXPERIÊNCIA COMPROVADA | ESCOLARIDADE |
|---|---|---:|---|---|---|---|
| AÇOUGUEIRO | CEILANDIA NORTE | 10 | R$ 2.590,00 | + BENEFÍCIOS | SIM | NÃO EXIGIDA |
| AJUDANTE DE OBRAS | ASA SUL | 5 | R$ 1.738,00 | + BENEFÍCIOS | NÃO | NÃO EXIGIDA |
| ATENDENTE DE LOJAS | LOCAL DE TRABALHO NÃO FIXO. | 5 | R$ 1.790,26 | + BENEFÍCIOS | SIM | MÉDIO COMPLETO |
TOTAL DE VAGAS: 963
"""
    records = extract_panel_vacancy_records(
        text, "Brasília", "DF", "https://www.agenciabrasilia.df.gov.br/documents/vagas.pdf",
        source_publication_date="2026-12-10",
    )
    assert len(records) == 3
    assert records[0]["title"] == "AÇOUGUEIRO"
    assert records[0]["job_location"] == "CEILANDIA NORTE"
    assert records[0]["quantity"] == 10
    assert records[0]["salary_text"] == "R$ 2.590,00"
    assert records[0]["experience_required"] is True
    assert records[0]["education"] == "NÃO EXIGIDA"
    assert records[0]["code"] is None
    assert records[0]["source_row_id"] == "DF-ROW-001"
    assert records[0]["municipality_status"] == "not_confirmed"
    assert records[0]["decision"] == "review"
    assert records[2]["job_location"] == "LOCAL DE TRABALHO NÃO FIXO."
    assert records[2]["application_url"] is None
    assert records[2]["panel_reference_date"] == "2026-12-10"


def test_brasilia_vertical_cell_extraction_handles_cells_on_separate_lines():
    text = """Vagas atualizadas em 10/12/2026, às 16h26.
VAGA
CIDADE
QUANTIDADE
SALÁRIO
BENEFÍCIOS
EXPERIÊNCIA COMPROVADA
ESCOLARIDADE
AÇOUGUEIRO
CEILANDIA NORTE
10
R$ 2.590,00
+ BENEFÍCIOS
SIM
NÃO EXIGIDA
AJUDANTE DE OBRAS
ASA SUL
5
R$ 1.738,00
+ BENEFÍCIOS
NÃO
NÃO EXIGIDA
"""
    records = extract_panel_vacancy_records(
        text, "Brasília", "DF", "https://www.agenciabrasilia.df.gov.br/documents/vagas.pdf",
        source_publication_date="2026-12-10",
    )
    assert len(records) == 2
    assert records[0]["title"] == "AÇOUGUEIRO"
    assert records[0]["job_location"] == "CEILANDIA NORTE"
    assert records[1]["title"] == "AJUDANTE DE OBRAS"
    assert records[1]["job_location"] == "ASA SUL"


def test_brasilia_layout_rows_with_column_spacing_are_extracted():
    text = """Vagas atualizadas em 10/12/2026, às 16h26.
VAGA       CIDADE       QUANTIDADE       SALÁRIO       BENEFÍCIOS       EXPERIÊNCIA COMPROVADA       ESCOLARIDADE
AÇOUGUEIRO       CEILANDIA NORTE       10       R$ 2.590,00       + BENEFÍCIOS       SIM       NÃO EXIGIDA
"""
    records = extract_panel_vacancy_records(
        text, "Brasília", "DF", "https://www.agenciabrasilia.df.gov.br/documents/vagas.pdf",
    )
    assert len(records) == 1
    assert records[0]["title"] == "AÇOUGUEIRO"
    assert records[0]["quantity"] == 10


def test_brasilia_pdf_reader_chooses_layout_text_when_it_extracts_more_rows(monkeypatch):
    plain = "Vagas atualizadas em 10/12/2026, às 16h26.\nSem dados tabulares na camada simples."
    layout = """Vagas atualizadas em 10/12/2026, às 16h26.
| VAGA | CIDADE | QUANTIDADE | SALÁRIO | BENEFÍCIOS | EXPERIÊNCIA COMPROVADA | ESCOLARIDADE |
| AÇOUGUEIRO | CEILANDIA NORTE | 10 | R$ 2.590,00 | + BENEFÍCIOS | SIM | NÃO EXIGIDA |
"""

    class FakeReader:
        def __init__(self, stream, strict=False):
            self.pages = [SimpleNamespace(extract_text=lambda **kwargs: layout if kwargs else plain)]

    monkeypatch.setattr("pypdf.PdfReader", FakeReader)
    monkeypatch.setattr(
        job_page_fetcher,
        "fetch_job_pdf",
        lambda url, *, max_bytes: SimpleNamespace(
            content=b"%PDF-1.4 test fixture", final_url=url, redirects=()
        ),
    )
    result = read_official_panel_pdf(
        "https://www.agenciabrasilia.df.gov.br/documents/vagas.pdf",
        "Brasília", "DF", source_publication_date="2026-12-10",
        today=date(2026, 12, 17),
    )
    assert result["status"] == "fetched"
    assert result["text_mode"] == "layout"
    assert result["panel_reference_date"] == "2026-12-10"
    assert result["panel_reference_date_status"] == "current"
    assert result["vacancy_records_count"] == 1
    assert result["records"][0]["decision"] == "review"


def test_brasilia_parser_is_not_activated_for_unrelated_or_unidentified_documents():
    text = "Vagas atualizadas em 10/12/2026. Lista sem tabela ou quantidade."
    assert extract_panel_vacancy_records(
        text, "Brasília", "DF", "https://www.agenciabrasilia.df.gov.br/documento.pdf",
    ) == []


def test_brasilia_compact_pdf_text_rows_are_extracted():
    text = """Vagas atualizadas em 10/12/2026, às 16h26.
VAGA CIDADE QUANTIDADE SALÁRIO BENEFÍCIOS EXPERIÊNCIA COMPROVADA ESCOLARIDADE
AÇOUGUEIRO CEILANDIA NORTE 10 R$ 2.590,00 + BENEFÍCIOS SIM NÃO EXIGIDA
AJUDANTE DE OBRAS ASA SUL 5 R$ 1.738,00 + BENEFÍCIOS NÃO NÃO EXIGIDA
TOTAL DE VAGAS: 963
"""
    records = extract_panel_vacancy_records(
        text, "Brasília", "DF", "https://www.agenciabrasilia.df.gov.br/documents/vagas.pdf",
    )
    assert len(records) == 2
    assert records[0]["title"] == "AÇOUGUEIRO"
    assert records[0]["job_location"] == "CEILANDIA NORTE"
    assert records[0]["quantity"] == 10
    assert records[0]["experience_required"] is True
    assert records[1]["title"] == "AJUDANTE DE OBRAS"
