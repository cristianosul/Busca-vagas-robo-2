from datetime import date
from types import SimpleNamespace
import sys

from app import official_list_worker as worker


class _FrozenDate(date):
    @classmethod
    def today(cls):
        # A fixture publica o documento em 10/12/2026; manter a referência
        # fixa torna o teste independente do dia em que o CI for executado.
        return cls(2026, 12, 10)


PDF_TEXT_WITH_MERGED_ROWS = """Vagas atualizadas em 10/12/2026, às 16h26
VAGA: CIDADE: QUANTIDADE: SALÁRIO: EXPERIÊNCIA COMPROVADA: ESCOLARIDADE:
AÇOUGUEIRO CEILÂNDIA NORTE 10 R$ 2.590,00 + BENEFÍCIOS SIM NÃO EXIGIDA
AÇOUGUEIRO ASA NORTE 5 R$ 2.190,00 + BENEFÍCIOS NÃO FUNDAMENTAL COMPLETO
AUXILIAR DE AÇOUGUEIRO (COMÉRCIO) ASA NORTE 5 R$ 1.830,00 + BENEFÍCIOS NÃO MÉDIO COMPLETO
AUXILIAR DE LINHA DE PRODUÇÃO SAMAMBAIA SUL 5 R$ 1.621,00 + BENEFÍCIOS NÃO MÉDIO INCOMPLETOAUXILIAR DE LINHA DE PRODUÇÃO ASA SUL 5 R$ 1.778,71 + BENEFÍCIOS NÃO FUNDAMENTAL COMPLETO
INSTALADOR DE SISTEMAS ELETROELETRÔNICOS DE SEGURANÇA RIACHO FUNDO II 1 R$ 2.300,00 + BENEFÍCIOS NÃO MÉDIO COMPLETO
"""


def test_brasilia_parser_uses_text_when_pdf_table_extraction_is_empty(monkeypatch):
    monkeypatch.setattr(worker, "date", _FrozenDate)

    class FakePdfPage:
        def extract_tables(self):
            return []

        def extract_text(self):
            return PDF_TEXT_WITH_MERGED_ROWS

    class FakePdf:
        pages = [FakePdfPage()]

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    class FakeReader:
        def __init__(self, *_args, **_kwargs):
            self.pages = [SimpleNamespace(
                extract_text=lambda: PDF_TEXT_WITH_MERGED_ROWS
            )]
            self.is_encrypted = False

    monkeypatch.setitem(
        sys.modules, "pdfplumber", SimpleNamespace(open=lambda _stream: FakePdf())
    )
    monkeypatch.setitem(
        sys.modules, "pypdf", SimpleNamespace(PdfReader=FakeReader)
    )

    listings = worker._parse_brasilia_six_column_pdf(
        b"%PDF-fake",
        source_url="https://www.agenciabrasilia.df.gov.br/noticias/vagas",
        document_url=(
            "https://www.agenciabrasilia.df.gov.br/"
            "documents/d/guest/vagas-abertas-em-10-12-2026-pdf"
        ),
        state="DF",
        source_name="Agência Brasília",
        stale_after_days=14,
    )

    assert len(listings) == 6
    assert listings[0].municipality_name == "Brasília"
    assert listings[0].state == "DF"
    assert listings[0].workplace == "CEILÂNDIA NORTE"
    assert listings[0].title == "AÇOUGUEIRO"
    assert listings[0].quantity == 10
    assert listings[0].salary == "R$ 2.590,00 + BENEFÍCIOS"
    assert listings[0].publication_date == "2026-12-10"
    assert listings[3].workplace == "SAMAMBAIA SUL"
    assert listings[4].workplace == "ASA SUL"
    assert listings[5].workplace == "RIACHO FUNDO II"
    assert all(item.status == "review" for item in listings)


def test_brasilia_text_fallback_still_rejects_other_state():
    assert worker._parse_brasilia_six_column_pdf(
        b"%PDF-fake",
        source_url="https://www.agenciabrasilia.df.gov.br/noticias/vagas",
        document_url=(
            "https://www.agenciabrasilia.df.gov.br/"
            "documents/d/guest/vagas-abertas-em-10-12-2026-pdf"
        ),
        state="RS",
        source_name="Agência Brasília",
        stale_after_days=14,
    ) == []