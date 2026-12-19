"""Fallback conservador para a tabela de seis colunas da Agência Brasília.

Converte o texto extraído do PDF em linhas estruturadas quando pdfplumber não
consegue reconstruir a tabela. Não marca vagas como ativas e não cria candidatas.
"""
from __future__ import annotations

import re
import unicodedata


# Regiões administrativas, setores e localidades que aparecem explicitamente
# na coluna CIDADE dos painéis da Agência Brasília. Algumas descrições vêm
# abreviadas/truncadas no texto extraído do PDF; elas são mantidas literalmente
# para reconhecer essas linhas sem aceitar localidades arbitrárias.
_DF_WORKPLACES = (
    "CEILANDIA NORTE", "CEILANDIA SUL", "ASA NORTE", "ASA SUL",
    "SAMAMBAIA NORTE", "SAMAMBAIA SUL", "TAGUATINGA NORTE",
    "TAGUATINGA SUL", "RIACHO FUNDO II", "RIACHO FUNDO I",
    "SOBRADINHO II", "CRUZEIRO VELHO", "GUARA II", "GUARA I",
    "PLANO PILOTO", "VILA PLANALTO", "JARDINS MANGUEIRAL",
    "SETOR DE INDUSTRIA E ABASTECIMENTO", "SETOR COMERCIAL SUL",
    "SETOR COMERCIAL NORTE", "SETOR DE OFICINAS NORTE",
    "SETOR DE OFICINAS SUL", "CIDADE DO AUTOMOVEL",
    "POLO JK", "BRAZLANDIA", "CANDANGOLANDIA", "CEILANDIA",
    "CRUZEIRO", "GAMA", "GUARA", "ITAPOA", "LAGO NORTE",
    "LAGO SUL", "NUCLEO BANDEIRANTE", "PARANOA", "PARK WAY",
    "PLANALTINA", "SANTA MARIA", "SAO SEBASTIAO",
    "RECANTO DAS EMAS", "RIACHO FUNDO", "SAMAMBAIA",
    "SOBRADINHO", "SUDOESTE", "TAGUATINGA", "VARJAO",
    "ESTRUTURAL", "JARDIM BOTANICO", "VICENTE PIRES", "FERCAL",
    "SOL NASCENTE", "ARAPOANGA", "AGUA QUENTE", "AGUAS CLARAS",
    "BRASILIA", "SIA",
    # Localidades adicionais observadas no PDF oficial de 10/12/2026.
    "LOCAL DE TRABALHO NAO FIXO",
    "AREA DE DESENVOLVIMENTO ECO",
    "SETOR HABITACIONAL MESTRE D",
    "SETOR HABITACIONAL VICENTE",
    "AREAL",
    "PONTE ALTA NORTE (GAMA)",
    "SETOR RESIDENCIAL MESTRE D",
    "ZONA INDUSTRIAL (GUARA)",
    "REGIAO DOS LAGOS (SOBRADINH",
    "SETOR DE HABITACOES INDIVID",
    "NOVA COLINA (SOBRADINHO)",
)

# Valores escolares conhecidos do painel. A extração é intencionalmente
# conservadora: uma linha com escolaridade não reconhecida não é inventada.
_DF_EDUCATION_VALUES = tuple(sorted((
    "ENSINO FUNDAMENTAL INCOMPLETO", "ENSINO FUNDAMENTAL COMPLETO",
    "ENSINO MEDIO INCOMPLETO", "ENSINO MEDIO COMPLETO",
    "ENSINO SUPERIOR INCOMPLETO", "ENSINO SUPERIOR COMPLETO",
    "FUNDAMENTAL INCOMPLETO", "FUNDAMENTAL COMPLETO",
    "MEDIO INCOMPLETO", "MEDIO COMPLETO",
    "SUPERIOR INCOMPLETO", "SUPERIOR COMPLETO",
    "CURSANDO ENSINO SUPERIOR", "CURSANDO SUPERIOR",
    "CURSANDO ENSINO MEDIO", "CURSANDO MEDIO",
    "CURSANDO ENSINO FUNDAMENTAL", "CURSANDO FUNDAMENTAL",
    "NAO EXIGIDA", "ALFABETIZADO", "INDEFERENTE", "NAO INFORMADA",
), key=len, reverse=True))


