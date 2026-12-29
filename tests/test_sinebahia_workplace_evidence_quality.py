from datetime import date

from app.official_sine_html_csv import (
    _explicit_workplace_evidence,
    parse_sinebahia_html,
)


SINEBAHIA_URL = "https://www.ba.gov.br/trabalho/280/vagas-do-dia-sinebahia"


def test_lauro_and_habilitacao_are_separated():
    result = _explicit_workplace_evidence([
        "Disponibilidade para trabalhar em Lauro e Habilitação (B)"
    ])
    assert result == ["Trabalhar em Lauro"]


def test_work_shift_is_not_a_workplace():
    result = _explicit_workplace_evidence([
        "Disponibilidade para trabalhar sob regime de escala 12 x 36h"
    ])
    assert result == []


def test_production_activity_is_not_a_workplace():
    result = _explicit_workplace_evidence([
        "Atividade: trabalhar na produção, ser ágil, organização."
    ])
    assert result == []


def test_labeled_production_activity_is_not_a_workplace():
    result = _explicit_workplace_evidence(["Local de trabalho: na produção"])
    assert result == []


def test_exact_city_from_labeled_workplace_is_preserved():
    result = _explicit_workplace_evidence(["Local de trabalho: Itajuípe"])
    assert result == ["Trabalhar em Itajuípe"]


def test_two_municipalities_remain_together_for_manual_review():
    result = _explicit_workplace_evidence([
        "Disponibilidade para trabalhar em Vitória da Conquista e Barra do Choça"
    ])
    assert result == ["Trabalhar em Vitória da Conquista e Barra do Choça"]


def test_real_sinebahia_style_rows_only_keep_city_evidence():
    html = """
    <main>
      <p>Última atualização: 28/12/2026 às 16:35</p>
      <h2>VAGAS PARA SALVADOR DIA 29/12/2026</h2>

      <h3>OPERADOR DE EMPILHADEIRA</h3>
      <p>Disponibilidade para trabalhar em Lauro e Habilitação (B)</p>
      <p>02 VAGAS</p>

      <h3>OFICIAL DE MANUTENÇÃO</h3>
      <p>Disponibilidade para trabalhar sob regime de escala 12 x 36h</p>
      <p>02 VAGAS</p>

      <h3>AUXILIAR DE PRODUÇÃO</h3>
      <p>Atividade: trabalhar na produção, ser ágil, organização.</p>
      <p>05 VAGAS</p>

      <h3>SUPERVISOR DE COSTURA DO VESTUÁRIO</h3>
      <p>Local de trabalho: Itajuípe</p>
      <p>02 VAGAS</p>
    </main>
    """
    rows = parse_sinebahia_html(
        html,
        source_url=SINEBAHIA_URL,
        today=date(2026, 12, 28),
    )

    assert len(rows) == 4
    assert rows[0].workplace_evidence == ("Trabalhar em Lauro",)
    assert rows[1].workplace_evidence == ()
    assert rows[2].workplace_evidence == ()
    assert rows[3].workplace_evidence == ("Trabalhar em Itajuípe",)

    # A extração não atribui local de trabalho nem altera o município da seção.
    assert all(row.workplace is None for row in rows)
    assert all(row.section_municipality_name == "Salvador" for row in rows)
    assert all(row.status == "review" for row in rows)
