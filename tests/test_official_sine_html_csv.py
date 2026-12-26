from datetime import date

import pytest

from app.official_sine_html_csv import (
    discover_setades_csv_resources,
    is_setades_es_source,
    is_sinebahia_source,
    parse_setades_es_csv,
    parse_sinebahia_html,
)
from app.official_sine_sources import verified_sine_source_id


SINEBAHIA_URL = "https://www.ba.gov.br/trabalho/280/vagas-do-dia-sinebahia"
SETADES_URL = "https://dados.es.gov.br/dataset/vagas-de-emprego"
SETADES_CSV_URL = (
    "https://dados.es.gov.br/dataset/c43d6653-634a-4e6e-bd66-c9ca3f6ee106/"
    "resource/638f5cdd-b8ab-495d-990b-dbacce701ce2/download/vagas_anchieta.csv"
)


def test_exact_official_source_url_matching():
    assert is_sinebahia_source(SINEBAHIA_URL)
    assert is_setades_es_source(SETADES_URL)
    assert not is_sinebahia_source("https://www.ba.gov.br/trabalho/280/outra-pagina")
    assert not is_sinebahia_source("http://www.ba.gov.br/trabalho/280/vagas-do-dia-sinebahia")
    assert not is_setades_es_source("https://dados.es.gov.br.evil.example/dataset/vagas-de-emprego")
    assert not is_setades_es_source("https://dados.es.gov.br/dataset/outro-conjunto")


def test_new_sources_receive_institutional_trust_only_on_registered_paths():
    assert verified_sine_source_id(SINEBAHIA_URL, SINEBAHIA_URL) == "sinebahia_ba_vagas"
    assert verified_sine_source_id(SETADES_URL, SETADES_CSV_URL) == "setades_es_vagas"
    assert verified_sine_source_id(SETADES_URL, "https://storage.example.com/vagas.csv") is None
    assert verified_sine_source_id("https://dados.es.gov.br/dataset/outro", SETADES_CSV_URL) is None


def test_sinebahia_parser_extracts_jobs_by_city_and_keeps_future_date_in_review():
    html = """
    <html><body><nav>Menu Vagas</nav><main>
      <h2>VAGAS PARA SALVADOR DIA 28/12/2026</h2>
      <h3>ASSISTENTE DE DEPARTAMENTO PESSOAL</h3>
      <p>Superior Completo em Contabilidade</p>
      <p>Experiência mínima 06 meses na carteira</p>
      <p>Elaboração e análise de folha de pagamento.</p>
      <p>Salário: R$ 3.100,00 + benefícios</p><p>03 VAGAS</p>
      <h3>AUXILIAR DE LIMPEZA – PCD</h3>
      <p>Exclusivas para Pessoa com Deficiência</p>
      <p>Ensino Médio Completo</p><p>Salário: R$ 1.660,00</p><p>01 VAGA</p>
      <h2>VAGAS PARA JEQUIÉ/SAC DIA 28/12/2026</h2>
      <h3>RECEPCIONISTA</h3><p>Ensino médio completo</p>
      <p>Experiência comprovada na função</p><p>01 VAGA</p>
    </main></body></html>
    """

    listings = parse_sinebahia_html(
        html, source_url=SINEBAHIA_URL, today=date(2026, 12, 26)
    )

    assert len(listings) == 3
    first = listings[0]
    assert first.municipality_name == "Salvador"
    assert first.state == "BA"
    assert first.title == "ASSISTENTE DE DEPARTAMENTO PESSOAL"
    assert first.quantity == 3
    assert first.education == "Superior Completo em Contabilidade"
    assert first.experience == "Experiência mínima 06 meses na carteira"
    assert first.publication_date == "2026-12-28"
    assert first.status == "review"
    assert any("no futuro" in warning for warning in first.warnings)
    assert "Salário: R$ 3.100,00" in (first.details or "")

    pcd = listings[1]
    assert pcd.special_category == "PCD"
    assert pcd.quantity == 1
    assert any("PCD" in warning for warning in pcd.warnings)

    jequie = listings[2]
    assert jequie.municipality_name == "Jequié"
    assert jequie.workplace == "SAC"


