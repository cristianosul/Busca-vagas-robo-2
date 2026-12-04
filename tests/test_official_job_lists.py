"""Testes do parser conservador e worker de listas oficiais em PDF."""

from datetime import date
from types import SimpleNamespace

import pytest

from app import official_list_worker as worker
from app import repository as repo
from app.official_job_lists import (
    OfficialVacancyListing,
    listing_key,
    parse_official_vacancy_pdf,
    parse_official_vacancy_text,
)


SOURCE_URL = "https://www.sedepe.pe.gov.br/vaga-de-emprego"
PDF_URL = "https://www.sedepe.pe.gov.br/wp-content/uploads/2024/12/QUADRO-DE-VAGAS-02.12.2026.pdf"


@pytest.fixture
def isolated_repository(tmp_path, monkeypatch):
    monkeypatch.setattr(repo, "DATABASE_URL", "")
    monkeypatch.setattr(repo, "DB_PATH", tmp_path / "official-lists.db")
    repo.init_db()
    return repo


def official_table_text():
    return """\
SECRETARIA DE DESENVOLVIMENTO PROFISSIONAL E EMPREENDEDORISMO
VAGAS A SEREM PUBLICADAS PARA O DIA 02 DE DEZEMBRO DE 2026
Municípios       Vagas    Descrição                    Local de Trabalho    Contrato      Salário                 Escolaridade          Experiência
BEZERROS         2        AGENTE DE COLETA DE LIXO      BEZERROS             PERMANENTE    SALÁRIO NÃO INFORMADO   FUNDAMENTAL INCOMPLETO    1 MÊS
                 1        AGENTE FISCAL (ATIVIDADES URBANAS)    BEZERROS    PERMANENTE    R$ 2.179,00    FUNDAMENTAL COMPLETO    1 MÊS
RECIFE           100      ATENDENTE DE TELEMARKETING    RECIFE    PERMANENTE    R$ 1.621,00    ENSINO MÉDIO COMPLETO    6 MESES
"""


def test_parse_official_sedepe_table_and_keep_employer_unconfirmed():
    listings = parse_official_vacancy_text(
        official_table_text(),
        source_url=SOURCE_URL,
        document_url=PDF_URL,
        state="PE",
        today=date(2026, 12, 3),
    )

    assert len(listings) == 3
    assert listings[0].municipality_name == "Bezerros"
    assert listings[0].title == "AGENTE DE COLETA DE LIXO"
    assert listings[0].quantity == 2
    assert listings[0].contract_type == "PERMANENTE"
    assert listings[0].salary == "SALÁRIO NÃO INFORMADO"
    assert listings[0].publication_date == "2026-12-02"
    assert listings[0].status == "review"
    assert any("empresa contratante" in warning for warning in listings[0].warnings)
    assert listings[2].municipality_name == "Recife"
    assert listings[2].quantity == 100


def test_parse_official_table_handles_quantity_title_municipality_header():
    text = """\
VAGAS A SEREM PUBLICADAS PARA O DIA 02 DE DEZEMBRO DE 2026
Quantidade    Cargo / Ocupação              Município    Tipo de contrato    Salário    Escolaridade       Experiência
1             TÉCNICO DE SEGURANÇA DO TRABALHO    PAULISTA     PERMANENTE          SALÁRIO NÃO INFORMADO    ENSINO MÉDIO COMPLETO    6 MESES
"""
    listings = parse_official_vacancy_text(
        text,
        source_url=SOURCE_URL,
        document_url=PDF_URL,
        state="PE",
        today=date(2026, 12, 3),
    )
    assert len(listings) == 1
    assert listings[0].municipality_name == "Paulista"
    assert listings[0].title == "TÉCNICO DE SEGURANÇA DO TRABALHO"


