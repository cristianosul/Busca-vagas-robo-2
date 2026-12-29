"""Auditoria detalhada e somente leitura dos registros HTML do SineBahia.

Usa o leitor HTTPS e parser já existentes. Não conecta a banco, não cria
candidatas e não publica. Gera JSON/CSV para inspeção humana.

Datas distintas:
- source_updated_date / publication_date: atualidade da página;
- service_date: dia para o qual a lista de atendimento foi preparada.
Uma data de atendimento futura é informativa e não torna a página futura ou
obsoleta. Somente a data de atualização da página determina atualidade.

Os locais de trabalho explicitamente extraídos são validados separadamente
pelo catálogo IBGE. Essa validação nunca altera o município da seção, o campo
workplace, o status do registro ou qualquer dado persistido.
"""
from __future__ import annotations

import argparse
import csv
from collections import Counter, defaultdict
from datetime import date, datetime
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
import unicodedata
from typing import Any
from zoneinfo import ZoneInfo

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
for candidate in (str(REPO_ROOT), str(SCRIPTS_DIR)):
    if candidate not in sys.path:
        sys.path.insert(0, candidate)

WRAPPER_PATH = SCRIPTS_DIR / "verificar_leitores_sine_sem_gravacao_com_retry_ckan.py"
_spec = importlib.util.spec_from_file_location("sinebahia_existing_readonly_wrapper", WRAPPER_PATH)
if _spec is None or _spec.loader is None:
    raise RuntimeError("Não foi possível carregar o leitor SINE sem gravação existente.")
_wrapper = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = _wrapper
_spec.loader.exec_module(_wrapper)
BASE = _wrapper.base

IBGE_VALIDATOR_PATH = SCRIPTS_DIR / "validar_locais_trabalho_sinebahia_ibge.py"
IBGE_CATALOG_PATH = REPO_ROOT / "data" / "ibge" / "municipios.json"
_ibge_spec = importlib.util.spec_from_file_location("sinebahia_workplace_ibge_validator", IBGE_VALIDATOR_PATH)
if _ibge_spec is None or _ibge_spec.loader is None:
    raise RuntimeError("Não foi possível carregar o validador IBGE de locais de trabalho.")
IBGE_VALIDATOR = importlib.util.module_from_spec(_ibge_spec)
sys.modules[_ibge_spec.name] = IBGE_VALIDATOR
_ibge_spec.loader.exec_module(IBGE_VALIDATOR)

ARTIFACT_FIELDS = (
    "record_number", "municipality_name", "state", "title", "quantity", "status",
    "publication_date", "source_published_date", "source_updated_date", "source_updated_at",
    "service_date", "service_date_relation", "special_category", "salary", "education",
    "experience", "section_municipality_name", "service_unit", "workplace",
    "workplace_evidence", "workplace_ibge_status", "workplace_municipality",
    "workplace_ibge_code", "workplace_ibge_candidates", "workplace_ibge_reason",
    "source_row_occurrence", "duplicate_group", "duplicate_group_size", "audit_flags",
    "warnings", "details", "source_url", "document_url",
)


def _fold(value: Any) -> str:
    text = unicodedata.normalize("NFKD", str(value or "").casefold())
    text = "".join(char for char in text if not unicodedata.combining(char))
    return re.sub(r"\s+", " ", text).strip()


def _iso_date(value: Any) -> date | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return date.fromisoformat(value.strip()[:10])
    except ValueError:
        return None


def _record_fingerprint(item: Any) -> tuple[str, ...]:
    details = str(getattr(item, "details", "") or "")
    details = re.sub(r"\n?Ocorrência repetida no documento: \d+/\d+", "", details)
    return tuple(_fold(value) for value in (
        getattr(item, "municipality_name", ""), getattr(item, "title", ""),
        getattr(item, "quantity", ""), getattr(item, "publication_date", ""),
        getattr(item, "service_date", ""), getattr(item, "salary", ""),
        getattr(item, "education", ""), getattr(item, "experience", ""),
        getattr(item, "special_category", ""), details,
    ))


