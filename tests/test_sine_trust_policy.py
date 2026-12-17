from datetime import date

from app.official_list_worker import _source_trust_metadata


SOURCE_URL = "https://caxias.rs.gov.br/servicos/vagas-sine"
PDF_URL = "https://gcpstorage.caxias.rs.gov.br/documents/2026/12/painel.pdf"


def test_official_sine_domains_have_trusted_origin_but_not_confirmed_availability():
    metadata, warnings = _source_trust_metadata(
        SOURCE_URL,
        PDF_URL,
        "2026-12-14",
        today=date(2026, 12, 17),
        stale_after_days=14,
    )

    assert metadata == {
        "source_origin_status": "official_government_domain",
        "document_freshness_status": "current",
        "availability_status": "not_confirmed",
    }
    assert any("Origem governamental confirmada" in warning for warning in warnings)
    assert any("Disponibilidade atual não confirmada" in warning for warning in warnings)


def test_stale_document_is_not_classified_as_current():
    metadata, _ = _source_trust_metadata(
        SOURCE_URL,
        PDF_URL,
        "2026-12-01",
        today=date(2026, 12, 17),
        stale_after_days=14,
    )
    assert metadata["source_origin_status"] == "official_government_domain"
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


def test_non_government_or_http_urls_do_not_receive_official_trust():
    cases = [
        ("https://example.com/vagas", "https://example.com/painel.pdf"),
        ("http://caxias.rs.gov.br/vagas", PDF_URL),
        (SOURCE_URL, "https://caxias.rs.gov.br.attacker.example/painel.pdf"),
    ]
    for source_url, document_url in cases:
        metadata, _ = _source_trust_metadata(
            source_url,
            document_url,
            "2026-12-14",
            today=date(2026, 12, 17),
        )
        assert metadata["source_origin_status"] == "unverified"
        assert metadata["availability_status"] == "not_confirmed"
