"""Classificação conservadora de descobertas brutas; não altera o banco."""
import re
import unicodedata
from datetime import date, datetime, timedelta
from urllib.parse import urlsplit

UF_NAMES = {
    "AC":"acre","AL":"alagoas","AP":"amapa","AM":"amazonas","BA":"bahia",
    "CE":"ceara","DF":"distrito federal","ES":"espirito santo","GO":"goias",
    "MA":"maranhao","MT":"mato grosso","MS":"mato grosso do sul","MG":"minas gerais",
    "PA":"para","PB":"paraiba","PR":"parana","PE":"pernambuco","PI":"piaui",
    "RJ":"rio de janeiro","RN":"rio grande do norte","RS":"rio grande do sul",
    "RO":"rondonia","RR":"roraima","SC":"santa catarina","SP":"sao paulo",
    "SE":"sergipe","TO":"tocantins",
}
MONTHS = {name:i for i,name in enumerate(
    ("janeiro","fevereiro","marco","abril","maio","junho","julho",
     "agosto","setembro","outubro","novembro","dezembro"), 1)}

def plain(value):
    value = unicodedata.normalize("NFKD", str(value).casefold())
    return "".join(c for c in value if not unicodedata.combining(c))

def _valid_date(year, month, day):
    try:
        return date(int(year), int(month), int(day))
    except (TypeError, ValueError):
        return None

def extract_publication_date(text):
    """Extrai datas explícitas, inclusive Posted: ISO; ignora last_seen_at."""
    if not isinstance(text, str):
        return None
    # Datas ISO com ou sem horário/fuso, comuns nos metadados de redes sociais.
    iso = re.search(
        r"\b(20\d{2})-(\d{2})-(\d{2})(?:[Tt ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?",
        text,
    )
    if iso:
        found = _valid_date(*iso.groups())
        if found:
            return found
    for pattern, order in (
        (r"\b(20\d{2})-(\d{1,2})-(\d{1,2})\b", "ymd"),
        (r"\b(\d{1,2})[/.](\d{1,2})[/.](20\d{2})\b", "dmy"),
    ):
        match = re.search(pattern, text)
        if match:
            a,b,c = map(int, match.groups())
            found = _valid_date(a,b,c) if order == "ymd" else _valid_date(c,b,a)
            if found:
                return found
    normalized = plain(text)
    months = "|".join(MONTHS)
    match = re.search(rf"\b(\d{{1,2}})\s+de\s+({months})\s+de\s+(20\d{{2}})\b", normalized)
    if match:
        return _valid_date(match.group(3), MONTHS[match.group(2)], match.group(1))
    return None

def classify_type(title, url, snippet):
    title_n = plain(title)
    text = plain(f"{title} {snippet}")
    host = (urlsplit(url).hostname or "").lower()
    path = (urlsplit(url).path or "").lower()

    # Uma URL de grupo não identifica uma publicação individual.
    if "facebook.com/groups/" in url.lower() and "/posts/" not in path:
        return "job_group"
    news_cues = (
        "noticia", "reportagem", "jornal", "saiba como", "segundo a",
        "mil vagas", "mil oportunidades", "mais de ", "materia publicada",
        "nesta sexta", "nesta terca", "para esta terca", "disponiveis nas agencias",
    )
    if any(cue in text for cue in news_cues):
        return "news"
    if host.endswith("gov.br") or (
        any(x in text for x in ("sine", "secretaria do trabalho", "portal do trabalhador", "casa do trabalhador"))
        and any(x in text for x in ("servico", "atendimento", "como funciona", "cadastro", "atualizadas diariamente"))
    ):
        return "institutional_portal"
    if any(x in text for x in ("agencia de emprego", "consultoria de recrutamento", "headhunter")):
        return "agency"
    if any(x in text for x in ("contratando", "envie seu curriculo", "vaga para", "vagas abertas", "requisitos", "candidatar")):
        return "individual_vacancy"
    if "facebook.com" in host:
        return "individual_vacancy" if "/posts/" in path else "job_group"
    return "generic_page"

