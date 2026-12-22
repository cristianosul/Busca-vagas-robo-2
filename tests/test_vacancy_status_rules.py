from scripts.vacancy_status_rules import (
    CLOSED_PATTERNS,
    GENERIC_OPEN_PATTERNS,
    SPECIFIC_OPEN_PATTERNS,
    classify_status,
    find_signals,
)


def test_generic_program_open_message_does_not_confirm_specific_vacancy():
    text = "Nosso programa de estágio está com vagas abertas."
    generic = find_signals(GENERIC_OPEN_PATTERNS, text)
    specific = find_signals(SPECIFIC_OPEN_PATTERNS, text)
    result = classify_status(
        generic_open_signals=generic,
        visible_enabled_application_control=True,
    )
    assert generic
    assert not specific
    assert result == "revisao_sinal_generico_ou_interface"


def test_specific_open_message_still_requires_human_review():
    text = "As inscrições para esta vaga estão abertas."
    specific = find_signals(SPECIFIC_OPEN_PATTERNS, text)
    assert specific
    assert classify_status(specific_open_signals=specific) == "revisao_sinal_de_abertura_especifico"


def test_generic_registration_open_message_is_not_specific_to_a_vacancy():
    text = "Inscrições abertas para o programa de estágio."
    assert find_signals(GENERIC_OPEN_PATTERNS, text)
    assert not find_signals(SPECIFIC_OPEN_PATTERNS, text)
    assert classify_status(generic_open_signals=find_signals(GENERIC_OPEN_PATTERNS, text)) == "revisao_sinal_generico_ou_interface"


def test_closed_message_is_review_signal_not_automatic_closure():
    text = "As inscrições estão encerradas."
    closed = find_signals(CLOSED_PATTERNS, text)
    assert closed
    assert classify_status(closed_signals=closed) == "revisao_sinal_de_encerramento"


def test_expired_valid_through_is_review_signal():
    assert classify_status(expired_valid_through=True) == "revisao_sinal_de_encerramento"


def test_conflicting_open_and_closed_signals_are_flagged():
    assert classify_status(closed_signals=["closed"], specific_open_signals=["open"]) == "revisao_sinais_conflitantes"


def test_http_success_or_no_signals_does_not_mean_open():
    assert classify_status() == "revisao_sem_sinal_conclusivo"


def test_enabled_apply_button_alone_does_not_mean_open():
    assert classify_status(visible_enabled_application_control=True) == "revisao_sinal_generico_ou_interface"


def test_read_error_overrides_other_signals():
    assert classify_status(read_error=True, specific_open_signals=["open"]) == "nao_verificado_falha_de_leitura"
