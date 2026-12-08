"""Classificação conservadora de descobertas brutas; não altera o banco."""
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
    "RO":"rondonia","RR":"roraima","SC":"santa catarina","SE":"sergipe","SP":"sao paulo",
    "TO":"tocantins",
}
MONTHS = {name:i for i,name in enumerate(
    ("janeiro","fevereiro","marco","abril","maio","junho","julho",
     "agosto","setembro","outubro","novembro","dezembro"), 1)}
UF_PATTERN = r"AC|AL|AP|AM|BA|CE|DF|ES|GO|MA|MT|MS|MG|PA|PB|PR|PE|PI|RJ|RN|RS|RO|RR|SC|SP|SE|TO"
NATIONAL_JOB_PLATFORMS = {
    "indeed.com", "linkedin.com", "infojobs.com.br", "glassdoor.com.br",
    "catho.com.br", "vagas.com.br", "empregos.com.br", "bne.com.br",
}

def plain(value):
    value = unicodedata.normalize("NFKD", str(value).casefold())
    return "".join(c for c in value if not unicodedata.combining(c))

def _valid_date(year, month, day):
    try:
        return date(int(year), int(month), int(day))
    except (TypeError, ValueError):
        return None

def extract_publication_date(text):
    """Extrai somente datas completas explícitas; não usa last_seen_at."""
    if not isinstance(text, str):
        return None
    iso = re.search(r"\b(20\d{2})-(\d{2})-(\d{2})(?:[Tt ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?", text)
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

def extract_publication_month(url):
    """Retorna ano/mês de URLs editoriais; não inventa um dia."""
    path = urlsplit(url).path if isinstance(url, str) else ""
    match = re.search(r"/(20\d{2})/(0?[1-9]|1[0-2])(?:/|$)", path)
    if not match:
        return None
    return {"year": int(match.group(1)), "month": int(match.group(2))}

def _month_bounds(year, month):
    start = date(year, month, 1)
    end = date(year, month + 1, 1) - timedelta(days=1) if month < 12 else date(year, 12, 31)
    return start, end

def _official_state_host(host):
    labels = (host or "").lower().split(".")
    if len(labels) >= 3 and labels[-1] == "br" and labels[-2] == "gov":
        candidate = labels[-3].upper()
        if candidate in UF_NAMES:
            return candidate
    for label in labels[:-2]:
        if label.upper() in UF_NAMES and label.lower() not in ("gov", "www"):
            return label.upper()
    return None

def _is_host_or_subdomain(host, domain):
    return host == domain or host.endswith("." + domain)

def _is_job_listing_path(host, path):
    """Reconhece rotas conhecidas de busca/listagem, sem bloquear páginas de vaga."""
    host = (host or "").lower()
    path = (path or "").lower()
    if not path or path == "/":
        return False
    if _is_host_or_subdomain(host, "indeed.com"):
        # Páginas /q-* do Indeed são pesquisas agregadas, não vagas individuais.
        return path.startswith(("/q-", "/jobs"))
    if _is_host_or_subdomain(host, "bne.com.br"):
        return path.startswith(("/vagas-de-emprego", "/vagas/", "/busca"))
    if _is_host_or_subdomain(host, "infojobs.com.br"):
        return path.startswith(("/vagas-de-", "/ofertas-de-trabalho", "/empregos/"))
    if _is_host_or_subdomain(host, "empregos.com.br"):
        return path.startswith(("/vagas/", "/busca", "/empregos/"))
    if any(_is_host_or_subdomain(host, domain) for domain in NATIONAL_JOB_PLATFORMS):
        return path.startswith(("/search", "/jobs", "/empregos", "/vagas"))
    return False


def _looks_like_statewide_sine_news(text):
    normalized = plain(text)
    has_sine = bool(re.search(r"\b(?:sines?|sistema nacional de emprego|agencias? do sine)\b", normalized))
    # Aceita volumes como "315 vagas" e "8,7 mil oportunidades".
    has_volume = bool(re.search(
        r"\b\d{1,3}(?:[.,]\d+)?\s*(?:mil\s+)?(?:vagas|oportunidades|empregos)\b",
        normalized,
    ))
    has_state = _text_state(normalized) is not None
    has_news_verb = any(term in normalized for term in (
        "contratam", "abrem", "oferecem", "disponibilizam", "tem", "ofertam",
    ))
    return has_sine and has_volume and has_state and has_news_verb


