"""Sinais conservadores de qualidade para descobertas brutas; sem escrita no banco."""
import re
import unicodedata
from datetime import date, timedelta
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
    value = unicodedata.normalize("NFKD", value.casefold())
    return "".join(c for c in value if not unicodedata.combining(c))

def extract_publication_date(text):
    """Extrai datas explícitas; deliberadamente ignora last_seen_at."""
    if not isinstance(text, str):
        return None
    for pattern, order in (
        (r"\b(20\d{2})-(\d{1,2})-(\d{1,2})\b", "ymd"),
        (r"\b(\d{1,2})[/.](\d{1,2})[/.](20\d{2})\b", "dmy"),
    ):
        match = re.search(pattern, text)
        if match:
            a,b,c = map(int, match.groups())
            try:
                return date(a,b,c) if order == "ymd" else date(c,b,a)
            except ValueError:
                return None
    normalized = plain(text)
    months = "|".join(MONTHS)
    match = re.search(rf"\b(\d{{1,2}})\s+de\s+({months})\s+de\s+(20\d{{2}})\b", normalized)
    if match:
        try:
            return date(int(match.group(3)), MONTHS[match.group(2)], int(match.group(1)))
        except ValueError:
            return None
    return None

def classify_type(title, url, snippet):
    text = plain(f"{title} {snippet}")
    host = (urlsplit(url).hostname or "").lower()
    if "facebook.com/groups/" in url.lower() or "grupo de vagas" in text:
        return "job_group"
    if any(x in text for x in ("noticia", "reportagem", "jornal", "saiba como", "mil vagas abertas")):
        return "news"
    if host.endswith("gov.br") or (
        any(x in text for x in ("sine", "secretaria do trabalho", "portal do trabalhador"))
        and any(x in text for x in ("servico", "atendimento", "como funciona", "cadastro"))
    ):
        return "institutional_portal"
    if any(x in text for x in ("agencia de emprego", "consultoria de recrutamento", "headhunter")):
        return "agency"
    if any(x in text for x in ("contratando", "envie seu curriculo", "vagas abertas", "requisitos", "candidatar")):
        return "individual_vacancy"
    if "facebook.com" in host:
        return "job_group"
    return "generic_page"

def location_signal(text, target_state):
    normalized = plain(text)
    target_state = target_state.upper()
    for uf, name in UF_NAMES.items():
        if uf == target_state:
            continue
        if re.search(rf"(?:/|-|,|\()\s*{uf}\b", normalized, re.I) or re.search(rf"\b{re.escape(name)}\b", normalized):
            return "mismatch"
    target = plain(UF_NAMES.get(target_state, target_state))
    if re.search(rf"\b{re.escape(target)}\b", normalized) or re.search(
        rf"(?:/|-|,|\()\s*{target_state}\b", text, re.I
    ):
        return "consistent"
    return "not_confirmed"

def assess_discovery(result, *, municipality_name, state, today=None, stale_after_days=45):
    """Classifica sem aprovar/rejeitar, excluir ou alterar a descoberta."""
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
    location = location_signal(text, state)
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
        flags.append("possible_wrong_state")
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
