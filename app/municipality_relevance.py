"""Validação conservadora da localidade de resultados de busca municipal."""

import re
import unicodedata
from urllib.parse import urlsplit

STATE_NAMES = {
    "AC": "Acre", "AL": "Alagoas", "AP": "Amapa", "AM": "Amazonas",
    "BA": "Bahia", "CE": "Ceara", "DF": "Distrito Federal",
    "ES": "Espirito Santo", "GO": "Goias", "MA": "Maranhao",
    "MT": "Mato Grosso", "MS": "Mato Grosso do Sul", "MG": "Minas Gerais",
    "PA": "Para", "PB": "Paraiba", "PR": "Parana", "PE": "Pernambuco",
    "PI": "Piaui", "RJ": "Rio de Janeiro", "RN": "Rio Grande do Norte",
    "RS": "Rio Grande do Sul", "RO": "Rondonia", "RR": "Roraima",
    "SC": "Santa Catarina", "SP": "Sao Paulo", "SE": "Sergipe",
    "TO": "Tocantins",
}


def _plain(value):
    value = unicodedata.normalize("NFKD", str(value or ""))
    value = "".join(char for char in value if not unicodedata.combining(char))
    return re.sub(r"[^a-z0-9]+", " ", value.casefold()).strip()


def _contains_phrase(text, phrase):
    return f" {_plain(phrase)} " in f" {_plain(text)} "


def result_matches_municipality(result, municipality_name, state):
    """Exige município e UF na evidência do resultado, nunca na consulta."""
    if result is None or not isinstance(municipality_name, str):
        return False
    state = state.upper() if isinstance(state, str) else ""
    if not municipality_name.strip() or state not in STATE_NAMES:
        return False

    if isinstance(result, dict):
        title = result.get("title", "")
        snippet = result.get("snippet", result.get("content", ""))
        url = result.get("url", "")
    else:
        title = getattr(result, "title", "")
        snippet = getattr(result, "snippet", "")
        url = getattr(result, "url", "")

    evidence = " ".join(str(part or "") for part in (title, snippet, url))
    if not _contains_phrase(evidence, municipality_name):
        return False

    if _contains_phrase(evidence, STATE_NAMES[state]):
        return True

    normalized = _plain(evidence)
    if re.search(rf"(?<![a-z0-9]){re.escape(state.lower())}(?![a-z0-9])", normalized):
        return True

    try:
        host = (urlsplit(str(url)).hostname or "").lower()
    except ValueError:
        host = ""
    return state.lower() in host.split(".")
