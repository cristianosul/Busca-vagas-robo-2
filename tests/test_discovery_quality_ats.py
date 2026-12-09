from datetime import date

from app.discovery_quality import assess_discovery, assess_extraction_eligibility

TODAY = date(2026, 12, 8)


def assess(title, url, snippet="", city="Caxias do Sul", uf="RS"):
    return assess_discovery(
        {"title": title, "url": url, "snippet": snippet},
        municipality_name=city,
        state=uf,
        today=TODAY,
    )


def extraction(title, url, snippet="", city="Caxias do Sul", uf="RS"):
    return assess_extraction_eligibility(
        {
            "category": "job_search",
            "municipality_name": city,
            "state": uf,
            "normalized_url": url,
            "result": {"title": title, "url": url, "snippet": snippet},
        },
        today=TODAY,
    )


def test_greenhouse_company_board_is_listing_not_individual_vacancy():
    result = assess(
        "Vagas abertas na Empresa Exemplo",
        "https://boards.greenhouse.io/empresaexemplo",
        "Confira oportunidades e candidate-se.",
    )
    assert result["result_type"] == "job_listing"
    assert extraction(
        "Vagas abertas na Empresa Exemplo",
        "https://boards.greenhouse.io/empresaexemplo",
        "Confira oportunidades e candidate-se.",
    )["eligible"] is False


def test_greenhouse_job_route_is_individual_vacancy_and_stays_review():
    result = assess(
        "Analista de Suporte",
        "https://boards.greenhouse.io/empresaexemplo/jobs/123456",
        "Vaga em Caxias do Sul, RS. Requisitos e candidatura online.",
    )
    assert result["result_type"] == "individual_vacancy"
    assert result["location_status"] == "consistent"
    assert result["decision"] == "review"


def test_lever_job_route_is_individual_but_stale_date_still_blocks_extraction():
    result = extraction(
        "Desenvolvedor Python",
        "https://jobs.lever.co/empresaexemplo/abc123",
        "Vaga em Caxias do Sul, RS. Publicado em 10/01/2025.",
    )
    assert result["assessment"]["result_type"] == "individual_vacancy"
    assert result["eligible"] is False
    assert any("data antiga" in reason for reason in result["reasons"])


def test_smartrecruiters_job_route_is_individual():
    result = assess(
        "Auxiliar Administrativo",
        "https://careers.smartrecruiters.com/EmpresaExemplo/743999123456",
        "Vaga para auxiliar em Caxias do Sul, RS. Candidate-se.",
    )
    assert result["result_type"] == "individual_vacancy"
    assert result["location_status"] == "consistent"


def test_workday_career_landing_is_not_a_vacancy():
    result = assess(
        "Careers at Empresa Exemplo",
        "https://empresa.myworkdayjobs.com/pt-BR/Carreiras",
        "Conheça nossas oportunidades.",
    )
    assert result["result_type"] == "job_listing"


def test_unknown_host_does_not_receive_ats_route_classification():
    result = assess(
        "Portal de oportunidades",
        "https://jobs.example.org/empresa/123",
        "Informações gerais sobre oportunidades.",
    )
    assert result["result_type"] == "generic_page"


def test_candidate_se_hyphen_is_not_mistaken_for_state_uf_se():
    result = assess(
        "Auxiliar Administrativo",
        "https://careers.smartrecruiters.com/EmpresaExemplo/743999123456",
        "Vaga para auxiliar em Caxias do Sul, RS. Candidate-se.",
    )
    assert result["result_type"] == "individual_vacancy"
    assert result["location_status"] == "consistent"


def test_smartrecruiters_direct_job_host_is_individual_vacancy():
    result = assess(
        "Analista de Dados",
        "https://jobs.smartrecruiters.com/Empresa/743999123456-analista",
        "Vaga em Caxias do Sul, RS. Candidate-se.",
    )
    assert result["result_type"] == "individual_vacancy"
    assert result["location_status"] == "consistent"


def test_gupy_candidate_job_route_is_individual_vacancy():
    result = assess(
        "Auxiliar de Produção",
        "https://vempra.gupy.io/candidates/jobs/12345/apply",
        "Vaga em Caxias do Sul, RS. Candidate-se.",
    )
    assert result["result_type"] == "individual_vacancy"
    assert result["location_status"] == "consistent"


def test_gupy_company_career_root_is_listing_not_individual_vacancy():
    result = assess(
        "Trabalhe Conosco",
        "https://vempra.gupy.io/",
        "Conheça nossas oportunidades e candidate-se.",
    )
    assert result["result_type"] == "job_listing"


def test_greenhouse_direct_job_id_url_is_individual_vacancy():
    result = assess(
        "Técnico de Manutenção",
        "https://boards.greenhouse.io/123456",
        "Vaga em Caxias do Sul, RS. Candidate-se.",
    )
    assert result["result_type"] == "individual_vacancy"
    assert result["location_status"] == "consistent"