def _looks_like_generic_employment_guide(text):
    """Detecta páginas explicativas sobre o SINE, não anúncios de vagas."""
    normalized = plain(text)
    strong_phrases = (
        "como se cadastrar e conseguir emprego",
        "guia de enderecos e telefones",
        "dicas para conseguir emprego",
        "como funciona o sine",
        "o que e o sine",
    )
    if any(phrase in normalized for phrase in strong_phrases):
        return True

    guide_signals = (
        "resumo rapido",
        "o que e o sine",
        "enderecos e telefones",
        "como se cadastrar",
        "como conseguir emprego",
    )
    return sum(signal in normalized for signal in guide_signals) >= 2


def classify_type(title, url, snippet):
    text = plain(f"{title} {snippet}")
    host = (urlsplit(url).hostname or "").lower()
    path = (urlsplit(url).path or "").lower()

    # Uma página de grupo continua sendo grupo, não uma publicação individual.
    if (
        host.endswith("facebook.com")
        and "/groups/" in path
        and not _is_social_permalink(host, path, url)
    ):
        return "job_group"

    if host == "hpg.com.br" or host.endswith(".hpg.com.br"):
        return "generic_page"

    # Guias de cadastro/endereços podem citar vagas e datas de inscrição,
    # mas não são anúncios individuais nem listas oficiais verificáveis.
    if _looks_like_generic_employment_guide(text):
        return "generic_page"

    # Identifica redes sociais antes das regras genéricas de notícias.
    # Isso evita classificar publicações individuais como notícias estaduais.
    if _is_social_host(host):
        is_group = (
            host.endswith("facebook.com")
            and "/groups/" in path
        )
        if is_group and not _is_social_permalink(host, path, url):
            return "job_group"

        if not _is_social_permalink(host, path, url):
            return "social_profile"

        return (
            "individual_vacancy"
            if _has_individual_vacancy_signals(text)
            else "social_post"
        )

    if _looks_like_statewide_sine_news(text):
        return "news"

    if _is_job_listing_path(host, path):
        return "job_listing"

    news_cues = (
        "noticia", "reportagem", "jornal", "saiba como", "segundo a",
        "mil vagas", "mil oportunidades", "mais de ",
        "materia publicada", "nesta sexta", "nesta terca",
        "para esta terca", "nesta segunda", "nesta quarta",
        "nesta quinta", "neste sabado", "neste domingo",
        "na proxima semana", "disponiveis nas agencias",
    )
    if any(cue in text for cue in news_cues):
        return "news"

    if host == "gov.br" or host.endswith(".gov.br") or _official_state_host(host):
        return "institutional_portal"

    if any(x in text for x in (
        "secretaria de desenvolvimento profissional e empreendedorismo",
        "secretaria estadual do trabalho",
        "fundacao gaucha do trabalho",
        "fundação gaúcha do trabalho",
        "agencia fgtas/sine",
    )):
        return "institutional_portal"

    if any(x in text for x in (
        "agencia de emprego",
        "consultoria de recrutamento",
        "headhunter",
    )):
        return "agency"

    if any(x in text for x in (
        "contratando",
        "envie seu curriculo",
        "vaga para",
        "vagas abertas",
        "requisitos",
        "candidatar",
    )):
        return "individual_vacancy"

    return "generic_page"
    

def _text_state(text):
    """Identifica UF explicitamente apresentada como escopo da notícia/fonte."""
    normalized = plain(text)
    for uf, name in UF_NAMES.items():
        name_pattern = re.escape(name)
        if re.search(
            rf"\b(?:todo o estado de|em todo o estado de|estado de|"
            rf"agencias do sine do|agencias de trabalho de todo o estado de|"
            rf"no|na|do|da|de|em|para)\s+{name_pattern}\b",
            normalized,
        ):
            return uf
        if re.search(rf"\b(?:no|na|do|da|de|em|para)\s+{uf.lower()}\b", normalized):
            return uf
    return None

def geographic_scope(title, url, snippet, kind):
    """Escopo da fonte: national, state, local_or_mixed ou unknown."""
    host = (urlsplit(url).hostname or "").lower()
    text = plain(f"{title} {snippet}")
    if host == "gov.br" or (host.endswith(".gov.br") and not _official_state_host(host)):
        return "national"
    if _official_state_host(host) or _text_state(text):
        return "state"
    if any(_is_host_or_subdomain(host, domain) for domain in NATIONAL_JOB_PLATFORMS):
        return "national"
    if any(x in text for x in (
        "sistema nacional de emprego", "em todo o pais", "todo o territorio nacional",
        "vagas no seu municipio", "rede nacional",
    )):
        return "national"
    if kind in ("job_group", "individual_vacancy") or any(
        x in text for x in ("caxias do sul", "recife", "sao paulo", "piracicaba", "mogi guacu")
    ):
        return "local_or_mixed"
    return "unknown"