def test_sinebahia_parser_requires_exact_origin_and_explicit_city_date_and_quantity():
    with pytest.raises(ValueError, match="URL de origem"):
        parse_sinebahia_html("<h2>VAGAS PARA SALVADOR DIA 28/12/2026</h2>", source_url="https://example.com/vagas")

    html_without_section = """
    <main><h2>Oportunidades na Bahia</h2>
    <h3>AUXILIAR DE LIMPEZA</h3><p>01 VAGA</p></main>
    """
    assert parse_sinebahia_html(html_without_section, source_url=SINEBAHIA_URL) == []

    html_without_quantity = """
    <main><h2>VAGAS PARA SALVADOR DIA 28/12/2026</h2>
    <h3>AUXILIAR DE LIMPEZA</h3><p>Ensino médio completo</p></main>
    """
    assert parse_sinebahia_html(html_without_quantity, source_url=SINEBAHIA_URL) == []



def test_sinebahia_parser_recognizes_singular_city_section_without_leaking_previous_city():
    html = """
    <main>
      <h2>VAGAS PARA FEIRA DE SANTANA DIA 28/12/2026</h2>
      <h3>OPERADOR DE CAIXA</h3><p>01 VAGA</p>
      <h2>VAGA PARA CRUZ DAS ALMAS DIA 28/12/2026</h2>
      <h3>SECRETÁRIA DO LAR</h3><p>01 VAGA</p>
    </main>
    """
    listings = parse_sinebahia_html(
        html, source_url=SINEBAHIA_URL, today=date(2026, 12, 26)
    )
    assert [(item.municipality_name, item.title) for item in listings] == [
        ("Feira De Santana", "OPERADOR DE CAIXA"),
        ("Cruz Das Almas", "SECRETÁRIA DO LAR"),
    ]

def test_sinebahia_old_listing_becomes_stale_but_never_approved():
    html = """
    <main><h2>VAGAS PARA SALVADOR DIA 01/11/2026</h2>
    <h3>ATENDENTE DE LOJA</h3><p>01 VAGA</p></main>
    """
    listings = parse_sinebahia_html(
        html, source_url=SINEBAHIA_URL, today=date(2026, 12, 1), stale_after_days=14
    )
    assert len(listings) == 1
    assert listings[0].status == "stale"


def test_setades_resource_discovery_is_host_dataset_path_and_ibge_city_restricted():
    html = f"""
    <html><body>
      <a href="/dataset/c43d6653-634a-4e6e-bd66-c9ca3f6ee106/resource/638f5cdd-b8ab-495d-990b-dbacce701ce2/download/vagas_anchieta.csv">VAGAS_ANCHIETA</a>
      <a href="/dataset/c43d6653-634a-4e6e-bd66-c9ca3f6ee106/resource/96788c13-63c1-4a31-9542-df0daf036688/download/vagas_nova_venecia.csv">VAGAS_NOVA_VENECIA</a>
      <a href="https://example.com/vagas_vitoria.csv">externo</a>
      <a href="/dataset/aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa/resource/638f5cdd-b8ab-495d-990b-dbacce701ce2/download/vagas_serra.csv">outro dataset</a>
      <a href="/dataset/c43d6653-634a-4e6e-bd66-c9ca3f6ee106/resource/638f5cdd-b8ab-495d-990b-dbacce701ce2/download/vagas_cidade_desconhecida.csv">unknown</a>
    </body></html>
    """
    resources = discover_setades_csv_resources(
        html,
        SETADES_URL,
        {"Anchieta", "Nova Venécia", "Serra"},
    )
    assert resources == [
        ("https://dados.es.gov.br/dataset/c43d6653-634a-4e6e-bd66-c9ca3f6ee106/resource/638f5cdd-b8ab-495d-990b-dbacce701ce2/download/vagas_anchieta.csv", "Anchieta"),
        ("https://dados.es.gov.br/dataset/c43d6653-634a-4e6e-bd66-c9ca3f6ee106/resource/96788c13-63c1-4a31-9542-df0daf036688/download/vagas_nova_venecia.csv", "Nova Venécia"),
    ]


def test_setades_parser_maps_columns_and_preserves_row_date_code_and_post():
    csv_text = """VAGA,CODIGO DA VAGA,DESCRICAO DA VAGA,EXIGENCIA DE QUALIFICACAO,EXIGENCIA DE ESCOLARIZACAO,QUANTIDADE,dataAtualizacao,posto
AUXILIAR ADMINISTRATIVO,12345,Atender clientes e organizar arquivos,Experiência em atendimento,Ensino médio completo,2,2026-12-23T03:00:00,Agência do Trabalhador de Anchieta
"""
    listings = parse_setades_es_csv(
        csv_text,
        municipality_name="Anchieta",
        source_url=SETADES_URL,
        document_url=SETADES_CSV_URL,
        today=date(2026, 12, 26),
    )

    assert len(listings) == 1
    item = listings[0]
    assert item.municipality_name == "Anchieta"
    assert item.state == "ES"
    assert item.title == "AUXILIAR ADMINISTRATIVO"
    assert item.quantity == 2
    assert item.education == "Ensino médio completo"
    assert item.workplace == "Agência do Trabalhador de Anchieta"
    assert item.publication_date == "2026-12-23"
    assert "Código da vaga: 12345" in (item.details or "")
    assert "Experiência em atendimento" in (item.details or "")
    assert item.status == "review"
    assert item.salary is None
    assert item.experience is None


