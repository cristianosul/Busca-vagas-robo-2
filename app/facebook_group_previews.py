"""Leitura conservadora de posts individuais exibidos em prévias de grupos.

O mecanismo de busca pode retornar uma página pública de grupo do Facebook
com vários posts resumidos no snippet. Este módulo separa somente os blocos
que possuem autor e data explícitos. A prévia não é tratada como permalink:
ela serve apenas para revisão manual, sem confirmação ou publicação automática.
"""

from dataclasses import dataclass
from datetime import date, timedelta
import re

from app.discovery_quality import (
    extract_publication_date,
    location_signal,
    plain,
)


_POST_HEADER_RE = re.compile(
    r"(?m)^###\s+(?P<author>[^\r\n·•]{1,160}?)\s*[·•]\s*"
    r"(?P<published>20\d{2}-\d{2}-\d{2}"
    r"(?:T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)?)\s*$"
)

_POST_METADATA_RE = re.compile(
    r"^-\s*(?:author|posted|group|privacy|member count|links?|"
    r"reactions?|comment count|shares?|type|tagged|mentions?|likes?)\s*:",
    re.IGNORECASE,
)

_IMAGE_PLACEHOLDER_RE = re.compile(r"\[Image:[^\]]*\]", re.IGNORECASE)

_VACANCY_TERMS = (
    "vaga",
    "vagas",
    "estamos contratando",
    "contratando",
    "contrata",
    "oportunidade",
    "oportunidades",
    "processo seletivo",
    "recrutando",
    "selecao",
    "selecionando",
)

_APPLICATION_TERMS = (
    "curriculo",
    "whatsapp",
    "e-mail",
    "email",
    "cadastre",
    "candidate-se",
    "candidatar",
    "envie",
    "encaminhe",
    "entrevista",
    "comparecer",
    "requisitos",
    "salario",
    "beneficios",
    "turno",
    "horario",
    "inscricoes",
    "telefone",
)


@dataclass(frozen=True)
class FacebookGroupPostPreview:
    """Um post resumido dentro de uma página de grupo; não contém permalink."""

    author: str
    published_at: str
    text: str


def _field(result, name, default=""):
    if isinstance(result, dict):
        return result.get(name, default)
    return getattr(result, name, default)


def _clean_post_body(value):
    lines = []

    for line in value.splitlines():
        stripped = line.strip()

        # Os metadados abaixo costumam ser acrescentados pelo indexador ao
        # final de cada página/post. Eles não fazem parte do texto da vaga.
        if _POST_METADATA_RE.match(stripped):
            break

        cleaned = _IMAGE_PLACEHOLDER_RE.sub(" ", line)
        cleaned = cleaned.replace("[...]", " ")
        cleaned = cleaned.replace("…", " ")
        if cleaned.strip():
            lines.append(cleaned.strip())

    return re.sub(r"\s+", " ", " ".join(lines)).strip()


def extract_facebook_group_post_previews(group_result):
    """Separa posts com autor/data explícitos do snippet de um grupo público.

    Não cria URLs. Cada item retornado continua associado à URL da página de
    grupo de origem, que deve ser exibida como tal e não como permalink.
    """
    snippet = _field(group_result, "snippet")
    if not isinstance(snippet, str) or not snippet.strip():
        return ()

    headers = list(_POST_HEADER_RE.finditer(snippet))
    if not headers:
        return ()

    previews = []

    for index, header in enumerate(headers):
        body_start = header.end()
        body_end = (
            headers[index + 1].start()
            if index + 1 < len(headers)
            else len(snippet)
        )
        body = _clean_post_body(snippet[body_start:body_end])

        if not body:
            continue

        published = extract_publication_date(header.group("published"))
        if published is None:
            continue

        previews.append(
            FacebookGroupPostPreview(
                author=header.group("author").strip(),
                published_at=header.group("published").strip(),
                text=body,
            )
        )

    return tuple(previews)


def _has_vacancy_and_application_signals(text):
    """Exige ao menos um sinal de vaga e um sinal de candidatura/condições."""
    normalized = plain(text)
    has_vacancy = any(term in normalized for term in _VACANCY_TERMS)
    has_application = any(term in normalized for term in _APPLICATION_TERMS)
    return has_vacancy and has_application


def _date_status(published, reference, stale_after_days):
    if published is None:
        return "unknown"
    if published > reference + timedelta(days=1):
        return "invalid_future"
    if published < reference - timedelta(days=stale_after_days):
        return "stale"
    return "recent"


def assess_facebook_group_post_preview(
    preview,
    *,
    municipality_name,
    state,
    today=None,
    stale_after_days=14,
):
    """Avalia um post isolado sem fingir que existe permalink individual.

    A avaliação pode apontar um candidato para revisão, mas nunca retorna
    confirmação estrita: a prévia ainda precisa ser conferida na página
    original e associada a um link individual verificável.
    """
    if not isinstance(preview, FacebookGroupPostPreview):
        raise ValueError("Prévia individual inválida.")
    if not isinstance(municipality_name, str) or not municipality_name.strip():
        raise ValueError("município obrigatório")
    if not isinstance(state, str) or not re.fullmatch(r"[A-Za-z]{2}", state):
        raise ValueError("UF inválida")
    if (
        isinstance(stale_after_days, bool)
        or not isinstance(stale_after_days, int)
        or stale_after_days < 1
    ):
        raise ValueError("stale_after_days deve ser inteiro positivo")

    text = preview.text
    vacancy_signals = _has_vacancy_and_application_signals(text)

    # Avalia a localidade usando somente o texto deste post, nunca o título
    # ou o nome do grupo. Assim a cidade do grupo não contamina outros posts.
    location = location_signal(
        text,
        municipality_name,
        state,
        kind="individual_vacancy" if vacancy_signals else "social_post",
        geographic_scope_value="local_or_mixed",
        source_state=None,
    )

    published = extract_publication_date(preview.published_at)
    reference = today or date.today()
    date_status = _date_status(published, reference, stale_after_days)

    if not vacancy_signals:
        classification = "not_vacancy"
    elif location != "consistent":
        classification = "location_unconfirmed"
    elif date_status == "recent":
        classification = "possible_recent_needs_permalink"
    elif date_status == "unknown":
        classification = "possible_date_unknown_needs_permalink"
    elif date_status == "stale":
        classification = "stale"
    else:
        classification = "invalid_future"

    flags = []
    if not vacancy_signals:
        flags.append("individual_vacancy_signals_not_found")
    if location != "consistent":
        flags.append(f"location_{location}")
    if date_status == "unknown":
        flags.append("publication_date_not_found")
    elif date_status == "stale":
        flags.append("date_older_than_threshold")
    elif date_status == "invalid_future":
        flags.append("publication_date_in_future")

    candidate_for_manual_review = (
        vacancy_signals
        and location == "consistent"
        and date_status in {"recent", "unknown"}
    )

    return {
        "result_type": "group_post_preview",
        "vacancy_signals": vacancy_signals,
        "location_status": location,
        "publication_date": published.isoformat() if published else None,
        "date_status": date_status,
        "stale_after_days": stale_after_days,
        "classification": classification,
        "candidate_for_manual_review": candidate_for_manual_review,
        "strictly_confirmed": False,
        "individual_permalink_available": False,
        "flags": flags,
        "note": (
            "Prévia individual extraída do snippet de um grupo público. "
            "Não há permalink individual verificável; exige conferência "
            "manual na página original."
        ),
    }