def test_old_or_undated_documents_are_marked_stale_not_auto_approved():
    text = """\
Municípios    Vagas    Descrição    Local de Trabalho    Contrato    Salário    Escolaridade    Experiência
RECIFE        1        AUXILIAR DE LIMPEZA    RECIFE    PERMANENTE    NÃO INFORMADO    FUNDAMENTAL COMPLETO    6 MESES
"""
    undated = parse_official_vacancy_text(
        text,
        source_url=SOURCE_URL,
        document_url="https://www.sedepe.pe.gov.br/quadros/vagas.pdf",
        state="PE",
        today=date(2026, 12, 3),
    )
    assert undated[0].status == "review"
    assert undated[0].publication_date is None

    old = parse_official_vacancy_text(
        official_table_text().replace("02 DE DEZEMBRO DE 2026", "02 DE DEZEMBRO DE 2025"),
        source_url=SOURCE_URL,
        document_url="https://www.sedepe.pe.gov.br/quadros/vagas.pdf",
        state="PE",
        today=date(2026, 12, 3),
    )
    assert all(item.status == "stale" for item in old)


def test_parser_rejects_non_pdf_and_empty_text():
    with pytest.raises(ValueError, match="assinatura PDF"):
        parse_official_vacancy_pdf(
            b"not a pdf", source_url=SOURCE_URL, document_url=PDF_URL, state="PE"
        )


def test_listing_key_is_stable_for_same_document_row():
    listing = parse_official_vacancy_text(
        official_table_text(), source_url=SOURCE_URL,
        document_url=PDF_URL, state="PE", today=date(2026, 12, 3),
    )[0]
    assert listing_key(listing) == listing_key(listing.to_dict())
    assert len(listing_key(listing)) == 64


def test_official_table_persistence_is_idempotent_and_separate(isolated_repository):
    listing = parse_official_vacancy_text(
        official_table_text(), source_url=SOURCE_URL,
        document_url=PDF_URL, state="PE", today=date(2026, 12, 3),
    )[0]
    first = isolated_repository.save_official_vacancy_listing(
        listing, source_key=listing_key(listing)
    )
    second = isolated_repository.save_official_vacancy_listing(
        listing, source_key=listing_key(listing)
    )

    results = isolated_repository.list_official_vacancy_listings(
        state="PE", municipality_name="Bezerros", status="review", limit=10
    )
    assert first["id"] == second["id"]
    assert len(results) == 1
    assert results[0]["title"] == "AGENTE DE COLETA DE LIXO"
    assert results[0]["payload"]["document_url"] == PDF_URL
    assert isolated_repository.list_candidates() == []
    assert isolated_repository.list_extracted_jobs() == []


def test_official_worker_extracts_pdf_links_and_persists_without_candidate(
    isolated_repository, monkeypatch
):
    isolated_repository.save_discovery_result(
        municipality_code="2611606",
        municipality_name="Recife",
        state="PE",
        category="municipality:PE",
        query="vagas SINE Recife PE",
        normalized_url=SOURCE_URL,
        result={
            "title": "Vaga de Emprego - Sedepe",
            "url": SOURCE_URL,
            "snippet": (
                "A SEDEPE disponibiliza diariamente vagas de emprego. "
                "As listas são atualizadas diariamente e podem sofrer alterações."
            ),
            "provider": "tavily",
        },
    )
    monkeypatch.setattr(
        worker, "fetch_job_page",
        lambda _url: SimpleNamespace(
            html=f'<html><a href="{PDF_URL}">QUADRO DE VAGAS 02.12.2026</a></html>',
            final_url=SOURCE_URL,
        ),
    )
    monkeypatch.setattr(
        worker, "fetch_job_pdf",
        lambda _url: SimpleNamespace(content=b"%PDF-fake", final_url=PDF_URL),
    )
    listings = parse_official_vacancy_text(
        official_table_text(), source_url=SOURCE_URL,
        document_url=PDF_URL, state="PE", today=date(2026, 12, 3),
    )
    monkeypatch.setattr(worker, "parse_official_vacancy_pdf", lambda *args, **kwargs: listings)

    summary = worker.run_worker(source_limit=1, max_documents_per_source=1)

    assert summary.sources_eligible == 1
    assert summary.documents_found == 1
    assert summary.documents_processed == 1
    assert summary.listings_saved == 3
    assert len(isolated_repository.list_official_vacancy_listings(state="PE", limit=10)) == 3
    assert isolated_repository.list_candidates() == []
    assert isolated_repository.list_extracted_jobs() == []


