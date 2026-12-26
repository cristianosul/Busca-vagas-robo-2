from app.official_sine_registry_audit import (
    classify_discovery,
    match_registered_source_page,
)


def test_caxias_source_page_matches_exact_registry_entry():
    match = match_registered_source_page(
        "https://caxias.rs.gov.br/servicos/desenvolvimento-economico/"
        "vagas-de-emprego-fgtas-sine"
    )
    assert match is not None
    assert match["source_id"] == "caxias_fgtas_sine"
    assert "gcpstorage.caxias.rs.gov.br" in match["document_hosts"]


def test_registered_sources_match_their_declared_paths():
    cases = [
        ("https://www.fgtas.rs.gov.br/empregos-no-rs", "fgtas_rs_empregos"),
        ("https://www.sedepe.pe.gov.br/vaga-de-emprego/", "sedepe_pe_vagas"),
        ("https://portal.pi.gov.br/sine/vagas-de-emprego/", "sine_pi_vagas"),
        (
            "https://www.social.mg.gov.br/trabalho-e-emprego/mercado-de-trabalho/"
            "sine/painel-de-vagas-do-sine",
            "sine_mg_painel",
        ),
    ]
    for url, expected in cases:
        assert match_registered_source_page(url)["source_id"] == expected


def test_unregistered_official_sine_page_is_flagged_for_review():
    match = classify_discovery({
        "category": "regional_public_sources",
        "normalized_url": "https://trabalho.exemplo.rs.gov.br/sine/vagas",
        "state": "RS",
        "municipality_name": "Pelotas",
        "last_seen_at": "2026-12-24T10:00:00Z",
        "result": {
            "title": "Painel SINE - Vagas de emprego",
            "snippet": "Sistema Nacional de Emprego do município.",
        },
    })
    assert match["status"] == "UNREGISTERED_OFFICIAL_SINE_CANDIDATE"
    assert match["source_id"] is None


def test_official_pdf_without_parent_page_is_not_auto_matched():
    match = classify_discovery({
        "category": "regional_public_sources",
        "normalized_url": "https://portal.exemplo.gov.br/arquivos/vagas.pdf",
        "state": "RS",
        "result": {"title": "Lista de vagas SINE", "snippet": "FGTAS/SINE"},
    })
    assert match["status"] == "OFFICIAL_DOCUMENT_WITHOUT_SOURCE_PAGE_MATCH"
    assert match["source_id"] is None


def test_non_government_and_social_discoveries_are_ignored():
    assert classify_discovery({
        "category": "regional_public_sources",
        "normalized_url": "https://example.com/sine/vagas",
        "result": {"title": "SINE vagas"},
    }) is None
    assert classify_discovery({
        "category": "social:facebook",
        "normalized_url": "https://example.gov.br/sine/vagas",
        "result": {"title": "SINE vagas"},
    }) is None