def audit_records(
    records: list[Any], *, today: date,
    ibge_catalog: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Audita todas as linhas sem fundir ocorrências repetidas."""
    if not isinstance(today, date):
        raise ValueError("today precisa ser uma data.")
    invalid_statuses = [str(getattr(row, "status", "")) for row in records
                        if getattr(row, "status", None) not in {"review", "stale"}]
    if invalid_statuses:
        raise RuntimeError("Auditoria interrompida: parser retornou status fora de review/stale.")

    catalog = ibge_catalog if ibge_catalog is not None else IBGE_VALIDATOR.load_ibge_catalog(IBGE_CATALOG_PATH)

    groups: dict[tuple[str, ...], list[int]] = defaultdict(list)
    for index, row in enumerate(records):
        groups[_record_fingerprint(row)].append(index)

    duplicate_ids: dict[int, tuple[str, int]] = {}
    duplicate_counter = 0
    for indexes in groups.values():
        if len(indexes) > 1:
            duplicate_counter += 1
            group_id = f"D{duplicate_counter:03d}"
            for index in indexes:
                duplicate_ids[index] = (group_id, len(indexes))

    rows: list[dict[str, Any]] = []
    by_city: Counter[str] = Counter()
    by_status: Counter[str] = Counter()
    by_category: Counter[str] = Counter()
    by_service_date: Counter[str] = Counter()
    by_updated_date: Counter[str] = Counter()
    flags_count: Counter[str] = Counter()
    upcoming_service_count = 0
    future_update_count = 0
    stale_update_count = 0

    for index, item in enumerate(records):
        city = str(getattr(item, "municipality_name", "") or "")
        title = str(getattr(item, "title", "") or "")
        quantity = getattr(item, "quantity", None)
        status = str(getattr(item, "status", "unknown"))
        source_updated = getattr(item, "source_updated_date", None)
        updated = source_updated or getattr(item, "publication_date", None)
        service = getattr(item, "service_date", None)
        flags: list[str] = []

        if not city:
            flags.append("missing_section_municipality")
        if not title:
            flags.append("missing_job_title")
        if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0:
            flags.append("invalid_vacancy_quantity")
        if not source_updated:
            flags.append("missing_page_update_date")
        if not getattr(item, "source_published_date", None):
            flags.append("missing_initial_publication_date")

        service_date = _iso_date(service)
        updated_date = _iso_date(updated)
        service_relation = "não_identificada"
        if not service_date:
            flags.append("missing_or_invalid_service_date")
        elif service_date > today:
            service_relation = "futura"
            upcoming_service_count += 1
        elif service_date == today:
            service_relation = "hoje"
        else:
            service_relation = "passada"

        if updated and not updated_date:
            flags.append("invalid_page_update_date")
        elif updated_date and updated_date > today:
            flags.append("future_page_update_date")
            future_update_count += 1
        elif updated_date and (today - updated_date).days > 14:
            flags.append("page_update_older_than_14_days")
            stale_update_count += 1

        evidence = tuple(getattr(item, "workplace_evidence", ()) or ())
        if evidence:
            flags.append("explicit_workplace_evidence_requires_ibge_validation")
        if getattr(item, "special_category", None) == "PCD":
            flags.append("pcd_opportunity")
        if index in duplicate_ids:
            flags.append("exact_repeated_occurrence_preserved")
        if status == "stale":
            flags.append("parser_status_stale")

        duplicate_group, duplicate_size = duplicate_ids.get(index, (None, 1))
        row = {
            "record_number": index + 1,
            "municipality_name": city,
            "state": getattr(item, "state", None),
            "title": title,
            "quantity": quantity,
            "status": status,
            "publication_date": getattr(item, "publication_date", None),
            "source_published_date": getattr(item, "source_published_date", None),
            "source_updated_date": source_updated,
            "source_updated_at": getattr(item, "source_updated_at", None),
            "service_date": service,
            "service_date_relation": service_relation,
            "special_category": getattr(item, "special_category", None),
            "salary": getattr(item, "salary", None),
            "education": getattr(item, "education", None),
            "experience": getattr(item, "experience", None),
            "section_municipality_name": getattr(item, "section_municipality_name", None),
            "service_unit": getattr(item, "service_unit", None),
            "workplace": getattr(item, "workplace", None),
            "workplace_evidence": " | ".join(evidence),
            "source_row_occurrence": getattr(item, "source_row_occurrence", None),
            "duplicate_group": duplicate_group,
            "duplicate_group_size": duplicate_size,
            "audit_flags": " | ".join(flags),
            "warnings": " | ".join(getattr(item, "warnings", ()) or ()),
            "details": getattr(item, "details", None),
            "source_url": getattr(item, "source_url", None),
            "document_url": getattr(item, "document_url", None),
        }

        # Acrescenta apenas evidência de validação. Não muda cidade, workplace ou status.
        row = IBGE_VALIDATOR.validate_record_workplace(row, catalog, expected_uf="Bahia")
        if evidence and row["workplace_ibge_status"] == "confirmado":
            flags.append("workplace_municipality_confirmed_by_ibge")
        elif evidence and row["workplace_ibge_status"] == "ambiguo":
            flags.append("workplace_municipality_ambiguous_ibge")
        row["audit_flags"] = " | ".join(flags)

        rows.append(row)
        by_city[city or "Não identificado"] += 1
        by_status[status] += 1
        by_category[str(row["special_category"] or "Geral")] += 1
        by_service_date[str(service or "Não identificada")] += 1
        by_updated_date[str(updated or "Não identificada")] += 1
        flags_count.update(flags)

    quantities = [int(row["quantity"]) for row in rows
                  if isinstance(row["quantity"], int) and not isinstance(row["quantity"], bool)]
    workplace_rows = [row for row in rows if row["workplace_evidence"]]
    workplace_validation_counts = IBGE_VALIDATOR.summarize_workplace_validation(workplace_rows)
    return {
        "reference_date": today.isoformat(),
        "records": len(rows),
        "vacancy_quantity_sum": sum(quantities),
        "status_counts": dict(sorted(by_status.items())),
        "municipality_counts": dict(sorted(by_city.items())),
        "category_counts": dict(sorted(by_category.items())),
        "service_date_counts": dict(sorted(by_service_date.items())),
        "page_update_date_counts": dict(sorted(by_updated_date.items())),
        "duplicate_groups": duplicate_counter,
        "duplicate_occurrences": sum(1 for row in rows if row["duplicate_group"]),
        "records_with_workplace_evidence": len(workplace_rows),
        "workplace_ibge_validation_counts": workplace_validation_counts,
        "records_with_ibge_confirmed_workplace": workplace_validation_counts["confirmado"],
        "records_with_ambiguous_workplace": workplace_validation_counts["ambiguo"],
        "records_with_missing_update_date": flags_count["missing_page_update_date"],
        "records_with_upcoming_service_date": upcoming_service_count,
        "records_with_future_page_update_date": future_update_count,
        "records_with_stale_page_update_date": stale_update_count,
        "flag_counts": dict(sorted(flags_count.items())),
        "all_records_review_or_stale": all(row["status"] in {"review", "stale"} for row in rows),
        "rows": rows,
    }


def render_markdown(report: dict[str, Any]) -> str:
    lines = [
        "# Auditoria detalhada SineBahia — somente leitura", "",
        f"- Data de referência: **{report['reference_date']}**",
        f"- Registros preservados: **{report['records']}**",
        f"- Soma das quantidades informadas: **{report['vacancy_quantity_sum']}**",
        f"- Grupos de ocorrências exatamente repetidas: **{report['duplicate_groups']}** ({report['duplicate_occurrences']} linhas preservadas)",
        f"- Registros com evidência explícita de local de trabalho: **{report['records_with_workplace_evidence']}**",
        f"- Locais de trabalho confirmados pelo IBGE: **{report['records_with_ibge_confirmed_workplace']}**",
        f"- Locais de trabalho ambíguos pelo IBGE: **{report['records_with_ambiguous_workplace']}**",
        f"- Registros sem data de atualização da página: **{report['records_with_missing_update_date']}**",
        f"- Registros com atendimento em data futura: **{report['records_with_upcoming_service_date']}** (informativo; não indica página futura ou vaga obsoleta)",
        f"- Registros com atualização da página em data futura: **{report['records_with_future_page_update_date']}**",
        f"- Registros com atualização da página acima de 14 dias: **{report['records_with_stale_page_update_date']}**",
        f"- Todos permanecem em review/stale: **{'SIM' if report['all_records_review_or_stale'] else 'NÃO'}**", "",
        "## Validação IBGE dos locais de trabalho", "",
    ]
    for row in report["rows"]:
        if not row["workplace_evidence"]:
            continue
        result = row["workplace_ibge_status"]
        place = row["workplace_municipality"] or "não confirmado"
        code = f" (IBGE {row['workplace_ibge_code']})" if row["workplace_ibge_code"] else ""
        candidates = f"; candidatos: {row['workplace_ibge_candidates']}" if row["workplace_ibge_candidates"] else ""
        lines.append(
            f"- Registro {row['record_number']} — {row['title']}: `{row['workplace_evidence']}` → "
            f"**{result}**; {place}{code}{candidates}. {row['workplace_ibge_reason']}"
        )
    counts = report["workplace_ibge_validation_counts"]
    lines.extend([
        "", f"- Resumo da validação (somente registros com evidência): confirmado {counts['confirmado']}; "
        f"ambíguo {counts['ambiguo']}; não identificado {counts['nao_identificado']}.",
        "", "## Distribuição por município da seção", "",
    ])
    for city, count in report["municipality_counts"].items():
        lines.append(f"- {city}: {count}")
    lines.extend(["", "## Datas de atendimento (agenda da lista)", ""])
    for value, count in report["service_date_counts"].items():
        lines.append(f"- {value}: {count}")
    lines.extend(["", "## Datas de atualização da página (critério de atualidade)", ""])
    for value, count in report["page_update_date_counts"].items():
        lines.append(f"- {value}: {count}")
    lines.extend(["", "## Sinalizadores de auditoria", ""])
    for flag, count in report["flag_counts"].items():
        lines.append(f"- `{flag}`: {count}")
    lines.extend([
        "", "## Interpretação e limites", "",
        "- A data de atendimento pode ser futura porque a lista é preparada para um próximo dia útil; esse fato é informativo e não marca a página como futura ou obsoleta.",
        "- A atualidade é avaliada pela última atualização da página, separadamente da data de atendimento.",
        "- Cada linha foi mantida individualmente; grupos repetidos são apenas sinalizados, nunca fundidos.",
        "- O município do cabeçalho é a seção/unidade de atendimento, não prova o local de trabalho.",
        "- A validação IBGE identifica somente nomes municipais exatos; abreviações e textos com mais de um local permanecem ambíguos.",
        "- O resultado IBGE é evidência geográfica, não confirmação da disponibilidade individual da vaga.",
        "- A origem oficial não comprova a disponibilidade individual, a empresa contratante ou um link de candidatura.",
        "- Todos os registros permanecem em `review` ou `stale`; esta auditoria não aprova nem publica vagas.",
        "- Neon, D5, banco, filas, worker de persistência e criação de candidatas não são utilizados.",
        "", "Os arquivos JSON e CSV anexados contêm os campos de todos os registros, para conferência individual.", "",
    ])
    return "\n".join(lines)


def write_artifacts(report: dict[str, Any], output_dir: Path) -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / "sinebahia-auditoria-detalhada.json"
    csv_path = output_dir / "sinebahia-auditoria-detalhada.csv"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    with csv_path.open("w", encoding="utf-8-sig", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=ARTIFACT_FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(report["rows"])
    return json_path, csv_path


def run_audit(*, today: date | None = None, stale_after_days: int = 14) -> tuple[dict[str, Any], dict[str, Any]]:
    if os.environ.get("PUBLISHING_ENABLED", "false").strip().lower() != "false":
        raise RuntimeError("A auditoria exige PUBLISHING_ENABLED=false.")
    if os.environ.get("DATABASE_URL", "").strip() or os.environ.get("NEON_DATABASE_URL", "").strip():
        raise RuntimeError("A auditoria não pode receber credenciais de banco de dados.")
    reference = today or datetime.now(ZoneInfo("America/Sao_Paulo")).date()
    # Falha explicitamente se o catálogo estiver ausente ou inconsistente;
    # nunca executa silenciosamente uma auditoria sem validação IBGE.
    catalog = IBGE_VALIDATOR.load_ibge_catalog(IBGE_CATALOG_PATH)
    metadata, records = BASE._fetch_sinebahia(reference, stale_after_days)
    report = audit_records(records, today=reference, ibge_catalog=catalog)
    report["ibge_catalog"] = {
        "path": "data/ibge/municipios.json",
        "municipalities_loaded": len(catalog),
        "source": "IBGE - Divisão Territorial Brasileira",
    }
    report["source_metadata"] = metadata
    report["persistence"] = "disabled"
    report["candidate_creation"] = "disabled"
    report["publication"] = "disabled"
    return report, metadata


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Audita a página oficial SineBahia sem gravar.")
    parser.add_argument("--stale-after-days", type=int, default=14, choices=range(1, 366))
    parser.add_argument("--output-dir", type=Path, default=Path("artifacts"))
    args = parser.parse_args(argv)
    report, metadata = run_audit(stale_after_days=args.stale_after_days)
    json_path, csv_path = write_artifacts(report, args.output_dir)
    markdown = render_markdown(report)
    markdown += f"\n- Catálogo IBGE: `{report['ibge_catalog']['municipalities_loaded']}` municípios carregados.\n"
    markdown += f"\n- HTTP: `{metadata.get('http_status')}`; robots verificado: `{metadata.get('robots_checked')}`; redirecionamentos: `{metadata.get('redirects')}`.\n"
    markdown += f"\n- Artefatos: `{json_path}` e `{csv_path}`.\n"
    print(markdown)
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with Path(summary_path).open("a", encoding="utf-8") as output:
            output.write(markdown)
    return 0 if report["all_records_review_or_stale"] and report["records"] > 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
