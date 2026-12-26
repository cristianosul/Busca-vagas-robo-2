"""Verifica SineBahia (HTML) e SETADES/ES (CSV) sem acessar banco de dados.

O script usa somente os leitores HTTPS e parsers especializados já existentes.
Não importa o worker de listas, repository, Neon ou fila de extração; não grava
candidatas nem registros de listas. A única gravação opcional é o resumo local
que o GitHub Actions fornece em GITHUB_STEP_SUMMARY.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import date, datetime
import json
import os
from pathlib import Path
import re
import sys
from typing import Any
from zoneinfo import ZoneInfo

# Ao executar `python scripts/arquivo.py`, o Python coloca `scripts/` em
# sys.path[0], mas não garante a raiz do repositório. Incluímos a raiz
# explicitamente para permitir os imports dos módulos `app.*`.
REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.job_page_fetcher import fetch_job_csv, fetch_job_page
from app.official_sine_html_csv import (
    discover_setades_csv_resources,
    is_setades_es_source,
    is_sinebahia_source,
    parse_setades_es_csv,
    parse_sinebahia_html,
)

SINEBAHIA_URL = "https://www.ba.gov.br/trabalho/280/vagas-do-dia-sinebahia"
SETADES_URL = "https://dados.es.gov.br/dataset/vagas-de-emprego"
IBGE_CATALOG_PATH = Path("data/ibge/municipios.json")
MAX_SETADES_RESOURCES = 3


def _today_brazil() -> date:
    return datetime.now(ZoneInfo("America/Sao_Paulo")).date()


def _load_es_municipalities(path: Path = IBGE_CATALOG_PATH) -> list[str]:
    """Lê o catálogo local e valida a cobertura antes de usar nomes municipais."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Não foi possível ler o catálogo IBGE local: {exc}") from exc

    if not isinstance(payload, dict):
        raise RuntimeError("Estrutura inválida no catálogo IBGE.")
    rows = payload.get("municipios")
    total = payload.get("total_municipios")
    if (
        not isinstance(rows, list)
        or not rows
        or isinstance(total, bool)
        or not isinstance(total, int)
        or total != len(rows)
        or total != 5571
    ):
        raise RuntimeError("Catálogo IBGE incompleto ou diferente do total esperado de 5.571 municípios.")

    names = sorted({
        str(row.get("municipio")).strip()
        for row in rows
        if isinstance(row, dict)
        and str(row.get("codigo_uf") or "").strip() == "32"
        and isinstance(row.get("municipio"), str)
        and row["municipio"].strip()
    })
    if not names:
        raise RuntimeError("O catálogo IBGE não contém municípios identificados como ES (código UF 32).")
    return names


def _enforce_review_only(records: list[Any], source_label: str) -> None:
    """Impede a rotina de inspeção de aceitar saída aprovada de um parser."""
    invalid = [
        str(getattr(item, "status", ""))
        for item in records
        if getattr(item, "status", None) not in {"review", "stale"}
    ]
    if invalid:
        raise RuntimeError(
            f"O parser de {source_label} retornou status fora de review/stale; inspeção interrompida."
        )


def _listing_stats(records: list[Any]) -> dict[str, Any]:
    by_status = Counter(str(getattr(item, "status", "unknown")) for item in records)
    by_city = Counter(str(getattr(item, "municipality_name", "Não identificado")) for item in records)
    dates = sorted({
        str(getattr(item, "publication_date", ""))
        for item in records
        if getattr(item, "publication_date", None)
    })
    return {
        "records": len(records),
        "vacancy_quantity_sum": sum(int(getattr(item, "quantity", 0) or 0) for item in records),
        "by_status": dict(sorted(by_status.items())),
        "by_city": dict(sorted(by_city.items())),
        "date_min": dates[0] if dates else None,
        "date_max": dates[-1] if dates else None,
    }


def _sample_lines(records: list[Any], *, limit: int = 5) -> list[str]:
    lines = []
    for item in records[:limit]:
        city = str(getattr(item, "municipality_name", "Não identificado"))
        title = re.sub(r"\\s+", " ", str(getattr(item, "title", ""))).strip()[:100]
        quantity = int(getattr(item, "quantity", 0) or 0)
        published = getattr(item, "publication_date", None) or "sem data"
        status = str(getattr(item, "status", "unknown"))
        lines.append(f"- **{city}** — {title or 'cargo não identificado'}; {quantity} vaga(s); data: {published}; status: `{status}`.")
    return lines


