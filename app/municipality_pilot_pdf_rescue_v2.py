"""Resgate adicional do painel PDF de Caxias e diagnóstico do formato dos registros.

Executa o piloto municipal existente em modo somente leitura. Não acessa banco,
não grava fila/candidatos e mantém publicação desativada.
"""
from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path

from app import municipality_pilot_pdf_integration as integration
from app import pilot_pdf_panel

CAXIAS_PAGE = (
    "https://caxias.rs.gov.br/servicos/desenvolvimento-economico/"
    "vagas-de-emprego-fgtas-sine"
)
CAXIAS_PDF = (
    "https://gcpstorage.caxias.rs.gov.br/documents/2026/12/"
    "48c205d5-1e56-423d-af7f-198515b59797.pdf"
)

_original_extract_records = pilot_pdf_panel.extract_panel_vacancy_records
_original_enrich = integration.enrich_official_pdf_result
_RESCUE_DIAGNOSTICS: list[dict] = []
_RESCUED_CAXIAS = False


def _broaden_code_detection(text: str, municipality: str, state: str, source_url: str,
                            *, source_publication_date=None) -> list[dict]:
    """Aceita códigos de 4–10 dígitos no início da linha, preservando o código."""
    if not isinstance(text, str) or not text.strip():
        return []

    # O parser original já aplica as regras de município, cabeçalho, data e review.
    # Para reaproveitá-lo com códigos de tamanho variável, mapeamos temporariamente
    # cada código não padronizado para um identificador de 7 dígitos sem colisão.
    code_pattern = re.compile(
        r"(?m)^[ \t]*(\d{4,10})[ \t]*[-–—:][ \t]*(?=[A-Za-zÀ-ÿ])"
    )
    replacements: dict[str, str] = {}
    reverse: dict[str, str] = {}
    counter = 0

    def replace(match):
        nonlocal counter
        original = match.group(1)
        if len(original) == 7:
            return match.group(0)
        if original not in replacements:
            synthetic = f"{9900000 + counter:07d}"
            counter += 1
            replacements[original] = synthetic
            reverse[synthetic] = original
        return match.group(0).replace(original, replacements[original], 1)

    normalized = code_pattern.sub(replace, text)
    records = _original_extract_records(
        normalized, municipality, state, source_url,
        source_publication_date=source_publication_date,
    )
    for record in records:
        synthetic = record.get("code")
        if synthetic in reverse:
            record["code"] = reverse[synthetic]
            excerpt = record.get("excerpt") or ""
            record["excerpt"] = excerpt.replace(synthetic, reverse[synthetic], 1)
            record.setdefault("flags", []).append("variable_length_job_code_normalized")
    return records


def _enrich_with_caxias_direct_pdf(result, municipality, state, **kwargs):
    """Tenta o PDF conhecido diretamente quando a página oficial não entrega HTML."""
    global _RESCUED_CAXIAS
    enriched = _original_enrich(result, municipality, state, **kwargs)
    source_url = (result or {}).get("url") if isinstance(result, dict) else None

    if (
        municipality != "Caxias do Sul"
        or state != "RS"
        or source_url != CAXIAS_PAGE
        or _RESCUED_CAXIAS
    ):
        return enriched

    _RESCUED_CAXIAS = True
    if enriched.get("pdf_vacancy_records"):
        return enriched

    try:
        parsed = integration.read_official_panel_pdf(
            CAXIAS_PDF,
            "Caxias do Sul",
            "RS",
            source_publication_date=enriched.get("publication_date"),
            timeout=25.0,
        )
    except Exception as exc:
        parsed = {
            "status": "reader_error",
            "error": type(exc).__name__,
            "records": [],
        }

    records = parsed.get("records") or []
    diagnostic = {
        "status": parsed.get("status", "unknown"),
        "extraction_status": parsed.get("extraction_status"),
        "url": CAXIAS_PDF,
        "error": parsed.get("error"),
        "parser": parsed.get("parser"),
        "pages_read": parsed.get("pages_read"),
        "records_count": len(records),
        "panel_reference_date": parsed.get("panel_reference_date"),
        "panel_reference_date_status": parsed.get("panel_reference_date_status"),
        "panel_reference_date_age_days": parsed.get("panel_reference_date_age_days"),
        "reader": "direct_caxias_pdf_rescue",
    }

    # Diagnóstico curto e seguro: apenas amostra do texto extraído e linhas
    # candidatas a código, sem imprimir o documento inteiro.
    extracted_text = parsed.get("text") or ""
    candidate_lines = [
        line.strip()[:180]
        for line in extracted_text.splitlines()
        if re.match(r"^\s*\d{4,10}\s*[-–—:]", line)
    ][:12]
    diagnostic["text_chars"] = len(extracted_text)
    diagnostic["text_sample"] = extracted_text[:900]
    diagnostic["candidate_code_lines"] = candidate_lines

    enriched["pdf_panel_reader"] = diagnostic
    enriched["pdf_vacancy_records"] = records[:50]
    enriched["panel_reference_date"] = parsed.get("panel_reference_date")
    enriched.setdefault("pdf_documents_checked", []).append({
        "url": CAXIAS_PDF,
        "status": parsed.get("status", "unknown"),
        "records_count": len(records),
        "panel_reference_date": parsed.get("panel_reference_date"),
    })
    _RESCUE_DIAGNOSTICS.append(diagnostic)
    integration._DIRECT_PDF_RESULTS.append(diagnostic)
    return enriched


def main() -> int:
    global _RESCUED_CAXIAS
    _RESCUED_CAXIAS = False
    _RESCUE_DIAGNOSTICS.clear()

    # Aplica parser compatível com códigos variáveis antes da leitura dos PDFs.
    pilot_pdf_panel.extract_panel_vacancy_records = _broaden_code_detection
    integration.enrich_official_pdf_result = _enrich_with_caxias_direct_pdf

    result = integration.main()
    print(
        "RESGATE DIRETO DO PDF DE CAXIAS — "
        + json.dumps(_RESCUE_DIAGNOSTICS, ensure_ascii=False, sort_keys=True)
    )
    print("O piloto continua somente leitura; nenhum dado foi persistido.")
    return result


if __name__ == "__main__":
    raise SystemExit(main())
