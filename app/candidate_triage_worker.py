"""Transforma extrações completas em candidatas para revisão humana.

Este worker não confirma empresa, página original, candidatura, conteúdo ou
validade. Como nenhum verificador positivo é configurado, toda nova candidata
recebe cinco evidências inconclusivas, pontuação zero e status ``review``.
Não publica vagas e não faz requisições de rede.

Execução manual:
    python -m app.candidate_triage_worker --batch-size 3 --enqueue-limit 50
"""

from __future__ import annotations

import argparse
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from urllib.parse import urlsplit

from app.candidate_verifier import verify_extracted_job
from app.discovery_quality import location_signal
from app.models import CandidateIn, ExtractedJobData
from app.repository import (
    claim_next_candidate_verification,
    enqueue_pending_candidate_verifications,
    init_db,
    mark_candidate_verification_completed,
    mark_candidate_verification_failed,
    recover_interrupted_candidate_verifications,
    save_candidate,
)

logger = logging.getLogger("candidate_triage_worker")

DEFAULT_BATCH_SIZE = 3
DEFAULT_ENQUEUE_LIMIT = 50
DEFAULT_MAX_ATTEMPTS = 5
DEFAULT_LEASE_SECONDS = 300
DEFAULT_RETRY_DELAY_SECONDS = 300
DEFAULT_STALE_AFTER_SECONDS = 900

_PLACEHOLDER_COMPANIES = {
    "nao informado", "não informado", "nao identificada", "não identificada",
    "desconhecida", "unknown", "n/a", "confidencial", "empresa confidencial",
    "empresa não informada", "empresa nao informada", "a combinar",
}
_GENERIC_TITLES = {
    "vagas", "vagas de emprego", "empregos", "oportunidades", "carreiras",
    "trabalhe conosco", "trabalhe-conosco", "pagina inicial", "página inicial",
    "home", "jobs", "careers", "open positions", "job opportunities",
}


@dataclass
class WorkerSummary:
    """Resumo da execução limitada de triagem."""

    recovered: int = 0
    enqueued: int = 0
    claimed: int = 0
    completed: int = 0
    created: int = 0
    duplicates: int = 0
    skipped: int = 0
    failed: int = 0
    candidate_ids: list[int] = field(default_factory=list)


def _positive_integer(value: int, name: str, *, maximum: int = 1000) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
        raise ValueError(f"{name} deve ser um inteiro entre 1 e {maximum}.")
    return value


def _is_enabled(value: str | None) -> bool:
    return str(value or "false").strip().lower() in {"1", "true", "yes", "on"}


def _parse_datetime(value: str | None) -> datetime | None:
    """Converte datas ISO explícitas; não tenta inferir datas a partir do texto."""
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    if raw.endswith(("Z", "z")):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        try:
            parsed_date = date.fromisoformat(raw[:10])
            parsed = datetime.combine(parsed_date, time.min)
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _clean_warnings(job: ExtractedJobData, discovery: dict[str, Any]) -> tuple[list[str], list[str]]:
    missing = list(job.missing_fields)
    warnings = list(job.warnings)

    if not job.location:
        if "location" not in missing:
            missing.append("location")
        warnings.append("Localidade da vaga não identificada; não foi presumida a partir do município da pesquisa.")
    elif discovery.get("discovery_municipality") and discovery.get("discovery_state"):
        location_status = location_signal(
            job.location,
            discovery["discovery_municipality"],
            discovery["discovery_state"],
            kind="individual_vacancy",
            geographic_scope_value="unknown",
        )
        if location_status == "mismatch":
            warnings.append(
                "A localidade extraída parece diferente do município usado na descoberta; confirmar o endereço da vaga."
            )
        elif location_status == "mixed":
            warnings.append(
                "A localidade extraída contém referências geográficas ambíguas; confirmar o local de trabalho."
            )
        elif location_status == "not_confirmed":
            warnings.append(
                "A localidade extraída não foi confirmada em relação ao município da pesquisa."
            )

    if not job.application_urls:
        warnings.append("Nenhum link de candidatura foi identificado; a candidatura não foi considerada verificada.")
    if not job.date_posted:
        warnings.append("Data de publicação ausente; a atualidade da oportunidade não foi confirmada.")
    if not job.valid_through:
        warnings.append("Data limite de candidatura ausente; a validade da oportunidade não foi confirmada.")
    if job.company:
        company_normalized = re.sub(r"\s+", " ", job.company.strip().casefold())
        if company_normalized in _PLACEHOLDER_COMPANIES:
            warnings.append("Nome de empresa genérico ou confidencial; candidata não pode ser criada com segurança.")
    return list(dict.fromkeys(missing))[:30], list(dict.fromkeys(warnings))[:50]