def _explicit_other_ufs(text, target_state):
    found = set()
    patterns = (
        rf"\b[\wÀ-ÿ][\wÀ-ÿ .'-]{{1,55}}?\s*(?:/|,|-)\s*({UF_PATTERN})\b",
        rf"\b(?:local|endereco|endereço|📍)\s*[:\-]?\s*[\wÀ-ÿ][\wÀ-ÿ .'-]{{1,55}}?\s+({UF_PATTERN})\b",
    )
    for pattern in patterns:
        for match in re.finditer(pattern, text, re.I):
            uf = match.group(1).upper()
            if uf != target_state.upper():
                found.add(uf)
    normalized = plain(text)
    for uf, name in UF_NAMES.items():
        if uf != target_state.upper() and re.search(rf"\b(?:em|no estado de|para|na cidade de)\s+{re.escape(name)}\b", normalized):
            found.add(uf)
    return found

def location_signal(text, municipality_name, target_state, *, kind="generic_page",
                    geographic_scope_value="unknown", source_state=None):
    """Avalia município e UF sem tratar uma simples menção à UF como localidade.

    "consistent" exige o nome do município pesquisado. Uma coincidência apenas
    de estado vira "state_scope_only" e fica fora da extração municipal.
    """
    normalized = plain(text)
    city = plain(municipality_name)
    state = target_state.upper()
    has_target_city = bool(city and re.search(rf"\b{re.escape(city)}\b", normalized))
    has_target_state = bool(
        re.search(
            rf"\b(?:estado de )?{re.escape(plain(UF_NAMES.get(state, state)))}\b",
            normalized,
        )
        or re.search(rf"(?:[,/ -]){re.escape(state)}\b", text, re.I)
    )

    # Grupos são classificados pelo nome do grupo, não por postagens de membros.
    if kind == "job_group":
        if has_target_city:
            return "consistent"
        if has_target_state:
            return "state_scope_only"
        other_ufs = _explicit_other_ufs(text, state)
        return "mismatch" if other_ufs else "not_confirmed"

    if geographic_scope_value == "national":
        return "consistent" if has_target_city and kind != "generic_page" else "not_confirmed"

    if geographic_scope_value == "state" and source_state:
        if source_state.upper() != state:
            return "mismatch"
        return "consistent" if has_target_city else "state_scope_only"

    other_ufs = _explicit_other_ufs(text, state)
    if has_target_city:
        if kind == "individual_vacancy" and not has_target_state and not other_ufs:
            return "city_without_state"
        return "mixed" if other_ufs else "consistent"
    if other_ufs:
        return "mismatch"
    if has_target_state:
        return "state_scope_only"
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
    scope = geographic_scope(title, url, snippet, kind)
    host = (urlsplit(url).hostname or "").lower()
    source_state = _official_state_host(host) or _text_state(text)
    location_text = title if kind == "job_group" else text
    location = location_signal(location_text, municipality_name, state, kind=kind,
                               geographic_scope_value=scope, source_state=source_state)
    published = extract_publication_date(text)
    month_hint = extract_publication_month(url) if published is None else None
    reference = today or date.today()
    if published is not None:
        if published > reference + timedelta(days=1):
            date_status = "invalid_future"
        elif published < reference - timedelta(days=stale_after_days):
            date_status = "stale"
        else:
            date_status = "recent"
    elif month_hint:
        month_start, month_end = _month_bounds(month_hint["year"], month_hint["month"])
        cutoff = reference - timedelta(days=stale_after_days)
        if month_end < cutoff:
            date_status = "stale"
        elif month_start > reference + timedelta(days=1):
            date_status = "invalid_future"
        else:
            date_status = "unknown"
    else:
        date_status = "unknown"
    flags = []
    if location == "mismatch":
        flags.append("possible_wrong_location")
    elif location == "mixed":
        flags.append("multiple_locations_detected")
    elif location == "not_confirmed":
        flags.append("location_not_confirmed")
    elif location == "state_scope_only":
        flags.append("only_state_confirmed_municipality_not_confirmed")
    elif location == "city_without_state":
        flags.append("municipality_name_found_state_not_confirmed")
    if kind == "job_group" and _has_individual_vacancy_signals(text):
        flags.append("group_may_contain_individual_vacancy_posts")
    if date_status == "stale":
        flags.append("date_older_than_threshold")
    elif date_status == "unknown":
        flags.append("publication_date_not_found")
    elif date_status == "invalid_future":
        flags.append("publication_date_in_future")
    if month_hint:
        flags.append("publication_month_found_day_unknown")
    if scope == "national":
        flags.append("source_scope_national")
    elif scope == "state":
        flags.append("source_scope_state")
    if kind != "individual_vacancy":
        flags.append(f"result_type_{kind}")
    return {
        "result_type": kind,
        "geographic_scope": scope,
        "location_status": location,
        "publication_date": published.isoformat() if published else None,
        "publication_date_precision": "day" if published else ("month" if month_hint else None),
        "publication_month": month_hint,
        "date_status": date_status,
        "flags": flags,
        "decision": "review",
        "note": "Sinal auxiliar; exige verificação da página original e revisão humana.",
    }