def _fetch_sinebahia(today: date, stale_after_days: int) -> tuple[dict[str, Any], list[Any]]:
    fetched = fetch_job_page(SINEBAHIA_URL)
    if not is_sinebahia_source(fetched.final_url):
        raise RuntimeError("SineBahia redirecionou para URL fora do cadastro exato.")
    records = parse_sinebahia_html(
        fetched.html,
        source_url=fetched.final_url,
        today=today,
        stale_after_days=stale_after_days,
    )
    if not records:
        raise RuntimeError("A página abriu, mas o leitor não identificou registros com cargo, município, data e quantidade explícitos.")
    _enforce_review_only(records, "SineBahia")
    metadata = {
        "http_status": fetched.status_code,
        "robots_checked": bool(fetched.robots_checked),
        "redirects": len(fetched.redirects),
        "final_url": fetched.final_url,
    }
    return metadata, records


def _fetch_setades(today: date, stale_after_days: int, max_resources: int) -> tuple[dict[str, Any], list[Any]]:
    page = fetch_job_page(SETADES_URL)
    if not is_setades_es_source(page.final_url):
        raise RuntimeError("SETADES redirecionou para URL fora de cadastro exato.")

    municipalities = _load_es_municipalities()
    resources = discover_setades_csv_resources(page.html, page.final_url, municipalities)
    if not resources:
        raise RuntimeError("Nenhum recurso CSV do dataset oficial foi reconhecido pelo nome de município do IBGE.")

    selected = resources[:max_resources]
    records: list[Any] = []
    resource_reports: list[dict[str, Any]] = []
    errors: list[str] = []
    for csv_url, municipality in selected:
        try:
            fetched = fetch_job_csv(csv_url)
            parsed = parse_setades_es_csv(
                fetched.content,
                municipality_name=municipality,
                source_url=page.final_url,
                document_url=fetched.final_url,
                source_name="SETADES/ES - Agências Estaduais do Trabalhador",
                today=today,
                stale_after_days=stale_after_days,
            )
            if not parsed:
                raise RuntimeError("CSV válido, mas sem linhas de vagas reconhecidas pelo parser.")
            _enforce_review_only(parsed, "SETADES/ES")
            records.extend(parsed)
            resource_reports.append({
                "municipality": municipality,
                "http_status": fetched.status_code,
                "robots_checked": bool(fetched.robots_checked),
                "redirects": len(fetched.redirects),
                "records": len(parsed),
                "vacancy_quantity_sum": sum(item.quantity for item in parsed),
                "final_url": fetched.final_url,
            })
        except Exception as exc:
            errors.append(f"{municipality}: {type(exc).__name__}: {str(exc)[:220]}")
            resource_reports.append({"municipality": municipality, "error": errors[-1]})

    if not records:
        detail = "; ".join(errors[:3]) or "os CSVs selecionados não retornaram vagas"
        raise RuntimeError(f"Nenhuma vaga foi extraída dos CSVs SETADES selecionados: {detail}")

    metadata = {
        "page_http_status": page.status_code,
        "page_robots_checked": bool(page.robots_checked),
        "page_redirects": len(page.redirects),
        "page_final_url": page.final_url,
        "resources_discovered": len(resources),
        "resources_selected": len(selected),
        "resources_processed": sum(1 for item in resource_reports if "error" not in item),
        "resources_failed": len(errors),
        "resource_reports": resource_reports,
        "errors": errors,
    }
    return metadata, records