def _candidate_from_claim(claimed: dict[str, Any]) -> tuple[CandidateIn | None, ExtractedJobData, list[str]]:
    if not isinstance(claimed, dict):
        raise ValueError("A reserva de triagem é inválida.")
    raw_job = claimed.get("extracted_job")
    if not isinstance(raw_job, dict):
        raise ValueError("A reserva não contém os dados extraídos.")
    job = ExtractedJobData.model_validate(raw_job)

    title = (job.title or "").strip()
    company = (job.company or "").strip()
    reasons: list[str] = []
    if len(title) < 3:
        reasons.append("título ausente ou curto")
    if title.casefold() in _GENERIC_TITLES:
        reasons.append("título é apenas o nome de uma página genérica")
    if len(company) < 2:
        reasons.append("empresa não identificada nos dados originais")
    if re.sub(r"\s+", " ", company.casefold()) in _PLACEHOLDER_COMPANIES:
        reasons.append("empresa genérica/confidencial não pode ser promovida a candidata")
    if reasons:
        return None, job, reasons

    page_url = str(job.page_url)
    source_url = claimed.get("source_url") or page_url
    source_name = claimed.get("source_name")
    if not isinstance(source_name, str) or len(source_name.strip()) < 2:
        host = urlsplit(page_url).hostname or "Fonte não identificada"
        source_name = host[:150]

    original_job_url = str(job.job_url or job.page_url)
    application_urls = [str(value) for value in job.application_urls]
    application_url = application_urls[0] if application_urls else None
    date_posted = _parse_datetime(job.date_posted)
    valid_through = _parse_datetime(job.valid_through)
    missing, warnings = _clean_warnings(job, claimed)

    if job.date_posted and date_posted is None:
        warnings.append("Data de publicação encontrada em formato não reconhecido; requer conferência manual.")
    if job.valid_through and valid_through is None:
        warnings.append("Data limite encontrada em formato não reconhecido; requer conferência manual.")
    now = datetime.now(timezone.utc)
    if date_posted and date_posted.date() > now.date() + timedelta(days=1):
        warnings.append("Data de publicação futura; precisa ser conferida.")
    if valid_through and valid_through < now:
        warnings.append("A data limite extraída já passou; oportunidade possivelmente encerrada.")

    payload = CandidateIn(
        title=title,
        company=company,
        company_hint=job.company_hint,
        location=job.location,
        mode=job.mode,
        employment_type=job.employment_type,
        description=job.description,
        requirements=job.requirements,
        source_name=source_name.strip()[:150],
        source_url=source_url,
        original_job_url=original_job_url,
        application_url=application_url,
        application_urls=application_urls,
        canonical_url=str(job.canonical_url) if job.canonical_url else None,
        identifier=job.identifier,
        job_url=str(job.job_url) if job.job_url else None,
        extraction_method=job.extraction_method,
        structured_data_found=job.structured_data_found,
        missing_fields=missing,
        extraction_warnings=list(dict.fromkeys(warnings))[:50],
        date_posted=date_posted,
        valid_through=valid_through,
    )
    return payload, job, []


