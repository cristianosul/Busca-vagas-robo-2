from datetime import date

from app.official_list_worker import _source_trust_metadata


SOURCE_URL = "https://caxias.rs.gov.br/servicos/desenvolvimento-economico/vagas-de-emprego-fgtas-sine"
PDF_URL = "https://gcpstorage.caxias.rs.gov.br/documents/2026/12/painel.pdf"


def test_verified_caxias_sine_source_is_trusted_but_availability_is_not_confirmed():
    metadata, warnings = _source_trust_metadata(
        SOURCE_URL,
        PDF_URL,
        "2026-12-14",
        today=date(2026, 12, 17),
        stale_after_days=14,
    )

    assert metadata == {
        "source_origin_status": "official_government_domain",
        "sine_source_verification_status": "verified_official_sine_source",
        "verified_sine_source_id": "caxias_fgtas_sine",
        "document_freshness_status": "current",
        "availability_status": "not_confirmed",
    }
    assert any("Fonte oficial SINE verificada" in warning for warning in warnings)
    assert any("Disponibilidade atual não confirmada" in warning for warning in warnings)


def test_known_statewide_sine_sources_are_registered():
    cases = [
        (
            "https://www.fgtas.rs.gov.br/empregos-no-rs",
            "https://fgtas.rs.gov.br/arquivo/vagas.pdf",
            "fgtas_rs_empregos",
        ),
        (
            "https://www.sedepe.pe.gov.br/vaga-de-emprego/",
            "https://www.sedepe.pe.gov.br/documentos/vagas.pdf",
            "sedepe_pe_vagas",
        ),
        (
            "https://portal.pi.gov.br/sine/vagas-de-emprego/",
            "https://portal.pi.gov.br/sine/download/vagas.pdf",
            "sine_pi_vagas",
        ),
        (
            "https://www.social.mg.gov.br/trabalho-e-emprego/mercado-de-trabalho/sine/painel-de-vagas-do-sine",
            "https://social.mg.gov.br/documentos/painel.pdf",
            "sine_mg_painel",
        ),
    ]
    for source_url, document_url, expected_id in cases:
        metadata, _ = _source_trust_metadata(
            source_url, document_url, None, today=date(2026, 12, 17)
        )
        assert metadata["sine_source_verification_status"] == "verified_official_sine_source"
        assert metadata["verified_sine_source_id"] == expected_id
        assert metadata["document_freshness_status"] == "unknown"
        assert metadata["availability_status"] == "not_confirmed"


def test_stale_document_is_not_classified_as_current():
    metadata, _ = _source_trust_metadata(
        SOURCE_URL,
        PDF_URL,
        "2026-12-01",
        today=date(2026, 12, 17),
        stale_after_days=14,
    )
    assert metadata["sine_source_verification_status"] == "verified_official_sine_source"
    assert metadata["document_freshness_status"] == "stale"
    assert metadata["availability_status"] == "not_confirmed"


def test_future_and_missing_dates_are_separated():
    future, _ = _source_trust_metadata(
        SOURCE_URL,
        PDF_URL,
        "2026-12-20",
        today=date(2026, 12, 17),
    )
    unknown, _ = _source_trust_metadata(
        SOURCE_URL,
        PDF_URL,
        None,
        today=date(2026, 12, 17),
    )
    assert future["document_freshness_status"] == "future"
    assert unknown["document_freshness_status"] == "unknown"
    assert future["availability_status"] == unknown["availability_status"] == "not_confirmed"


def test_unlisted_government_pages_are_not_verified_sine_sources():
    metadata, warnings = _source_trust_metadata(
        "https://example.rs.gov.br/vagas-sine",
        "https://example.rs.gov.br/painel.pdf",
        "2026-12-14",
        today=date(2026, 12, 17),
    )
    assert metadata["source_origin_status"] == "official_government_domain"
    assert metadata["sine_source_verification_status"] == "not_in_verified_sine_registry"
    assert metadata["verified_sine_source_id"] is None
    assert any("não consta no cadastro" in warning for warning in warnings)


def test_non_government_http_and_unapproved_document_hosts_do_not_receive_sine_trust():
    cases = [
        ("https://example.com/vagas", "https://example.com/painel.pdf"),
        ("http://caxias.rs.gov.br/servicos/desenvolvimento-economico/vagas-de-emprego-fgtas-sine", PDF_URL),
        (SOURCE_URL, "https://caxias.rs.gov.br.attacker.example/painel.pdf"),
        (SOURCE_URL, "https://storage.example.com/painel.pdf"),
        ("https://caxias.rs.gov.br/servicos/outro-servico", PDF_URL),
        ("https://caxias.rs.gov.br/servicos/desenvolvimento-economico/vagas-de-emprego-fgtas-sine-falso", PDF_URL),
    ]
    for source_url, document_url in cases:
        metadata, _ = _source_trust_metadata(
            source_url,
            document_url,
            "2026-12-14",
            today=date(2026, 12, 17),
        )
        assert metadata["sine_source_verification_status"] == "not_in_verified_sine_registry"
        assert metadata["availability_status"] == "not_confirmed"
