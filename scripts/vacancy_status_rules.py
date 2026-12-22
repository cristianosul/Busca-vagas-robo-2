"""Regras puras e conservadoras para interpretar sinais públicos de status.

Este módulo não acessa a rede, não acessa banco de dados e não altera vagas.
Nenhum sinal isolado confirma automaticamente que uma vaga está aberta/fechada.
"""
from __future__ import annotations

import re
from typing import Iterable

CLOSED_PATTERNS = (
    r"\bvaga\s+(?:foi\s+)?encerrada\b",
    r"\bprocesso\s+seletivo\s+(?:foi\s+)?encerrado\b",
    r"\binscri[cç][õo]es?\s+(?:est[aã]o\s+)?encerradas?\b",
    r"\besta\s+vaga\s+(?:foi\s+)?encerrada\b",
    r"\bcandidaturas?\s+(?:est[aã]o\s+)?encerradas?\b",
    r"\bn[aã]o\s+est[aá]\s+(?:mais\s+)?recebendo\s+(?:inscri[cç][õo]es|candidaturas)\b",
    r"\boportunidade\s+n[aã]o\s+est[aá]\s+mais\s+dispon[ií]vel\b",
    r"\bjob\s+(?:is\s+)?closed\b",
    r"\bposition\s+has\s+been\s+filled\b",
    r"\bapplications?\s+are\s+closed\b",
)

# Relacionam a abertura à vaga/candidatura, mas ainda geram somente revisão.
SPECIFIC_OPEN_PATTERNS = (
    r"\binscri[cç][õo]es?\s+para\s+(?:esta|a)\s+vaga\s+(?:est[aã]o\s+)?abertas?\b",
    r"\bcandidaturas?\s+para\s+(?:esta|a)\s+vaga\s+(?:est[aã]o\s+)?abertas?\b",
    r"\besta\s+vaga\s+(?:est[aá]\s+)?aberta\b",
)

# "Vagas abertas" pode se referir a um programa, empresa ou página inteira.
GENERIC_OPEN_PATTERNS = (
    r"\bvagas?\s+abertas?\b",
    r"\binscri[cç][õo]es?\s+abertas?\b",
    r"\bprograma\s+de\s+est[aá]gio.{0,100}\bvagas?\s+abertas?\b",
)


def find_signals(patterns: Iterable[str], page_text: str | None) -> list[str]:
    text = page_text or ""
    return [pattern for pattern in patterns if re.search(pattern, text, flags=re.IGNORECASE)]


def classify_status(
    *,
    read_error: bool = False,
    closed_signals: Iterable[str] = (),
    expired_valid_through: bool = False,
    specific_open_signals: Iterable[str] = (),
    generic_open_signals: Iterable[str] = (),
    visible_enabled_application_control: bool = False,
) -> str:
    """Classifica evidências sem decidir automaticamente o status operacional."""
    if read_error:
        return "nao_verificado_falha_de_leitura"

    has_closed = bool(tuple(closed_signals)) or expired_valid_through
    has_specific_open = bool(tuple(specific_open_signals))
    has_generic_open_or_cta = (
        bool(tuple(generic_open_signals)) or visible_enabled_application_control
    )

    if has_closed and (has_specific_open or has_generic_open_or_cta):
        return "revisao_sinais_conflitantes"
    if has_closed:
        return "revisao_sinal_de_encerramento"
    if has_specific_open:
        return "revisao_sinal_de_abertura_especifico"
    if has_generic_open_or_cta:
        return "revisao_sinal_generico_ou_interface"
    return "revisao_sem_sinal_conclusivo"