def test_official_worker_refuses_non_government_hosts():
    assert worker._is_official_list_discovery({
        "category": "municipality:PE",
        "normalized_url": "https://example.com/vagas",
        "result": {
            "title": "Quadro de vagas",
            "snippet": "Lista de vagas atualizadas diariamente.",
        },
    }) is False


def test_official_list_discovery_requires_state_context():
    source = {
        "category": "municipality:PE",
        "state": "PE",
        "municipality_name": "Recife",
        "normalized_url": "https://www.sedepe.pe.gov.br/vaga-de-emprego",
        "result": {
            "title": "Vaga de Emprego - Sedepe",
            "snippet": "As listas de vagas são atualizadas diariamente em todo o estado de Pernambuco.",
        },
    }
    assert worker._is_official_list_discovery(source) is True
    source["normalized_url"] = "https://www.gov.br/servicos/vagas"
    source["result"]["snippet"] = "Quadro de vagas atualizado diariamente. Consulte oportunidades."
    source["municipality_name"] = ""
    assert worker._is_official_list_discovery(source) is False


def test_official_worker_rejects_city_outside_source_state(
    isolated_repository, monkeypatch
):
    isolated_repository.save_discovery_result(
        municipality_code="2611606", municipality_name="Recife", state="PE",
        category="municipality:PE", query="vagas SINE Recife PE",
        normalized_url=SOURCE_URL,
        result={
            "title": "Vaga de Emprego - Sedepe",
            "url": SOURCE_URL,
            "snippet": "As listas de vagas são atualizadas diariamente para todo o estado de Pernambuco.",
        },
    )
    monkeypatch.setattr(
        worker, "fetch_job_page",
        lambda _url: SimpleNamespace(
            html=f'<a href="{PDF_URL}">QUADRO DE VAGAS 02.12.2026</a>',
            final_url=SOURCE_URL,
        ),
    )
    monkeypatch.setattr(
        worker, "fetch_job_pdf",
        lambda _url: SimpleNamespace(content=b"%PDF-fake", final_url=PDF_URL),
    )
    wrong_city_listing = OfficialVacancyListing(
        municipality_name="Piracicaba", state="PE", title="Auxiliar de produção",
        quantity=1, workplace="Piracicaba", contract_type="PERMANENTE",
        salary=None, education="ENSINO MÉDIO", experience="6 MESES",
        publication_date="2026-12-02", source_name="SEDEPE",
        source_url=SOURCE_URL, document_url=PDF_URL, status="review", warnings=(),
    )
    monkeypatch.setattr(
        worker, "parse_official_vacancy_pdf",
        lambda *args, **kwargs: [wrong_city_listing],
    )

    summary = worker.run_worker(source_limit=1, max_documents_per_source=1)
    assert summary.listings_location_mismatch == 1
    assert summary.listings_saved == 0
    assert isolated_repository.list_official_vacancy_listings(state="PE", limit=10) == []


def test_official_list_repository_rejects_non_government_document_url(
    isolated_repository,
):
    listing = parse_official_vacancy_text(
        official_table_text(), source_url=SOURCE_URL, document_url=PDF_URL,
        state="PE", today=date(2026, 12, 3),
    )[0].to_dict()
    listing["document_url"] = "https://example.com/vagas.pdf"
    with pytest.raises(ValueError, match="domínio governamental"):
        isolated_repository.save_official_vacancy_listing(
            listing, source_key=listing_key(listing)
        )


def test_parser_reads_numeric_day_month_year_from_pdf_text():
    text = """\
LISTA DE VAGAS — ATUALIZADA EM 02/12/2026
Municípios    Vagas    Descrição    Local de Trabalho    Contrato    Salário    Escolaridade    Experiência
RECIFE        1        AUXILIAR DE LIMPEZA    RECIFE    PERMANENTE    R$ 1.621,00    ENSINO FUNDAMENTAL    6 MESES
"""
    listings = parse_official_vacancy_text(
        text,
        source_url=SOURCE_URL,
        document_url="https://www.sedepe.pe.gov.br/documentos/lista.pdf",
        state="PE",
        today=date(2026, 12, 3),
    )
    assert listings[0].publication_date == "2026-12-02"