def process_claimed_candidate_verification(claimed: dict[str, Any], *, retry_delay_seconds: int = DEFAULT_RETRY_DELAY_SECONDS) -> dict[str, Any]:
    """Cria/atualiza candidata sem fabricar nenhuma evidência positiva."""
    retry_delay_seconds = _positive_integer(
        retry_delay_seconds, "retry_delay_seconds", maximum=7 * 24 * 3600
    )
    queue_id = claimed.get("id") if isinstance(claimed, dict) else None
    lease_token = claimed.get("lease_token") if isinstance(claimed, dict) else None
    if isinstance(queue_id, bool) or not isinstance(queue_id, int) or queue_id < 1:
        raise ValueError("A reserva não contém um ID de fila válido.")
    if not isinstance(lease_token, str) or not lease_token:
        raise ValueError("A reserva não contém um token de lease válido.")

    try:
        candidate, job, skip_reasons = _candidate_from_claim(claimed)
        if candidate is None:
            completed = mark_candidate_verification_completed(queue_id, lease_token)
            if completed is None:
                raise RuntimeError("Lease perdido antes de registrar a triagem ignorada.")
            return {
                "status": "skipped",
                "queue_id": queue_id,
                "reasons": skip_reasons,
            }

        # Sem checkers configurados, os cinco critérios permanecem inconclusivos.
        evidence, score, status, reasons = verify_extracted_job(job)
        if score != 0 or status != "review" or any(
            getattr(evidence, field)
            for field in (
                "company_verified", "original_page_verified",
                "application_link_verified", "job_content_verified", "date_verified",
            )
        ):
            raise RuntimeError("Proteção de triagem: evidência positiva inesperada.")

        saved = save_candidate(candidate, evidence)
        if not isinstance(saved, dict) or not isinstance(saved.get("id"), int):
            raise RuntimeError("O repositório não confirmou a persistência da candidata.")

        completed = mark_candidate_verification_completed(queue_id, lease_token)
        if completed is None:
            raise RuntimeError("Lease perdido antes da conclusão da triagem.")

        return {
            "status": "completed",
            "queue_id": queue_id,
            "candidate_id": saved["id"],
            "candidate_status": saved.get("status"),
            "existing_status": saved.get("existing_status"),
            "score": saved.get("score", 0),
            "evidence_status": status,
            "reasons": reasons,
        }

    except Exception as exc:
        error_message = str(exc).strip() or exc.__class__.__name__
        failed = mark_candidate_verification_failed(
            queue_id,
            lease_token,
            error_message[:2000],
            retry_delay_seconds=retry_delay_seconds,
        )
        if failed is None:
            logger.warning(
                "Triagem %s falhou após perder o lease; a fila não foi alterada pelo worker atual.",
                queue_id,
            )
        else:
            logger.warning(
                "Triagem %s falhou; status=%s; motivo=%s",
                queue_id,
                failed.get("status"),
                error_message,
            )
        return {
            "status": "failed",
            "queue_id": queue_id,
            "queue_result": failed,
            "error": error_message[:2000],
        }