def test_setades_future_and_old_rows_are_review_or_stale_not_approved():
    csv_text = """VAGA,CODIGO DA VAGA,DESCRICAO DA VAGA,EXIGENCIA DE QUALIFICACAO,EXIGENCIA DE ESCOLARIZACAO,QUANTIDADE,dataAtualizacao,posto
ATENDENTE,1,Atendimento,,Ensino médio,1,2026-12-28T00:00:00,Agência de Nova Venécia
AUXILIAR,2,Serviços gerais,,Ensino fundamental,1,2026-11-01T00:00:00,Agência de Nova Venécia
"""
    listings = parse_setades_es_csv(
        csv_text,
        municipality_name="Nova Venécia",
        source_url=SETADES_URL,
        document_url=SETADES_CSV_URL.replace("vagas_anchieta.csv", "vagas_nova_venecia.csv"),
        today=date(2026, 12, 26),
        stale_after_days=14,
    )
    assert [item.status for item in listings] == ["review", "stale"]
    assert all(item.status in {"review", "stale"} for item in listings)
    assert any("no futuro" in warning for warning in listings[0].warnings)


def test_setades_parser_rejects_missing_headers_and_untrusted_document_url():
    with pytest.raises(ValueError, match="campos obrigatórios"):
        parse_setades_es_csv(
            "cargo,quantidade\nAuxiliar,1\n",
            municipality_name="Anchieta",
            source_url=SETADES_URL,
            document_url=SETADES_CSV_URL,
        )

    with pytest.raises(ValueError, match="recurso oficial autorizado"):
        parse_setades_es_csv(
            "VAGA,QUANTIDADE,dataAtualizacao,posto\nAuxiliar,1,2026-12-20,Anchieta\n",
            municipality_name="Anchieta",
            source_url=SETADES_URL,
            document_url="https://evil.example/vagas.csv",
        )


def test_setades_parser_rejects_non_es_or_unregistered_source_page():
    with pytest.raises(ValueError, match="URL de origem"):
        parse_setades_es_csv(
            "VAGA,QUANTIDADE,dataAtualizacao,posto\nAuxiliar,1,2026-12-20,Anchieta\n",
            municipality_name="Anchieta",
            source_url="https://dados.es.gov.br/dataset/outro",
            document_url=SETADES_CSV_URL,
        )


def test_new_sources_only_trust_their_expected_document_paths():
    from app.official_sine_sources import verified_sine_source_id

    sinebahia = "https://www.ba.gov.br/trabalho/280/vagas-do-dia-sinebahia"
    assert verified_sine_source_id(sinebahia, sinebahia) == "sinebahia_ba_vagas"
    assert verified_sine_source_id(
        sinebahia, "https://www.ba.gov.br/noticias/vagas.pdf"
    ) is None

    setades = "https://dados.es.gov.br/dataset/vagas-de-emprego"
    valid_csv = (
        "https://dados.es.gov.br/dataset/c43d6653-634a-4e6e-bd66-c9ca3f6ee106/"
        "resource/01234567-89ab-cdef-0123-456789abcdef/download/vagas_anchieta.csv"
    )
    assert verified_sine_source_id(setades, valid_csv) == "setades_es_vagas"
    assert verified_sine_source_id(
        setades, "https://dados.es.gov.br/dataset/outro/resource/a/download/vagas.csv"
    ) is None


def test_setades_csv_resource_filename_must_match_ibge_municipality():
    csv_text = "VAGA,QUANTIDADE,dataAtualizacao,posto\nAuxiliar,1,2026-12-23,Anchieta\n"
    wrong_city_resource = SETADES_CSV_URL.replace("vagas_anchieta.csv", "vagas_serra.csv")
    with pytest.raises(ValueError, match="não corresponde ao recurso"):
        parse_setades_es_csv(
            csv_text,
            municipality_name="Anchieta",
            source_url=SETADES_URL,
            document_url=wrong_city_resource,
            today=date(2026, 12, 26),
        )