def test_pdf_layout_lines_preserve_empty_columns():
    from app.official_job_lists import _pdf_page_layout_lines

    class FakePage:
        def extract_text(self, visitor_text=None, extraction_mode=None):
            fragments = [
                (50, 700, "Municípios"), (120, 700, "Vagas"),
                (180, 700, "Descrição"), (400, 700, "Local de Trabalho"),
                (500, 700, "Contrato"), (600, 700, "Salário"),
                (700, 700, "Escolaridade"), (800, 700, "Experiência"),
                (50, 680, "RECIFE"), (120, 680, "1"),
                (180, 680, "AUXILIAR DE LIMPEZA"), (400, 680, "RECIFE"),
                (500, 680, "PERMANENTE"), (700, 680, "ENSINO MÉDIO"),
                (800, 680, "6 MESES"),
            ]
            for _x, _y, value in fragments:
                visitor_text(value, None, [1, 0, 0, 1, _x, _y], None, 10)

    lines, _columns = _pdf_page_layout_lines(FakePage())
    parsed = parse_official_vacancy_text(
        "\n".join(lines),
        source_url=SOURCE_URL,
        document_url="https://www.sedepe.pe.gov.br/documentos/lista.pdf",
        state="PE",
        today=date(2026, 12, 3),
    )
    assert len(parsed) == 1
    assert parsed[0].salary is None
    assert parsed[0].education == "ENSINO MÉDIO"
    assert parsed[0].experience == "6 MESES"


def test_pdf_table_rows_preserve_merged_municipality_and_skip_totals():
    from app.official_job_lists import _pdf_tables_to_text

    rows, count = _pdf_tables_to_text([[ [
        ["Municípios", "Vagas", "Descrição", "Local de Trabalho", "Contrato", "Salário", "Escolaridade", "Experiência"],
        ["BEZERROS", "2", "AGENTE DE COLETA DE LIXO", "BEZERROS", "PERMANENTE", "SALÁRIO NÃO INFORMADO", "FUNDAMENTAL INCOMPLETO", "1 MÊS"],
        [None, "1", "AUXILIAR DE LIMPEZA", "BEZERROS", "PERMANENTE", "R$ 1.700,00", "FUNDAMENTAL COMPLETO", "6 MESES"],
        ["TOTAL", None, None, None, None, None, None, "3"],
    ] ]])

    parsed = parse_official_vacancy_text(
        rows,
        source_url=SOURCE_URL,
        document_url=PDF_URL,
        state="PE",
        today=date(2026, 12, 3),
    )
    assert count == 2
    assert len(parsed) == 2
    assert [item.municipality_name for item in parsed] == ["Bezerros", "Bezerros"]
    assert [item.quantity for item in parsed] == [2, 1]


def test_parse_sine_pi_five_column_pdf_preserves_units_pcd_and_external_state():
    from pathlib import Path

    fixture = Path(__file__).parent / "fixtures" / "sine_pi_2026-12-03.pdf"
    document_url = (
        "https://portal.pi.gov.br/sine/download/29/vagas-de-emprego/1725/"
        "ofertas-de-vagas-em-03-de-dezembro-de-2026.pdf"
    )
    listings = parse_official_vacancy_pdf(
        fixture.read_bytes(),
        source_url="https://portal.pi.gov.br/sine/",
        document_url=document_url,
        state="PI",
        today=date(2026, 12, 4),
    )

    assert len(listings) == 64
    assert sum(item.quantity for item in listings) == 377
    assert sum(item.quantity for item in listings if item.special_category == "PCD") == 33
    assert sum(1 for item in listings if item.special_category == "PCD") == 7
    assert sum(1 for item in listings if item.municipality_name == "Floriano") == 22
    assert sum(1 for item in listings if item.municipality_name == "Picos") == 1
    assert sum(1 for item in listings if item.municipality_name == "Alto Parnaíba" and item.state == "MA") == 2
    assert all(item.status == "review" for item in listings)
    assert not any(item.title == "Atendente de padaria" for item in listings)
    assert not any(item.title == "Assistente de vendas" for item in listings)
    assert sum(
        1 for item in listings
        if item.municipality_name == "Floriano" and item.title == "Pedreiro"
    ) == 3
    assert any(
        item.title == "Coordenador de restaurante" and "subway timon" in (item.details or "").lower()
        for item in listings
    )