def run_worker(
    *,
    batch_size: int = DEFAULT_BATCH_SIZE,
    enqueue_limit: int = DEFAULT_ENQUEUE_LIMIT,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
    retry_delay_seconds: int = DEFAULT_RETRY_DELAY_SECONDS,
    stale_after_seconds: int = DEFAULT_STALE_AFTER_SECONDS,
) -> WorkerSummary:
    """Executa somente um lote finito; nunca inicia sozinho."""
    batch_size = _positive_integer(batch_size, "batch_size", maximum=100)
    enqueue_limit = _positive_integer(enqueue_limit, "enqueue_limit", maximum=5000)
    max_attempts = _positive_integer(max_attempts, "max_attempts", maximum=100)
    lease_seconds = _positive_integer(lease_seconds, "lease_seconds", maximum=86_400)
    retry_delay_seconds = _positive_integer(
        retry_delay_seconds, "retry_delay_seconds", maximum=7 * 24 * 3600
    )
    if (
        isinstance(stale_after_seconds, bool)
        or not isinstance(stale_after_seconds, int)
        or not 0 <= stale_after_seconds <= 7 * 24 * 3600
    ):
        raise ValueError("stale_after_seconds deve ser um inteiro entre 0 e sete dias.")
    if _is_enabled(os.getenv("PUBLISHING_ENABLED")):
        raise RuntimeError("Triagem interrompida: PUBLISHING_ENABLED deve permanecer false.")

    init_db()
    summary = WorkerSummary()
    summary.recovered = recover_interrupted_candidate_verifications(
        stale_after_seconds=stale_after_seconds
    )
    summary.enqueued = enqueue_pending_candidate_verifications(
        limit=enqueue_limit,
        max_attempts=max_attempts,
    )

    for _ in range(batch_size):
        claimed = claim_next_candidate_verification(lease_seconds=lease_seconds)
        if claimed is None:
            break
        summary.claimed += 1
        outcome = process_claimed_candidate_verification(
            claimed,
            retry_delay_seconds=retry_delay_seconds,
        )
        if outcome["status"] == "completed":
            summary.completed += 1
            summary.created += 1 if outcome.get("candidate_status") != "duplicate" else 0
            summary.duplicates += 1 if outcome.get("candidate_status") == "duplicate" else 0
            summary.candidate_ids.append(outcome["candidate_id"])
        elif outcome["status"] == "skipped":
            summary.completed += 1
            summary.skipped += 1
            logger.info(
                "Extração da fila %s não virou candidata: %s",
                outcome["queue_id"],
                "; ".join(outcome["reasons"]),
            )
        else:
            summary.failed += 1

    logger.info(
        "Triagem concluída: recuperadas=%d enfileiradas=%d reservadas=%d "
        "processadas=%d criadas=%d duplicadas=%d ignoradas=%d falhas=%d",
        summary.recovered, summary.enqueued, summary.claimed,
        summary.completed, summary.created, summary.duplicates,
        summary.skipped, summary.failed,
    )
    logger.info("Aprovação automática: DESATIVADA | Publicação: DESATIVADA")
    return summary


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Envia extrações completas para triagem humana sem aprovação automática."
    )
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    parser.add_argument("--enqueue-limit", type=int, default=DEFAULT_ENQUEUE_LIMIT)
    parser.add_argument("--max-attempts", type=int, default=DEFAULT_MAX_ATTEMPTS)
    parser.add_argument("--lease-seconds", type=int, default=DEFAULT_LEASE_SECONDS)
    parser.add_argument("--retry-delay-seconds", type=int, default=DEFAULT_RETRY_DELAY_SECONDS)
    parser.add_argument("--stale-after-seconds", type=int, default=DEFAULT_STALE_AFTER_SECONDS)
    parser.add_argument("--log-level", default="INFO")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    level = getattr(logging, str(args.log_level).upper(), None)
    if not isinstance(level, int):
        parser.error("--log-level inválido.")
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        summary = run_worker(
            batch_size=args.batch_size,
            enqueue_limit=args.enqueue_limit,
            max_attempts=args.max_attempts,
            lease_seconds=args.lease_seconds,
            retry_delay_seconds=args.retry_delay_seconds,
            stale_after_seconds=args.stale_after_seconds,
        )
    except (ValueError, RuntimeError) as exc:
        logger.error("Worker não executado: %s", exc)
        return 2

    print(
        "RESUMO DA TRIAGEM: "
        f"reservadas={summary.claimed}, processadas={summary.completed}, "
        f"candidatas_novas={summary.created}, duplicadas={summary.duplicates}, "
        f"ignoradas={summary.skipped}, falhas={summary.failed}"
    )
    print("Evidências positivas atribuídas automaticamente: 0")
    print("Aprovação automática: DESATIVADA")
    print("Publicação automática: DESATIVADA")
    return 1 if summary.failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
