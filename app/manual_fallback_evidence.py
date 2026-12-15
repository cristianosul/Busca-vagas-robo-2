"""Valida evidência pública recebida manualmente do Robô 1 (sem acoplamento).

Somente lê um manifesto, a referência IBGE local e um PDF local. Não acessa
rede, banco, filas ou APIs. Todos os registros extraídos permanecem em revisão.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import unicodedata
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from app.pilot_pdf_panel import (
    MAX_PDF_BYTES,
    assess_panel_reference_date,
    extract_panel_vacancy_records,
    extract_pdf_text,
    extract_panel_reference_date,
)

MAX_MANIFEST_BYTES = 32_000
REQUIRED_FIELDS = {
    "schema_version", "source_robot", "destination_robot", "municipality",
    "state", "ibge_code", "original_source_url", "retrieved_at",
    "retrieval_path", "retrieval_status", "file_name", "content_type",
    "file_size_bytes", "sha256",
}
ALLOWED_FIELDS = REQUIRED_FIELDS | {"notes", "source_page_url", "source_publication_date"}

# Código de UF utilizado pelo IBGE. A referência municipal versionada no
# repositório contém codigo_uf; este mapa conecta o código à sigla do manifesto.
STATE_IBGE_CODES = {
    "RO": "11", "AC": "12", "AM": "13", "RR": "14", "PA": "15",
    "AP": "16", "TO": "17", "MA": "21", "PI": "22", "CE": "23",
    "RN": "24", "PB": "25", "PE": "26", "AL": "27", "SE": "28",
    "BA": "29", "MG": "31", "ES": "32", "RJ": "33", "SP": "35",
    "PR": "41", "SC": "42", "RS": "43", "MS": "50", "MT": "51",
    "GO": "52", "DF": "53",
}

# O manifesto registra o caminho realmente usado pelo operador.
# Não significa que o Robô 2 tenha comprovado retroativamente o IP de origem.
ALLOWED_RETRIEVAL_PATHS = {
    "tailscale_exit_node_br",
    "direct_brazilian_mobile_ip",
}


def _normalise_municipality(value: str) -> str:
    """Normaliza acentos, caixa e espaços para comparar com a referência IBGE."""
    value = unicodedata.normalize("NFKD", str(value or ""))
    value = "".join(char for char in value if not unicodedata.combining(char))
    return re.sub(r"\s+", " ", value).strip().casefold()


@lru_cache(maxsize=1)
def _ibge_municipality_index() -> dict[str, tuple[str, str]] | None:
    """Carrega código IBGE -> (nome normalizado, código da UF), sem rede.

    Retorna None quando a referência local está ausente ou inválida, permitindo
    distinguir uma falha de referência de um manifesto inconsistente.
    """
    path = Path(__file__).resolve().parents[1] / "data" / "ibge" / "municipios.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None

    rows = payload.get("municipios", []) if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        return None

    index: dict[str, tuple[str, str]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        code = row.get("codigo_ibge")
        name = row.get("municipio") or row.get("nome")
        uf_code = row.get("codigo_uf")
        if not isinstance(code, str) or not re.fullmatch(r"\d{7}", code):
            continue
        if not isinstance(name, str) or not name.strip():
            continue
        if isinstance(uf_code, int) and not isinstance(uf_code, bool):
            uf_code = str(uf_code).zfill(2)
        if not isinstance(uf_code, str) or not re.fullmatch(r"\d{2}", uf_code):
            continue
        index[code] = (_normalise_municipality(name), uf_code)

    return index or None


def _manifest_municipality_matches_ibge(municipality: str, state: str, ibge_code: str) -> bool | None:
    """Confere nome, sigla estadual e código contra a lista IBGE versionada.

    None significa que a referência local não pôde ser lida; False significa
    que o trio do manifesto não corresponde a um registro oficial.
    """
    index = _ibge_municipality_index()
    if index is None:
        return None
    expected_uf_code = STATE_IBGE_CODES.get(state)
    if expected_uf_code is None:
        return False
    registered = index.get(ibge_code)
    if registered is None:
        return False
    registered_name, registered_uf_code = registered
    return (
        registered_name == _normalise_municipality(municipality)
        and registered_uf_code == expected_uf_code
        and ibge_code[:2] == expected_uf_code
    )


def _official_https_url(value: str) -> bool:
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or "").lower().rstrip(".")
        return (
            parsed.scheme == "https" and not parsed.username and not parsed.password
            and parsed.port in (None, 443)
            and (host == "gov.br" or host.endswith(".gov.br"))
        )
    except (TypeError, ValueError):
        return False


def _fail(message: str) -> dict:
    return {"status": "rejected", "reason": message, "records": [], "persistence": "none"}


def validate_and_extract(manifest_path: Path, pdf_path: Path, *, today: date | None = None) -> dict:
    try:
        if manifest_path.stat().st_size > MAX_MANIFEST_BYTES:
            return _fail("manifest_too_large")
        raw = manifest_path.read_bytes()
        manifest = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return _fail("manifest_unreadable_or_invalid_json")

    if not isinstance(manifest, dict):
        return _fail("manifest_must_be_object")
    missing = sorted(REQUIRED_FIELDS - set(manifest))
    unknown = sorted(set(manifest) - ALLOWED_FIELDS)
    if missing:
        return _fail("missing_fields:" + ",".join(missing))
    if unknown:
        return _fail("unknown_fields:" + ",".join(unknown))
    if manifest.get("schema_version") != "1.0":
        return _fail("unsupported_schema_version")
    if manifest.get("source_robot") != "robo1" or manifest.get("destination_robot") != "robo2":
        return _fail("invalid_robot_direction")
    if manifest.get("retrieval_path") not in ALLOWED_RETRIEVAL_PATHS:
        return _fail("unsupported_retrieval_path")
    if manifest.get("retrieval_status") != "downloaded":
        return _fail("source_not_downloaded")
    if not isinstance(manifest.get("municipality"), str) or not manifest["municipality"].strip():
        return _fail("invalid_municipality")
    state = manifest.get("state")
    if not isinstance(state, str) or not re.fullmatch(r"[A-Z]{2}", state):
        return _fail("invalid_state")
    if not isinstance(manifest.get("ibge_code"), str) or not re.fullmatch(r"\d{7}", manifest["ibge_code"]):
        return _fail("invalid_ibge_code")

    municipality_match = _manifest_municipality_matches_ibge(
        manifest["municipality"], state, manifest["ibge_code"]
    )
    if municipality_match is None:
        return _fail("ibge_reference_unavailable")
    if not municipality_match:
        return _fail("municipality_state_ibge_code_mismatch")

    if not _official_https_url(manifest.get("original_source_url", "")):
        return _fail("original_source_must_be_official_https_gov_br")
    if "source_page_url" in manifest and not _official_https_url(manifest["source_page_url"]):
        return _fail("source_page_must_be_official_https_gov_br")
    source_publication_date = manifest.get("source_publication_date")
    if source_publication_date is not None:
        try:
            date.fromisoformat(source_publication_date)
        except (TypeError, ValueError):
            return _fail("invalid_source_publication_date")
    try:
        retrieved = datetime.fromisoformat(str(manifest["retrieved_at"]).replace("Z", "+00:00"))
        if retrieved.tzinfo is None:
            return _fail("retrieved_at_must_include_timezone")
    except (TypeError, ValueError):
        return _fail("invalid_retrieved_at")
    if manifest.get("content_type") != "application/pdf":
        return _fail("content_type_must_be_application_pdf")
    file_name = manifest.get("file_name")
    if (not isinstance(file_name, str) or not file_name.strip()
            or Path(file_name).name != file_name or "/" in file_name or "\\" in file_name):
        return _fail("invalid_file_name")
    if not isinstance(manifest.get("file_size_bytes"), int) or isinstance(manifest["file_size_bytes"], bool):
        return _fail("invalid_file_size")
    if not isinstance(manifest.get("sha256"), str) or not re.fullmatch(r"[a-fA-F0-9]{64}", manifest["sha256"]):
        return _fail("invalid_sha256")

    try:
        if pdf_path.stat().st_size > MAX_PDF_BYTES:
            return _fail("pdf_exceeds_size_limit")
        if pdf_path.stat().st_size != manifest["file_size_bytes"]:
            return _fail("file_size_mismatch")
        pdf = pdf_path.read_bytes()
    except OSError:
        return _fail("pdf_unreadable")
    if not pdf.startswith(b"%PDF-"):
        return _fail("file_is_not_pdf")
    if len(pdf) > MAX_PDF_BYTES:
        return _fail("pdf_exceeds_size_limit")
    if len(pdf) != manifest["file_size_bytes"]:
        return _fail("file_size_mismatch")
    digest = hashlib.sha256(pdf).hexdigest()
    if digest.casefold() != manifest["sha256"].casefold():
        return _fail("sha256_mismatch")
    if pdf_path.name != manifest["file_name"]:
        return _fail("file_name_mismatch")

    parsed = extract_pdf_text(pdf)
    text = parsed.get("text") or ""
    if not text.strip():
        return {
            "status": "unreadable_pdf", "reason": "no_searchable_text_or_unsupported_pdf",
            "parser": parsed.get("parser"), "pages_read": parsed.get("pages_read", 0),
            "records": [], "persistence": "none", "decision": "review",
        }
    panel_date = extract_panel_reference_date(text)
    date_status, date_age = assess_panel_reference_date(panel_date, today=today)
    records = extract_panel_vacancy_records(
        text,
        manifest["municipality"].strip(),
        state,
        manifest["original_source_url"],
        source_publication_date=source_publication_date,
    )
    for record in records:
        record["decision"] = "review"
        record.setdefault("flags", []).extend([
            "received_via_manual_robo1_handoff",
            "source_pdf_hash_verified",
            "not_an_individual_application_link",
        ])
    return {
        "status": "validated_read_only",
        "municipality": manifest["municipality"],
        "state": state,
        "ibge_code": manifest["ibge_code"],
        "original_source_url": manifest["original_source_url"],
        "retrieved_at": retrieved.isoformat(),
        "retrieval_path": manifest["retrieval_path"],
        "sha256": digest,
        "file_size_bytes": len(pdf),
        "parser": parsed.get("parser"),
        "pages_read": parsed.get("pages_read", 0),
        "panel_reference_date": panel_date,
        "panel_reference_date_status": date_status,
        "panel_reference_date_age_days": date_age,
        "records_count": len(records),
        "records": records,
        "decision": "review",
        "persistence": "none",
        "database_access": False,
        "queue_access": False,
        "candidate_creation": False,
        "publication": False,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--pdf", required=True, type=Path)
    parser.add_argument("--output", type=Path, help="Arquivo JSON local; sem gravação no banco.")
    args = parser.parse_args(argv)
    result = validate_and_extract(args.manifest, args.pdf)
    rendered = json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True)
    if args.output:
        args.output.write_text(rendered + "\n", encoding="utf-8")
    else:
        print(rendered)
    return 0 if result.get("status") == "validated_read_only" else 2


if __name__ == "__main__":
    raise SystemExit(main())
