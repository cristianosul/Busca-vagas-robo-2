from app import company_discovery


def test_known_ats_host_is_recognized_as_external_career_link():
    assert company_discovery._is_external_ats_career_link(
        "https://boards.greenhouse.io/empresa",
        "Ver vagas abertas",
    )


def test_known_ats_job_link_is_recognized_even_with_generic_anchor_text():
    assert company_discovery._is_external_ats_career_link(
        "https://jobs.lever.co/empresa/abc123",
        "Saiba mais",
    )
    assert company_discovery._is_external_ats_career_link(
        "https://vempra.gupy.io/candidates/jobs/12345/apply",
        "Candidate-se",
    )
    assert company_discovery._is_external_ats_career_link(
        "https://jobs.smartrecruiters.com/Empresa/743999123456-analista",
        "Analista",
    )


def test_unknown_external_job_domain_is_not_treated_as_ats():
    assert not company_discovery._is_external_ats_career_link(
        "https://random.example/jobs/123",
        "Trabalhe conosco",
    )


def test_external_ats_root_without_job_signal_is_not_accepted():
    assert not company_discovery._is_external_ats_career_link(
        "https://boards.greenhouse.io/",
        "Site institucional",
    )


def test_official_site_discovery_includes_trusted_ats_and_blocks_random_external_host(monkeypatch):
    import httpx

    html = """
    <html><body>
      <a href="https://boards.greenhouse.io/empresaexemplo">Ver vagas</a>
      <a href="https://jobs.lever.co/empresaexemplo/abc123">Saiba mais</a>
      <a href="https://vempra.gupy.io/candidates/jobs/12345/apply">Candidate-se</a>
      <a href="https://random.example/jobs/123">Vagas externas</a>
      <a href="/carreiras">Trabalhe conosco</a>
    </body></html>
    """

    def handler(request):
        host = request.headers.get("host", "")
        if request.url.path == "/robots.txt":
            return httpx.Response(404, request=request)
        if host == "example.com":
            return httpx.Response(
                200,
                headers={"content-type": "text/html"},
                text=html,
                request=request,
            )
        raise AssertionError(f"Host inesperado foi acessado: {host}")

    real_client = httpx.Client

    def fake_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(company_discovery.httpx, "Client", fake_client)
    monkeypatch.setattr(
        company_discovery,
        "_validate_public_dns",
        lambda host, deadline: ["93.184.216.34"],
    )
    monkeypatch.setattr(
        company_discovery,
        "_wait_for_domain_rate_limit",
        lambda host, deadline: None,
    )

    candidates = company_discovery.discover_career_pages(
        "Empresa Exemplo",
        "https://example.com",
    )
    urls = {candidate.page_url for candidate in candidates}

    assert "https://boards.greenhouse.io/empresaexemplo" in urls
    assert "https://jobs.lever.co/empresaexemplo/abc123" in urls
    assert "https://vempra.gupy.io/candidates/jobs/12345/apply" in urls
    assert "https://example.com/carreiras" in urls
    assert "https://random.example/jobs/123" not in urls


def test_external_ats_link_still_requires_https_and_exact_vendor_domain():
    assert not company_discovery._is_external_ats_career_link(
        "http://jobs.lever.co/empresa/abc123",
        "Vaga",
    )
    assert not company_discovery._is_external_ats_career_link(
        "https://boards.greenhouse.io.evil.example/empresa/jobs/123",
        "Vaga",
    )