SOCIAL_HOSTS = (
    "facebook.com",
    "fb.com",
    "instagram.com",
    "threads.net",
    "tiktok.com",
    "linkedin.com",
    "x.com",
    "twitter.com",
    "youtube.com",
    "youtu.be",
    "pinterest.com",
    "telegram.me",
    "t.me",
    "whatsapp.com",
    "wa.me",
)


def _is_social_host(host):
    host = (host or "").lower().rstrip(".")
    return any(host == domain or host.endswith("." + domain) for domain in SOCIAL_HOSTS)


def _is_social_permalink(host, path, url=""):
    """Aceita URLs de publicações individuais, não perfis ou grupos."""
    host = (host or "").lower().rstrip(".")
    path = (path or "").lower()

    if host.endswith("facebook.com"):
        return bool(re.search(
            r"/(?:posts|videos|reel|permalink)/", path
        )) or (
            path.rstrip("/") == "/watch"
            and bool(re.search(r"(?:\?|&)v=", url))
        )

    if host.endswith("instagram.com"):
        return bool(re.match(r"/(?:p|reel|tv)/[^/]+", path))

    if host.endswith("linkedin.com"):
        return "/posts/" in path or "/feed/update/" in path

    if host.endswith("tiktok.com"):
        return bool(re.search(r"/video/\d+", path))

    if host.endswith(("x.com", "twitter.com")):
        return bool(re.search(r"/status/\d+", path))

    if host.endswith(("youtube.com", "youtu.be")):
        return path.startswith(("/watch", "/shorts/", "/live/")) or host == "youtu.be"

    if host.endswith("threads.net"):
        return bool(re.search(r"/post/[^/]+", path))

    if host.endswith(("t.me", "telegram.me")):
        return bool(re.search(r"/\d+$", path))

    return False


def _has_individual_vacancy_signals(text):
    """Exige sinais de vaga e de candidatura ou condições."""
    normalized = plain(text)

    vacancy = any(term in normalized for term in (
        "vaga",
        "vagas",
        "estamos contratando",
        "contratando",
        "oportunidade aberta",
        "oportunidades abertas",
        "processo seletivo",
    ))

    application = any(term in normalized for term in (
        "envie seu curriculo",
        "enviar curriculo",
        "encaminhe o curriculo",
        "candidatar",
        "candidate-se",
        "curriculo para",
        "whatsapp",
        "e-mail",
        "email",
        "requisitos",
        "salario",
        "beneficios",
        "experiencia",
        "inscricoes ate",
        "contratando",
        "contrata",
        "admissao",
        "admissão",
    ))

    return vacancy and application
    


def result_matches_municipality(result, municipality_name, state):
    """Confirma vaga individual com município e UF explícitos."""
    if not isinstance(municipality_name, str) or not municipality_name.strip():
        return False
    if not isinstance(state, str) or not re.fullmatch(r"[A-Za-z]{2}", state.strip()):
        return False

    if isinstance(result, dict):
        payload = dict(result)
    else:
        payload = {
            key: getattr(result, key, None)
            for key in ("title", "url", "snippet", "content", "description")
        }

    city = plain(municipality_name.strip())
    uf = state.strip().upper()
    text = " ".join(
        str(payload.get(key) or "")
        for key in ("title", "snippet", "content", "description")
    )
    normalized = plain(text)

    # A cidade precisa aparecer no próprio resultado.
    has_city = bool(re.search(rf"\b{re.escape(city)}\b", normalized))

    # A UF precisa aparecer como sigla ou nome completo do estado.
    has_uf = bool(re.search(rf"\b{uf}\b", text, re.I))
    state_name = plain(UF_NAMES.get(uf, uf))
    if state_name != city:
        has_uf = has_uf or bool(
            re.search(rf"\b{re.escape(state_name)}\b", normalized)
        )

    if not has_city or not has_uf:
        return False

    assessment = assess_discovery(
        payload,
        municipality_name=municipality_name.strip(),
        state=uf,
    )

    return (
        assessment.get("result_type") == "individual_vacancy"
        and assessment.get("location_status") == "consistent"
        and assessment.get("geographic_scope") not in {"state", "national"}
    )

