"""Validação conservadora de locais de trabalho do SineBahia pelo catálogo IBGE.

Somente identifica municípios explicitamente citados na evidência textual.
Não altera municipality_name, workplace, status ou qualquer registro persistido.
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
    output = []
    for item in municipalities:
        if not isinstance(item, dict):
            continue
        name = item.get("municipio")
        code = item.get("codigo_ibge")
        uf = item.get("uf")
        if isinstance(name, str) and isinstance(code, str) and isinstance(uf, str):
            output.append({
                "municipio": name,
                "codigo_ibge": code,
                "uf": uf,
            })
    if not output:
        raise ValueError("Catálogo IBGE não contém registros válidos.")
    return output


def _extract_place(evidence: str) -> str:
    value = str(evidence or "").strip()
    value = re.sub(r"^\s*trabalhar\s+em\s+", "", value, flags=re.IGNORECASE)
    return value.strip(" \t\r\n.,;:-")


def validate_workplace_evidence(
    evidence: str | list[str] | tuple[str, ...],
    catalog: list[dict[str, str]],
    *,
    expected_uf: str = "Bahia",
) -> dict[str, Any]:
    """Retorna confirmado, ambiguo ou nao_identificado; nunca faz aproximação automática."""
    if isinstance(evidence, str):
        evidence_items = [evidence] if evidence.strip() else []
    else:
        evidence_items = [str(item) for item in (evidence or ()) if str(item).strip()]

    uf_rows = [row for row in catalog if _fold(row.get("uf")) == _fold(expected_uf)]
    normalized_catalog: dict[str, list[dict[str, str]]] = {}
    for row in uf_rows:
        normalized_catalog.setdefault(_fold(row["municipio"]), []).append(row)

    exact_matches: dict[str, dict[str, str]] = {}
    partial_candidates: dict[str, dict[str, str]] = {}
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
            continue

        # Somente sugere candidatos quando o texto é prefixo inequívoco de
        # um nome do catálogo. Não converte abreviações em município confirmado.
        prefix = [
            row for row in uf_rows
            if _fold(row["municipio"]).startswith(folded)
            and len(folded) >= 4
        ]
        for row in prefix:
            partial_candidates[row["codigo_ibge"]] = row
        unresolved_texts.append(place)

    if len(exact_matches) == 1 and not partial_candidates and not unresolved_texts:
        row = next(iter(exact_matches.values()))
        return {
            "status": "confirmado",
            "municipio": row["municipio"],
            "codigo_ibge": row["codigo_ibge"],
            "uf": row["uf"],
            "candidatos": [],
            "evidencias": evidence_items,
            "motivo": "Nome exato encontrado no catálogo IBGE.",
        }

    if len(exact_matches) > 1:
        for row in exact_matches.values():
            partial_candidates[row["codigo_ibge"]] = row
        return {
            "status": "ambiguo",
            "municipio": None,
            "codigo_ibge": None,
            "uf": expected_uf,
            "candidatos": sorted(
                partial_candidates.values(), key=lambda item: item["municipio"]
            ),
            "evidencias": evidence_items,
            "motivo": "A evidência cita mais de um município; não é possível escolher um local único.",
        }

    if exact_matches:
        for row in exact_matches.values():
            partial_candidates[row["codigo_ibge"]] = row

    if partial_candidates or unresolved_texts:
        return {
            "status": "ambiguo",
            "municipio": None,
            "codigo_ibge": None,
            "uf": expected_uf,
            "candidatos": sorted(
                partial_candidates.values(), key=lambda item: item["municipio"]
            ),
            "evidencias": evidence_items,
            "motivo": "Texto incompleto, abreviado ou não corresponde a um único nome municipal exato.",
        }

    return {
        "status": "nao_identificado",
        "municipio": None,
        "codigo_ibge": None,
        "uf": expected_uf,
        "candidatos": [],
        "evidencias": evidence_items,
        "motivo": "Nenhuma evidência textual de local de trabalho.",
    }


def validate_record_workplace(
    record: dict[str, Any],
    catalog: list[dict[str, str]],
    *,
    expected_uf: str = "Bahia",
) -> dict[str, Any]:
    """Enriquece uma cópia do registro; preserva os campos originais."""
    result = dict(record)
    validation = validate_workplace_evidence(
        record.get("workplace_evidence", ""),
        catalog,
        expected_uf=expected_uf,
    )
    result.update({
        "workplace_ibge_status": validation["status"],
        "workplace_municipality": validation["municipio"],
        "workplace_ibge_code": validation["codigo_ibge"],
        "workplace_ibge_candidates": " | ".join(
            item["municipio"] for item in validation["candidatos"]
        ),
        "workplace_ibge_reason": validation["motivo"],
    })
    # Garantia explícita: município da seção/unidade SINE não é reatribuído.
    return result


def summarize_workplace_validation(rows: list[dict[str, Any]]) -> dict[str, int]:
    counts = {"confirmado": 0, "ambiguo": 0, "nao_identificado": 0}
    for row in rows:
        status = row.get("workplace_ibge_status", "nao_identificado")
        counts[status if status in counts else "nao_identificado"] += 1
    return counts