def run_verification(
    *,
    today: date | None = None,
    stale_after_days: int = 14,
    max_setades_resources: int = MAX_SETADES_RESOURCES,
) -> dict[str, Any]:
    if isinstance(stale_after_days, bool) or not isinstance(stale_after_days, int) or not 1 <= stale_after_days <= 365:
        raise ValueError("stale_after_days deve ficar entre 1 e 365.")
    if isinstance(max_setades_resources, bool) or not isinstance(max_setades_resources, int) or not 1 <= max_setades_resources <= MAX_SETADES_RESOURCES:
        raise ValueError(f"max_setades_resources deve ficar entre 1 e {MAX_SETADES_RESOURCES}.")

    reference_date = today or _today_brazil()
    report: dict[str, Any] = {
        "date": reference_date.isoformat(),
        "persistence": "disabled — sem conexão ou escrita em banco de dados",
        "candidate_creation": "disabled",
        "publication": "disabled",
        "sources": {},
    }

    for source_id, fetcher in (
        ("SineBahia", lambda: _fetch_sinebahia(reference_date, stale_after_days)),
        ("SETADES/ES", lambda: _fetch_setades(reference_date, stale_after_days, max_setades_resources)),
    ):
        try:
            metadata, records = fetcher()
            report["sources"][source_id] = {
                "ok": True,
                "metadata": metadata,
                "stats": _listing_stats(records),
                "sample": _sample_lines(records),
            }
        except Exception as exc:
            report["sources"][source_id] = {
                "ok": False,
                "error": f"{type(exc).__name__}: {str(exc)[:400]}",
                "stats": _listing_stats([]),
                "sample": [],
            }
    report["ok"] = all(
        item["ok"]
        and int(item.get("metadata", {}).get("resources_failed", 0)) == 0
        for item in report["sources"].values()
    )
    return report


def render_markdown(report: dict[str, Any]) -> str:
    lines = [
        "# Verificação controlada — leitores SINE (sem gravação)",
        "",
        f"- Resultado geral: **{'SUCESSO' if report['ok'] else 'FALHA OU LEITURA PARCIAL'}**",
        f"- Data de referência (America/Sao_Paulo): **{report['date']}**",
        f"- Persistência: **{report['persistence']}**",
        "- Criação de candidatas: **DESATIVADA**",
        "- Publicação: **DESATIVADA**",
        "- Neon / D5 / fila de extração: **não utilizados**",
        "",
    ]
    for source_id, item in report["sources"].items():
        lines.extend([f"## {source_id}", ""])
        if not item["ok"]:
            lines.extend([f"**Falha:** {item['error']}", ""])
            continue
        stats = item["stats"]
        lines.extend([
            f"- Registros interpretados: **{stats['records']}**",
            f"- Quantidade total informada: **{stats['vacancy_quantity_sum']}**",
            f"- Status: `{json.dumps(stats['by_status'], ensure_ascii=False)}`",
            f"- Municípios: `{json.dumps(stats['by_city'], ensure_ascii=False)}`",
            f"- Datas encontradas: **{stats['date_min'] or 'não identificada'}** a **{stats['date_max'] or 'não identificada'}**",
        ])
        metadata = item["metadata"]
        for key in ("http_status", "page_http_status", "robots_checked", "page_robots_checked", "resources_discovered", "resources_selected", "resources_processed", "resources_failed"):
            if key in metadata:
                lines.append(f"- {key}: `{metadata[key]}`")
        if "resource_reports" in metadata:
            lines.append("- Recursos CSV examinados:")
            for resource in metadata["resource_reports"]:
                if "error" in resource:
                    lines.append(f"  - {resource['municipality']}: falha — {resource['error']}")
                else:
                    lines.append(f"  - {resource['municipality']}: {resource['records']} registro(s), {resource['vacancy_quantity_sum']} vaga(s), HTTP {resource['http_status']}, robots verificado={resource['robots_checked']}")
        if metadata.get("errors"):
            lines.extend(["- Erros parciais:", *[f"  - {error}" for error in metadata["errors"]]])
        lines.extend(["", "**Amostra dos registros lidos (não são candidatas):**"])
        lines.extend(item["sample"] or ["- Nenhum registro de amostra."])
        lines.append("")
    lines.extend([
        "---",
        "**Interpretação:** registros continuam em `review` ou `stale`; a origem oficial não confirma que cada vaga ainda esteja disponível. Esta verificação apenas mede se as páginas e os formatos reais podem ser lidos.",
        "",
    ])
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Lê SineBahia e até três CSVs SETADES sem acessar banco de dados.")
    parser.add_argument("--max-setades-resources", type=int, default=MAX_SETADES_RESOURCES, choices=range(1, MAX_SETADES_RESOURCES + 1))
    parser.add_argument("--stale-after-days", type=int, default=14, choices=range(1, 366))
    args = parser.parse_args(argv)

    report = run_verification(
        stale_after_days=args.stale_after_days,
        max_setades_resources=args.max_setades_resources,
    )
    markdown = render_markdown(report)
    print(markdown)
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        try:
            with Path(summary_path).open("a", encoding="utf-8") as output:
                output.write(markdown)
        except OSError as exc:
            print(f"Aviso: não foi possível gravar o resumo do GitHub Actions: {exc}", file=sys.stderr)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