def location_signal(text, municipality_name, target_state):
    """Só marca incompatibilidade quando há localidade explícita e inequívoca."""
    normalized = plain(text)
    city = plain(municipality_name)
    state = target_state.upper()

    # A cidade-alvo explícita prevalece sobre menções contextuais a outros estados.
    if city and re.search(rf"\b{re.escape(city)}\b", normalized):
        return "consistent"
    # UF divergente só conta quando ligada a um marcador de local/endereço,
    # evitando interpretar menções editoriais a outros estados como localização.
    for uf in UF_NAMES:
        if uf == state:
            continue
        pattern = rf"(?:local|localizacao|endereco|📍|unidade|loja)\s*[:\-]?\s*[^.\n]{{0,100}}(?:[,/\-]\s*|\s+)\b{uf}\b"
        if re.search(pattern, normalized, re.I):
            return "mismatch"
    # Nome de outro município seguido de UF em formato típico de localização.
    if re.search(r"(?:,\s*|/\s*|\-\s*)(?:ac|al|ap|am|ba|ce|df|es|go|ma|mt|ms|mg|pa|pb|pr|pe|pi|rj|rn|rs|ro|rr|sc|sp|se|to)\b", normalized):
        # Não inferir mismatch apenas de UF; confirmar se há marcador geográfico.
        if re.search(r"\b(?:local|localizacao|endereco|cidade|bairro)\b", normalized):
            for uf in UF_NAMES:
                if uf != state and re.search(rf"(?:[,/ -]){uf}\b", normalized):
                    return "mismatch"
    target_name = plain(UF_NAMES.get(state, state))
    if re.search(rf"\b{re.escape(target_name)}\b", normalized) or re.search(rf"(?:[,/ -]){state}\b", text, re.I):
        return "consistent"
    return "not_confirmed"

def assess_discovery(result, *, municipality_name, state, today=None, stale_after_days=45):
    """Produz sinais para revisão; nunca aprova, rejeita ou exclui."""
    if not isinstance(result, dict):
        result = {}
    if not isinstance(municipality_name, str) or not municipality_name.strip():
        raise ValueError("município obrigatório")
    if not isinstance(state, str) or not re.fullmatch(r"[A-Za-z]{2}", state):
        raise ValueError("UF inválida")
    if isinstance(stale_after_days, bool) or not isinstance(stale_after_days, int) or stale_after_days < 1:
        raise ValueError("stale_after_days deve ser inteiro positivo")
    title = result.get("title") if isinstance(result.get("title"), str) else ""
    url = result.get("url") if isinstance(result.get("url"), str) else ""
    snippet = result.get("snippet") if isinstance(result.get("snippet"), str) else ""
    text = f"{title} {snippet}"
    kind = classify_type(title, url, snippet)
    location = location_signal(text, municipality_name, state)
    published = extract_publication_date(text)
    reference = today or date.today()
    if published is None:
        date_status = "unknown"
    elif published > reference + timedelta(days=1):
        date_status = "invalid_future"
    elif published < reference - timedelta(days=stale_after_days):
        date_status = "stale"
    else:
        date_status = "recent"
    flags = []
    if location == "mismatch":
        flags.append("possible_wrong_location")
    elif location == "not_confirmed":
        flags.append("location_not_confirmed")
    if date_status == "stale":
        flags.append("date_older_than_threshold")
    elif date_status == "unknown":
        flags.append("publication_date_not_found")
    elif date_status == "invalid_future":
        flags.append("publication_date_in_future")
    if kind != "individual_vacancy":
        flags.append(f"result_type_{kind}")
    return {
        "result_type": kind,
        "location_status": location,
        "publication_date": published.isoformat() if published else None,
        "date_status": date_status,
        "flags": flags,
        "decision": "review",
        "note": "Sinal auxiliar; exige verificação da página original e revisão humana.",
    }