def assess_extraction_eligibility(
    discovery,
    *,
    today=None,
    stale_after_days=45,
):
    """Decide se uma descoberta pode entrar na leitura automática de página.

    A regra é deliberadamente conservadora: somente páginas HTTPS classificadas
    como vaga individual podem entrar. Grupos/redes sociais, notícias, portais,
    agências e páginas genéricas ficam fora. Sinais de localidade incompatível,
    conteúdo misto, data vencida ou data futura também bloqueiam a extração.
    Localidade/data não confirmadas não bloqueiam: a página original pode
    trazer esses dados, que continuarão sem verificação até a triagem humana.
    """
    from urllib.parse import urlsplit

    if not isinstance(discovery, dict):
        return {
            "eligible": False,
            "reasons": ["registro de descoberta inválido"],
            "assessment": None,
        }

    category = discovery.get("category")
    if isinstance(category, str) and category.strip().lower().startswith("unverified:"):
        return {
            "eligible": False,
            "reasons": ["localidade da descoberta não foi confirmada na pesquisa municipal"],
            "assessment": None,
        }
    if isinstance(category, str) and category.strip().lower().startswith("social:"):
        return {
            "eligible": False,
            "reasons": ["descoberta de rede social fica em revisão separada"],
            "assessment": None,
        }

    result = discovery.get("result")
    if not isinstance(result, dict):
        result = {}
    url = result.get("url")
    if not isinstance(url, str) or not url.strip():
        url = discovery.get("normalized_url")
    if not isinstance(url, str) or not url.strip():
        return {
            "eligible": False,
            "reasons": ["URL original ausente"],
            "assessment": None,
        }

    try:
        parsed = urlsplit(url.strip())
        host = parsed.hostname or ""
    except ValueError:
        return {
            "eligible": False,
            "reasons": ["URL original inválida"],
            "assessment": None,
        }

    if parsed.scheme.lower() != "https" or not host or parsed.username or parsed.password:
        return {
            "eligible": False,
            "reasons": ["a extração automática exige URL HTTPS pública sem credenciais"],
            "assessment": None,
        }
    if _is_social_host(host):
        return {
            "eligible": False,
            "reasons": ["páginas de redes sociais não entram na leitura automática"],
            "assessment": None,
        }

    municipality_name = discovery.get("municipality_name")
    state = discovery.get("state")
    if not isinstance(municipality_name, str) or not municipality_name.strip():
        return {
            "eligible": False,
            "reasons": ["município da pesquisa ausente"],
            "assessment": None,
        }
    if not isinstance(state, str) or not re.fullmatch(r"[A-Za-z]{2}", state):
        return {
            "eligible": False,
            "reasons": ["UF da pesquisa inválida"],
            "assessment": None,
        }

    # A URL persistida é a identidade canônica. Mantemos result.url se houver
    # um endereço explícito do provedor; o fallback cobre resultados antigos.
    result_for_assessment = dict(result)
    result_for_assessment["url"] = url.strip()
    assessment = assess_discovery(
        result_for_assessment,
        municipality_name=municipality_name,
        state=state,
        today=today,
        stale_after_days=stale_after_days,
    )
    reasons = []
    if assessment["result_type"] != "individual_vacancy":
        reasons.append(f"tipo de resultado não é vaga individual: {assessment['result_type']}")
    if assessment["location_status"] in {"mismatch", "mixed", "state_scope_only"}:
        reasons.append(
            "localidade incompatível, estadual ou ambígua: "
            f"{assessment['location_status']}"
        )
    if assessment["date_status"] in {"stale", "invalid_future"}:
        reasons.append(f"data antiga ou futura: {assessment['date_status']}")

    return {
        "eligible": not reasons,
        "reasons": reasons,
        "assessment": assessment,
    }
