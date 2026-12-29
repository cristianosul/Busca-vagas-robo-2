"""Validação conservadora de locais de trabalho do SineBahia pelo catálogo IBGE.

Compatibilidade: status legado continua sendo confirmado/ambiguo/nao_identificado.
Novidade: um prefixo municipal único é exposto separadamente como candidato,
com município e código IBGE, sem confirmar nem alterar a vaga.
Este módulo não grava dados nem acessa banco/rede.
"""
from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path
from typing import Any


def _fold(value: Any) -> str:
    raw = unicodedata.normalize("NFKD", str(value or "").casefold())
    plain = "".join(ch for ch in raw if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", plain).strip()


def load_ibge_catalog(path: str | Path) -> list[dict[str, str]]:
    """Carrega o catálogo municipal e valida seu formato mínimo."""
    source = Path(path)
    payload = json.loads(source.read_text(encoding="utf-8"))
    municipalities = payload.get("municipios")
    if not isinstance(municipalities, list) or not municipalities:
        raise ValueError("Catálogo IBGE sem lista de municípios.")
    output: list[dict[str, str]] = []
    for item in municipalities:
        if not isinstance(item, dict):
            continue
        name, code, uf = item.get("municipio"), item.get("codigo_ibge"), item.get("uf")
        if isinstance(name, str) and isinstance(code, str) and isinstance(uf, str):
            if re.fullmatch(r"\d{7}", code):
                output.append({"municipio": name, "codigo_ibge": code, "uf": uf})
    if not output:
        raise ValueError("Catálogo IBGE não contém registros válidos.")
    declared_total = payload.get("total_municipios")
    if isinstance(declared_total, int) and declared_total != len(output):
        raise ValueError("Quantidade de municípios não confere com o total declarado no catálogo IBGE.")
    return output


def _extract_place(evidence: str) -> str:
    value = str(evidence or "").strip()
    value = re.sub(r"^\s*trabalhar\s+em\s+", "", value, flags=re.IGNORECASE)
    return value.strip(" \t\r\n.,;:-")


def _result(
    *, status: str, uf: str, evidence_items: list[str],
    municipio: str | None = None, codigo_ibge: str | None = None,
    candidatos: list[dict[str, str]] | None = None, motivo: str,
    candidate_status: str = "none", candidate: dict[str, str] | None = None,
) -> dict[str, Any]:
    candidate = candidate or {}
    return {
        "status": status,
        "municipio": municipio,
        "codigo_ibge": codigo_ibge,
        "uf": uf,
        "candidatos": candidatos or [],
        "evidencias": evidence_items,
        "motivo": motivo,
        # Campos aditivos; não substituem o status legado.
        "candidate_status": candidate_status,
        "candidate_municipio": candidate.get("municipio"),
        "candidate_codigo_ibge": candidate.get("codigo_ibge"),
        "candidate_uf": candidate.get("uf"),
    }


def validate_workplace_evidence(
    evidence: str | list[str] | tuple[str, ...],
    catalog: list[dict[str, str]],
    *,
    expected_uf: str = "Bahia",
) -> dict[str, Any]:
    """Retorna confirmação exata ou ambiguidade; prefixos nunca confirmam município."""
    if isinstance(evidence, str):
        evidence_items = [part.strip() for part in evidence.split("|") if part.strip()]
    else:
        evidence_items = [str(item) for item in (evidence or ()) if str(item).strip()]

    uf_rows = [row for row in catalog if _fold(row.get("uf")) == _fold(expected_uf)]
    normalized_catalog: dict[str, list[dict[str, str]]] = {}
    for row in uf_rows:
        normalized_catalog.setdefault(_fold(row["municipio"]), []).append(row)

    exact_matches: dict[str, dict[str, str]] = {}
    partial_candidates: dict[str, dict[str, str]] = {}
    prefix_candidates: dict[str, dict[str, str]] = {}
    unresolved_texts: list[str] = []

    for raw in evidence_items:
        place = _extract_place(raw)
        folded = _fold(place)
        if not folded:
            continue
        exact = normalized_catalog.get(folded, [])
        if len(exact) == 1:
            row = exact[0]
            exact_matches[row["codigo_ibge"]] = row
            continue
        if len(exact) > 1:
            for row in exact:
                partial_candidates[row["codigo_ibge"]] = row
            unresolved_texts.append(place)
            continue

        # Prefixo é apenas pista. O candidato nunca preenche municipio/codigo confirmados.
        prefix = [
            row for row in uf_rows
            if len(folded) >= 4 and _fold(row["municipio"]).startswith(folded)
        ]
        for row in prefix:
            partial_candidates[row["codigo_ibge"]] = row
            prefix_candidates[row["codigo_ibge"]] = row
        unresolved_texts.append(place)

    if len(exact_matches) == 1 and not partial_candidates and not unresolved_texts:
        row = next(iter(exact_matches.values()))
        return _result(
            status="confirmado", municipio=row["municipio"], codigo_ibge=row["codigo_ibge"],
            uf=row["uf"], evidence_items=evidence_items, candidate_status="confirmed",
            motivo="Nome exato encontrado no catálogo IBGE.",
        )

    if len(exact_matches) > 1:
        for row in exact_matches.values():
            partial_candidates[row["codigo_ibge"]] = row

    # Candidato único somente quando há uma única evidência abreviada e um único
    # prefixo correspondente, sem outro município exato no mesmo texto.
    unique_prefix_candidate = None
    if (
        not exact_matches
        and len(unresolved_texts) == 1
        and len(prefix_candidates) == 1
        and len(partial_candidates) == 1
    ):
        unique_prefix_candidate = next(iter(prefix_candidates.values()))

    if partial_candidates or unresolved_texts:
        if unique_prefix_candidate:
            reason = (
                "Texto abreviado; candidato único no catálogo IBGE: "
                f"{unique_prefix_candidate['municipio']} "
                f"(IBGE {unique_prefix_candidate['codigo_ibge']}). "
                "Candidato não confirmado: exige evidência explícita na fonte."
            )
            candidate_status = "candidate"
        else:
            reason = "Texto incompleto, abreviado ou não corresponde a um único nome municipal exato."
            candidate_status = "ambiguous"
        return _result(
            status="ambiguo", uf=expected_uf, evidence_items=evidence_items,
            candidatos=sorted(partial_candidates.values(), key=lambda item: item["municipio"]),
            motivo=reason, candidate_status=candidate_status,
            candidate=unique_prefix_candidate,
        )

    return _result(
        status="nao_identificado", uf=expected_uf, evidence_items=evidence_items,
        motivo="Nenhuma evidência textual de local de trabalho.",
    )


def validate_record_workplace(
    record: dict[str, Any], catalog: list[dict[str, str]], *, expected_uf: str = "Bahia"
) -> dict[str, Any]:
    """Enriquece uma cópia do registro; preserva seção, local original e status."""
    result = dict(record)
    validation = validate_workplace_evidence(
        record.get("workplace_evidence", ""), catalog, expected_uf=expected_uf
    )
    result.update({
        "workplace_ibge_status": validation["status"],
        "workplace_municipality": validation["municipio"],
        "workplace_ibge_code": validation["codigo_ibge"],
        "workplace_ibge_candidates": " | ".join(
            item["municipio"] for item in validation["candidatos"]
        ),
        "workplace_ibge_reason": validation["motivo"],
        "workplace_ibge_candidate_status": validation["candidate_status"],
        "workplace_ibge_candidate_municipality": validation["candidate_municipio"],
        "workplace_ibge_candidate_code": validation["candidate_codigo_ibge"],
    })
    return result


def summarize_workplace_validation(rows: list[dict[str, Any]]) -> dict[str, int]:
    counts = {"confirmado": 0, "ambiguo": 0, "nao_identificado": 0}
    for row in rows:
        status = row.get("workplace_ibge_status", "nao_identificado")
        counts[status if status in counts else "nao_identificado"] += 1
    return counts
