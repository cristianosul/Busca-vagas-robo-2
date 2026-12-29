"""Enriquece a auditoria SineBahia com validação municipal IBGE, sem gravar no banco.

A ferramenta altera somente os arquivos locais JSON/CSV do artefato. Não muda o
município da seção SINE, o local de trabalho original, o status da vaga ou publica.
"""
from __future__ import annotations

import argparse
import csv
from collections import Counter
import json
import os
from pathlib import Path
import sys
import tempfile
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from validar_locais_trabalho_sinebahia_ibge import (  # noqa: E402
    load_ibge_catalog,
    validate_workplace_evidence,
)

ROOT = Path(__file__).resolve().parents[1]
VALIDATION_FIELDS = (
    "workplace_ibge_status",
    "workplace_municipality",
    "workplace_ibge_code",
    "workplace_ibge_uf",
    "workplace_ibge_candidates",
    "workplace_ibge_reason",
)
WORKPLACE_FLAGS = {
    "explicit_workplace_evidence_requires_ibge_validation",
    "workplace_municipality_confirmed_by_ibge_review_required",
    "workplace_municipality_ambiguous",
}


def _evidence_items(value: Any) -> list[str]:
    if isinstance(value, (list, tuple)):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, str) and value.strip():
        # O relatório original serializa múltiplas evidências com " | ".
        return [part.strip() for part in value.split("|") if part.strip()]
    return []


def enrich_report(report: dict[str, Any], catalog: list[dict[str, str]]) -> dict[str, Any]:
    """Enriquece cada linha sem alterar cidade da seção ou status da oportunidade."""
    rows = report.get("rows")
    if not isinstance(rows, list):
        raise ValueError("Relatório JSON não contém uma lista 'rows'.")

    original_invariants = [
        (row.get("municipality_name"), row.get("status"), row.get("workplace"))
        for row in rows
    ]
    if any(row.get("status") not in {"review", "stale"} for row in rows):
        raise RuntimeError("Enriquecimento interrompido: há registro fora de review/stale.")

    for row in rows:
        evidence = _evidence_items(row.get("workplace_evidence"))
        validation = validate_workplace_evidence(evidence, catalog, expected_uf="Bahia")
        row.update({
            "workplace_ibge_status": validation["status"],
            "workplace_municipality": validation["municipio"],
            "workplace_ibge_code": validation["codigo_ibge"],
            "workplace_ibge_uf": validation["uf"],
            "workplace_ibge_candidates": " | ".join(
                item["municipio"] for item in validation["candidatos"]
            ),
            "workplace_ibge_reason": validation["motivo"],
        })

        flags = [
            part.strip() for part in str(row.get("audit_flags") or "").split("|")
            if part.strip() and part.strip() not in WORKPLACE_FLAGS
        ]
        if evidence and validation["status"] == "confirmado":
            flags.append("workplace_municipality_confirmed_by_ibge_review_required")
        elif evidence and validation["status"] == "ambiguo":
            flags.append("workplace_municipality_ambiguous")
        elif evidence:
            flags.append("explicit_workplace_evidence_requires_ibge_validation")
        row["audit_flags"] = " | ".join(dict.fromkeys(flags))

    after_invariants = [
        (row.get("municipality_name"), row.get("status"), row.get("workplace"))
        for row in rows
    ]
    if after_invariants != original_invariants:
        raise RuntimeError("Falha de segurança: município, status ou workplace foi alterado.")

    counts = Counter(row["workplace_ibge_status"] for row in rows)
    report["workplace_validation_counts"] = {
        "confirmado": counts.get("confirmado", 0),
        "ambiguo": counts.get("ambiguo", 0),
        "nao_identificado": counts.get("nao_identificado", 0),
    }
    report["records_with_workplace_ibge_confirmed"] = counts.get("confirmado", 0)
    report["records_with_workplace_ibge_ambiguous"] = counts.get("ambiguo", 0)
    flag_counts: Counter[str] = Counter()
    for row in rows:
        flag_counts.update(
            part.strip() for part in str(row.get("audit_flags") or "").split("|")
            if part.strip()
        )
    report["flag_counts"] = dict(sorted(flag_counts.items()))
    report["all_records_review_or_stale"] = all(
        row.get("status") in {"review", "stale"} for row in rows
    )
    return report


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, path)


def _atomic_write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    existing_fields: list[str] = []
    if path.exists():
        with path.open("r", encoding="utf-8-sig", newline="") as source:
            reader = csv.DictReader(source)
            existing_fields = list(reader.fieldnames or [])
    fields = existing_fields[:]
    for field in VALIDATION_FIELDS:
        if field not in fields:
            fields.append(field)
    if not fields:
        fields = list(rows[0].keys()) if rows else list(VALIDATION_FIELDS)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8-sig", newline="", dir=path.parent,
        prefix=path.name + ".", suffix=".tmp", delete=False,
    ) as output:
        temp_name = output.name
        writer = csv.DictWriter(output, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    os.replace(temp_name, path)


def enrich_files(
    json_path: str | Path,
    csv_path: str | Path,
    catalog_path: str | Path,
) -> dict[str, Any]:
    if os.environ.get("PUBLISHING_ENABLED", "false").strip().lower() != "false":
        raise RuntimeError("O enriquecimento exige PUBLISHING_ENABLED=false.")
    if os.environ.get("DATABASE_URL", "").strip() or os.environ.get("NEON_DATABASE_URL", "").strip():
        raise RuntimeError("O enriquecimento não pode receber credenciais de banco de dados.")

    catalog_file = Path(catalog_path)
    catalog = load_ibge_catalog(catalog_file)
    payload = json.loads(Path(json_path).read_text(encoding="utf-8"))
    enriched = enrich_report(payload, catalog)
    enriched["workplace_ibge_catalog"] = {
        "source_file": str(catalog_file),
        "ano_referencia": _catalog_year(catalog_file),
        "municipios_carregados": len(catalog),
    }
    _atomic_write_json(Path(json_path), enriched)
    _atomic_write_csv(Path(csv_path), enriched["rows"])
    return enriched


def _catalog_year(path: Path) -> int | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8")).get("ano_referencia")
        return value if isinstance(value, int) else None
    except (OSError, json.JSONDecodeError):
        return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Enriquece JSON/CSV SineBahia com validação IBGE, sem banco.")
    parser.add_argument("--json", type=Path, default=Path("artifacts/sinebahia-auditoria-detalhada.json"))
    parser.add_argument("--csv", type=Path, default=Path("artifacts/sinebahia-auditoria-detalhada.csv"))
    parser.add_argument("--catalog", type=Path, default=Path("data/ibge/municipios.json"))
    args = parser.parse_args(argv)
    report = enrich_files(args.json, args.csv, args.catalog)
    print("Validação municipal IBGE concluída (somente arquivos locais).")
    print(json.dumps(report["workplace_validation_counts"], ensure_ascii=False, sort_keys=True))
    print(f"Registros: {report['records']}; todos em review/stale: {report['all_records_review_or_stale']}")
    print(f"Catálogo IBGE: {report['workplace_ibge_catalog']['municipios_carregados']} municípios")
    return 0 if report["all_records_review_or_stale"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