def test_worker_infers_unique_municipality_mentioned_as_workplace():
    listing = parse_official_vacancy_text(
        "Municípios | Vagas | Descrição | Local de Trabalho | Contrato | Salário | Escolaridade | Experiência\n"
        "TERESINA | 1 | COORDENADOR DE RESTAURANTE | TERESINA | PERMANENTE | - | MÉDIO | -",
        source_url=SOURCE_URL,
        document_url=PDF_URL,
        state="PE",
        today=date(2026, 12, 3),
    )[0]
    listing = OfficialVacancyListing(
        **{
            **listing.to_dict(),
            "details": "Coordenar a equipe da subway timon, dominando os processos da unidade.",
        }
    )
    inferred = worker._infer_workplace_municipality(
        listing,
        {"teresina": {"PI"}, "timon": {"MA"}},
    )
    assert inferred == ("Timon", "MA")


def test_official_worker_saves_pi_pdf_with_ibge_checked_cross_state_locations(
    isolated_repository, monkeypatch
):
    from pathlib import Path

    fixture = Path(__file__).parent / "fixtures" / "sine_pi_2026-12-03.pdf"
    document_url = (
        "https://portal.pi.gov.br/sine/download/29/vagas-de-emprego/1725/"
        "ofertas-de-vagas-em-03-de-dezembro-de-2026.pdf"
    )
    source = {
        "id": 99,
        "state": "PI",
        "municipality_name": "Teresina",
        "category": "municipality:PI",
        "normalized_url": document_url,
        "result": {
            "title": "Ofertas de vagas SINE Piauí",
            "snippet": "Lista de vagas de emprego do SINE atualizada para o Piauí.",
        },
    }
    monkeypatch.setattr(worker, "_load_discoveries", lambda _limit: [source])
    monkeypatch.setattr(
        worker,
        "fetch_job_pdf",
        lambda _url: SimpleNamespace(content=fixture.read_bytes(), final_url=document_url),
    )

    summary = worker.run_worker(source_limit=1, max_documents_per_source=1)

    assert summary.documents_processed == 1
    assert summary.listings_saved == 64
    assert summary.listings_location_mismatch == 0
    assert summary.failed == 0
    assert len(isolated_repository.list_official_vacancy_listings(limit=100)) == 64

    # Reprocessamento idempotente: as mesmas 64 linhas atualizam seus registros.
    second_summary = worker.run_worker(source_limit=1, max_documents_per_source=1)
    assert second_summary.listings_saved == 64
    assert len(isolated_repository.list_official_vacancy_listings(limit=100)) == 64

    ma_rows = isolated_repository.list_official_vacancy_listings(state="MA", limit=20)
    assert {row["municipality_name"] for row in ma_rows} == {"Alto Parnaíba", "Timon"}
    assert len(ma_rows) == 3
    pcd_rows = [
        row for row in isolated_repository.list_official_vacancy_listings(limit=100)
        if row["payload"].get("special_category") == "PCD"
    ]
    assert len(pcd_rows) == 7
    assert isolated_repository.list_candidates() == []
    assert isolated_repository.list_extracted_jobs() == []


def test_listing_key_keeps_previous_hash_for_existing_eight_column_rows():
    import hashlib

    listing = parse_official_vacancy_text(
        official_table_text(),
        source_url=SOURCE_URL,
        document_url=PDF_URL,
        state="PE",
        today=date(2026, 12, 3),
    )[0]
    payload = listing.to_dict()
    payload.pop("details", None)
    payload.pop("special_category", None)
    legacy_fields = (
        "document_url", "publication_date", "municipality_name", "state",
        "title", "quantity", "workplace", "contract_type", "salary",
        "education", "experience",
    )
    legacy_stable = {key: payload.get(key) for key in legacy_fields}
    expected = hashlib.sha256(
        repr(sorted(legacy_stable.items())).encode("utf-8")
    ).hexdigest()
    assert listing_key(payload) == expected
