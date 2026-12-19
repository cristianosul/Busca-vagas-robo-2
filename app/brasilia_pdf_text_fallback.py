"""Fallback conservador para a tabela de seis colunas da Agência Brasília."""
from __future__ import annotations
import re
import unicodedata

_DF_WORKPLACES = (
    "CEILANDIA NORTE", "CEILANDIA SUL", "ASA NORTE", "ASA SUL",
    "SAMAMBAIA NORTE", "SAMAMBAIA SUL", "TAGUATINGA NORTE",
    "TAGUATINGA SUL", "RIACHO FUNDO II", "RIACHO FUNDO I",
    "SOBRADINHO II", "CRUZEIRO VELHO", "GUARA II", "GUARA I",
    "PLANO PILOTO", "VILA PLANALTO", "JARDINS MANGUEIRAL",
    "SETOR DE INDUSTRIA E ABASTECIMENTO", "SETOR COMERCIAL SUL",
    "SETOR COMERCIAL NORTE", "SETOR DE OFICINAS NORTE",
    "SETOR DE OFICINAS SUL", "CIDADE DO AUTOMOVEL", "POLO JK",
    "BRAZLANDIA", "CANDANGOLANDIA", "CEILANDIA", "CRUZEIRO",
    "GAMA", "GUARA", "ITAPOA", "LAGO NORTE", "LAGO SUL",
    "NUCLEO BANDEIRANTE", "PARANOA", "PARK WAY", "PLANALTINA",
    "SANTA MARIA", "SAO SEBASTIAO", "RECANTO DAS EMAS",
    "RIACHO FUNDO", "SAMAMBAIA", "SOBRADINHO", "SUDOESTE",
    "TAGUATINGA", "VARJAO", "ESTRUTURAL", "JARDIM BOTANICO",
    "VICENTE PIRES", "FERCAL", "SOL NASCENTE", "ARAPOANGA",
    "AGUA QUENTE", "AGUAS CLARAS", "BRASILIA", "SIA",
    "LOCAL DE TRABALHO NAO FIXO", "AREA DE DESENVOLVIMENTO ECO",
    "SETOR HABITACIONAL MESTRE D", "SETOR HABITACIONAL VICENTE",
    "AREAL", "PONTE ALTA NORTE (GAMA)", "SETOR RESIDENCIAL MESTRE D",
    "ZONA INDUSTRIAL (GUARA)", "REGIAO DOS LAGOS (SOBRADINH",
    "SETOR DE HABITACOES INDIVID", "NOVA COLINA (SOBRADINHO)",
)
_DF_EDUCATION_VALUES = tuple(sorted((
    "ENSINO FUNDAMENTAL INCOMPLETO", "ENSINO FUNDAMENTAL COMPLETO",
    "ENSINO MEDIO INCOMPLETO", "ENSINO MEDIO COMPLETO",
    "ENSINO SUPERIOR INCOMPLETO", "ENSINO SUPERIOR COMPLETO",
    "FUNDAMENTAL INCOMPLETO", "FUNDAMENTAL COMPLETO",
    "MEDIO INCOMPLETO", "MEDIO COMPLETO", "SUPERIOR INCOMPLETO",
    "SUPERIOR COMPLETO", "CURSANDO ENSINO SUPERIOR", "CURSANDO SUPERIOR",
    "CURSANDO ENSINO MEDIO", "CURSANDO MEDIO",
    "CURSANDO ENSINO FUNDAMENTAL", "CURSANDO FUNDAMENTAL",
    "NAO EXIGIDA", "ALFABETIZADO", "INDEFERENTE", "NAO INFORMADA",
), key=len, reverse=True))

def _fold(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", str(value).casefold())
    return "".join(c for c in normalized if not unicodedata.combining(c))

def _fold_with_offsets(value: str):
    folded, offsets = [], []
    for i, ch in enumerate(value):
        for item in unicodedata.normalize("NFKD", ch.casefold()):
            if not unicodedata.combining(item):
                folded.append(item); offsets.append(i)
    return "".join(folded), offsets

def _original_slice(text, offsets, start, end):
    if end <= start or start < 0 or end > len(offsets): return ""
    return text[offsets[start]:offsets[end - 1] + 1]

def parse_brasilia_six_column_text(full_text: str):
    if not isinstance(full_text, str) or not full_text.strip(): return []
    folded, offsets = _fold_with_offsets(full_text)
    header = re.search(
        r"vaga\s*:?\s*cidade\s*:?\s*quantidade\s*:?\s*salario\s*:?\s*experiencia\s+comprovada\s*:?\s*escolaridade\s*:?",
        folded,
    )
    if not header: return []
    locations = "|".join(re.escape(_fold(n)) for n in sorted(_DF_WORKPLACES, key=len, reverse=True))
    # Correção: aceita ponto final opcional após localidade conhecida.
    location_quantity = re.compile(rf"(?P<workplace>{locations})\.?\s+(?P<quantity>\d{{1,4}})\s*$")
    salary_pattern = re.compile(r"r\$\s*[\d.]+,\d{2}")
    results, seen = [], set()
    cursor = header.end()
    for salary_match in salary_pattern.finditer(folded, cursor):
        tail = folded[salary_match.end():]
        exp = re.match(r"\s*(?:\+\s*beneficios)?\s*(sim|nao)\s+", tail)
        if not exp: continue
        education_tail = tail[exp.end():]
        education_value = next((v for v in _DF_EDUCATION_VALUES if education_tail.startswith(_fold(v))), None)
        if not education_value: continue
        education_start = salary_match.end() + exp.end()
        education_end = education_start + len(_fold(education_value))
        location = location_quantity.search(folded[cursor:salary_match.start()])
        next_cursor = education_end
        if location:
            prefix = cursor + location.start()
            title = re.sub(r"\s+", " ", _original_slice(full_text, offsets, cursor, prefix)).strip(" \t\r\n:-")
            workplace = _original_slice(full_text, offsets, cursor + location.start("workplace"), cursor + location.end("workplace")).strip()
            quantity = int(location.group("quantity"))
            experience = _original_slice(full_text, offsets, salary_match.end() + exp.start(1), salary_match.end() + exp.end(1)).strip()
            education = _original_slice(full_text, offsets, education_start, education_end).strip()
            salary_end = salary_match.end()
            benefits = re.match(r"\s*(\+\s*beneficios)", tail)
            if benefits: salary_end += benefits.end(1)
            salary = _original_slice(full_text, offsets, salary_match.start(), salary_end).strip()
            if len(title) >= 3 and len(title) <= 500 and 1 <= quantity <= 10000 and workplace and re.search(r"R\$\s*[\d.]+,\d{2}", salary, re.I) and _fold(experience) in {"sim", "nao"} and len(education) >= 3:
                row = (title, workplace, quantity, salary, experience, education)
                key = (_fold(title), _fold(workplace), quantity, _fold(salary), _fold(experience), _fold(education))
                if key not in seen:
                    seen.add(key); results.append(row)
                    if len(results) > 5000: raise ValueError("PDF excede o limite de 5.000 registros.")
        cursor = next_cursor
    return results
