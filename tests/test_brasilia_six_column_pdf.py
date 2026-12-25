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


def test_brasilia_six_column_table_is_read_as_brasilia_workplace(monkeypatch):
    monkeypatch.setattr(worker, "date", _FrozenDate)
    table = [
        ["VAGA", "CIDADE", "QUANTIDADE", "SALÁRIO", "EXPERIÊNCIA COMPROVADA", "ESCOLARIDADE"],
        ["AÇOUGUEIRO", "CEILÂNDIA NORTE", "10", "R$ 2.590,00 + BENEFÍCIOS", "SIM", "NÃO EXIGIDA"],
        ["AUXILIAR ADMINISTRATIVO", "ASA SUL", "9", "R$ 1.621,00 + BENEFÍCIOS", "NÃO", "MÉDIO COMPLETO"],
        ["LINHA INVÁLIDA", "ASA SUL", "muitas", "R$ 1.000,00", "NÃO", "MÉDIO"],
    ]

    class FakePdf:
        pages = [SimpleNamespace(
            extract_tables=lambda: [table],
            extract_text=lambda: "Vagas atualizadas em 10/12/2026",
        )]

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    class FakeReader:
        def __init__(self, *_args, **_kwargs):
            self.pages = [SimpleNamespace(
                extract_text=lambda: "Vagas atualizadas em 10/12/2026"
            )]
            self.is_encrypted = False

    monkeypatch.setitem(sys.modules, "pdfplumber", SimpleNamespace(open=lambda _stream: FakePdf()))
    monkeypatch.setitem(sys.modules, "pypdf", SimpleNamespace(PdfReader=FakeReader))

    listings = worker._parse_brasilia_six_column_pdf(
        b"%PDF-fake",
        source_url="https://www.agenciabrasilia.df.gov.br/noticias/vagas",
        document_url="https://www.agenciabrasilia.df.gov.br/documents/d/guest/vagas-abertas-pdf",
        state="DF",
        source_name="Agência Brasília",
        stale_after_days=14,
    )

    assert len(listings) == 2
    assert listings[0].municipality_name == "Brasília"
    assert listings[0].state == "DF"
    assert listings[0].workplace == "CEILÂNDIA NORTE"
    assert listings[0].title == "AÇOUGUEIRO"
    assert listings[0].quantity == 10
    assert listings[0].salary.startswith("R$ 2.590,00")
    assert listings[0].publication_date == "2026-12-10"
    assert all(item.status == "review" for item in listings)


def test_brasilia_six_column_parser_does_not_apply_to_other_state():
    assert worker._parse_brasilia_six_column_pdf(
        b"%PDF-fake",
        source_url="https://www.agenciabrasilia.df.gov.br/noticias/vagas",
        document_url="https://www.agenciabrasilia.df.gov.br/documents/d/guest/vagas-abertas-pdf",
        state="RS",
        source_name="Agência Brasília",
        stale_after_days=14,
    ) == []