def _fold(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", str(value).casefold())
    return "".join(char for char in normalized if not unicodedata.combining(char))


def _fold_with_offsets(value: str) -> tuple[str, list[int]]:
    """Retorna texto sem acentos e o índice original de cada caractere gerado."""
    folded: list[str] = []
    offsets: list[int] = []
    for index, character in enumerate(value):
        normalized = unicodedata.normalize("NFKD", character.casefold())
        for item in normalized:
            if not unicodedata.combining(item):
                folded.append(item)
                offsets.append(index)
    return "".join(folded), offsets


def _original_slice(text: str, offsets: list[int], start: int, end: int) -> str:
    if end <= start or start < 0 or end > len(offsets):
        return ""
    return text[offsets[start]:offsets[end - 1] + 1]


def parse_brasilia_six_column_text(
    full_text: str,
) -> list[tuple[str, str, int, str, str, str]]:
    """Extrai linhas válidas: vaga, região, quantidade, salário, experiência e escolaridade.

    O limite de cada linha é ancorado no padrão monetário e validado pelos campos
    seguintes. O campo CIDADE só é aceito quando termina em localidade conhecida
    do DF. Linhas ambíguas ou incompletas são descartadas.
    """
    if not isinstance(full_text, str) or not full_text.strip():
        return []

    folded, offsets = _fold_with_offsets(full_text)
    header = re.search(
        r"vaga\s*:?\s*cidade\s*:?\s*quantidade\s*:?\s*salario\s*:?"
        r"\s*experiencia\s+comprovada\s*:?\s*escolaridade\s*:?",
        folded,
    )
    if not header:
        return []

    locations = "|".join(
        re.escape(_fold(name))
        for name in sorted(_DF_WORKPLACES, key=len, reverse=True)
    )
    location_quantity = re.compile(
        rf"(?P<workplace>{locations})\s+(?P<quantity>\d{{1,4}})\s*$"
    )
    salary_pattern = re.compile(r"r\$\s*[\d.]+,\d{2}")
    results: list[tuple[str, str, int, str, str, str]] = []
    seen: set[tuple[str, str, int, str, str, str]] = set()
    cursor = header.end()

    for salary_match in salary_pattern.finditer(folded, cursor):
        tail = folded[salary_match.end():]
        experience_match = re.match(
            r"\s*(?:\+\s*beneficios)?\s*(sim|nao)\s+", tail
        )
        if not experience_match:
            continue

        education_tail = tail[experience_match.end():]
        education_value = next(
            (value for value in _DF_EDUCATION_VALUES
             if education_tail.startswith(_fold(value))),
            None,
        )
        if not education_value:
            # Sem escolaridade reconhecida não há fronteira segura entre linhas.
            continue

        education_start = salary_match.end() + experience_match.end()
        education_end = education_start + len(_fold(education_value))
        prefix = folded[cursor:salary_match.start()]
        location_match = location_quantity.search(prefix)

        # Mesmo quando a localidade não é reconhecida, avançamos até o fim do
        # campo escolaridade para não contaminar a próxima oportunidade.
        next_cursor = education_end
        if location_match:
            title = re.sub(
                r"\s+", " ",
                _original_slice(
                    full_text, offsets, cursor, cursor + location_match.start()
                ),
            ).strip(" \t\r\n:-")
            workplace = re.sub(
                r"\s+", " ",
                _original_slice(
                    full_text,
                    offsets,
                    cursor + location_match.start("workplace"),
                    cursor + location_match.end("workplace"),
                ),
            ).strip()
            quantity = int(location_match.group("quantity"))
            experience = _original_slice(
                full_text,
                offsets,
                salary_match.end() + experience_match.start(1),
                salary_match.end() + experience_match.end(1),
            ).strip()
            education = _original_slice(
                full_text, offsets, education_start, education_end
            ).strip()

            salary_end = salary_match.end()
            benefits_match = re.match(r"\s*(\+\s*beneficios)", tail)
            if benefits_match:
                salary_end += benefits_match.end(1)
            salary = _original_slice(
                full_text, offsets, salary_match.start(), salary_end
            ).strip()

            if (
                len(title) >= 3
                and len(title) <= 500
                and 1 <= quantity <= 10_000
                and workplace
                and re.search(r"R\$\s*[\d.]+,\d{2}", salary, re.IGNORECASE)
                and _fold(experience) in {"sim", "nao"}
                and len(education) >= 3
            ):
                row = (title, workplace, quantity, salary, experience, education)
                key = (
                    _fold(title), _fold(workplace), quantity, _fold(salary),
                    _fold(experience), _fold(education),
                )
                if key not in seen:
                    seen.add(key)
                    results.append(row)
                    if len(results) > 5_000:
                        raise ValueError("PDF excede o limite de 5.000 registros.")

        cursor = next_cursor

    return results
