"""Persistent repository for Busca Vagas — Robô 2.

The repository keeps raw discoveries, extraction work, intermediate extracted
records and manually reviewed candidates separate. It performs no network
requests and never enables sources or publishes opportunities.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import sqlite3
from contextlib import contextmanager
from dataclasses import asdict, is_dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from app.models import (
    CandidateEvidence,
    CandidateIn,
    ExtractedJobData,
    EvidenceRecord,
    SourceCreate,
)
from app.scoring import score_candidate
from app.discovery_quality import assess_extraction_eligibility


DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
DB_PATH = Path(os.getenv("DATABASE_PATH", "./data/staging.db"))

# Identificador fixo para serializar as migrações no PostgreSQL.
MIGRATION_LOCK_ID = 731202611

TRACKING_KEYS = {
    "fbclid", "gclid", "dclid", "msclkid", "ref", "referrer"
}

CANDIDATE_STATUSES = {"approved", "review", "rejected"}
EXTRACTION_STATUSES = {"pending", "running", "completed", "failed"}
EXTRACTED_JOB_STATUSES = {"incomplete", "complete"}
VERIFICATION_QUEUE_STATUSES = {"pending", "running", "completed", "failed"}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _positive_integer(value, name: str, *, maximum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} deve ser um inteiro positivo.")
    if maximum is not None and value > maximum:
        raise ValueError(f"{name} não pode ultrapassar {maximum}.")
    return value


def normalize_job_url(value: str) -> str:
    """Valida e normaliza URLs, removendo rastreadores e fragmentos."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("URL original inválida.")

    value = value.strip()
    if any(
        char.isspace() or ord(char) < 32 or ord(char) == 127
        for char in value
    ):
        raise ValueError(
            "URL original contém espaços ou caracteres de controle."
        )
    if "\\" in value:
        raise ValueError("URL original contém barras inválidas.")

    try:
        parts = urlsplit(value)
        scheme = parts.scheme.lower()
        hostname = (parts.hostname or "").lower()
        port = parts.port
    except ValueError as exc:
        raise ValueError("URL original malformada.") from exc

    if scheme not in {"http", "https"} or not hostname:
        raise ValueError("URL original sem hostname válido.")
    if parts.username is not None or parts.password is not None:
        raise ValueError("URL original não pode conter credenciais.")
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("Porta inválida na URL original.")

    if ":" in hostname:
        if not parts.netloc.startswith("["):
            raise ValueError("Endereço IPv6 inválido na URL original.")
        hostname = f"[{hostname}]"
    else:
        try:
            hostname = hostname.encode("idna").decode("ascii")
        except UnicodeError as exc:
            raise ValueError(
                "Hostname inválido na URL original."
            ) from exc

        if len(hostname) > 253:
            raise ValueError("Hostname excede o tamanho permitido.")

        labels = hostname.rstrip(".").split(".")
        if not labels or any(
            not label
            or len(label) > 63
            or label.startswith("-")
            or label.endswith("-")
            or not all(char.isalnum() or char == "-" for char in label)
            for label in labels
        ):
            raise ValueError("Hostname inválido na URL original.")

    if port is not None and not (
        (scheme == "https" and port == 443)
        or (scheme == "http" and port == 80)
    ):
        netloc = f"{hostname}:{port}"
    else:
        netloc = hostname

    path = parts.path or "/"
    if path != "/":
        path = path.rstrip("/") or "/"

    query_items = []
    for key, val in parse_qsl(parts.query, keep_blank_values=True):
        lowered = key.lower()
        if lowered.startswith("utm_") or lowered in TRACKING_KEYS:
            continue
        query_items.append((key, val))

    query = urlencode(sorted(query_items))
    return urlunsplit((scheme, netloc, path, query, ""))


def _convert_sql_placeholders(sql: str) -> str:
    """Converte placeholders ? para %s sem alterar literais ou comentários."""
    result = []
    index = 0
    length = len(sql)
    state = "normal"
    dollar_delimiter = None
    block_comment_depth = 0

    while index < length:
        char = sql[index]
        next_char = sql[index + 1] if index + 1 < length else ""

        if state == "normal":
            if char == "'":
                result.append(char)
                state = "single_quote"
                index += 1
                continue
            if char == '"':
                result.append(char)
                state = "double_quote"
                index += 1
                continue
            if char == "-" and next_char == "-":
                result.append("--")
                state = "line_comment"
                index += 2
                continue
            if char == "/" and next_char == "*":
                result.append("/*")
                state = "block_comment"
                block_comment_depth = 1
                index += 2
                continue
            if char == "$":
                match = re.match(
                    r"\$[A-Za-z_][A-Za-z0-9_]*\$|\$\$",
                    sql[index:],
                )
                if match:
                    dollar_delimiter = match.group(0)
                    result.append(dollar_delimiter)
                    state = "dollar_quote"
                    index += len(dollar_delimiter)
                    continue
            result.append("%s" if char == "?" else char)
            index += 1
            continue

        if state == "single_quote":
            result.append(char)
            if char == "'" and next_char == "'":
                result.append(next_char)
                index += 2
                continue
            if char == "'":
                state = "normal"
            index += 1
            continue

        if state == "double_quote":
            result.append(char)
            if char == '"' and next_char == '"':
                result.append(next_char)
                index += 2
                continue
            if char == '"':
                state = "normal"
            index += 1
            continue

        if state == "line_comment":
            result.append(char)
            if char == "\n":
                state = "normal"
            index += 1
            continue

        if state == "block_comment":
            if char == "/" and next_char == "*":
                result.append("/*")
                block_comment_depth += 1
                index += 2
                continue
            if char == "*" and next_char == "/":
                result.append("*/")
                block_comment_depth -= 1
                index += 2
                if block_comment_depth == 0:
                    state = "normal"
                continue
            result.append(char)
            index += 1
            continue

        if state == "dollar_quote":
            if sql.startswith(dollar_delimiter, index):
                result.append(dollar_delimiter)
                index += len(dollar_delimiter)
                dollar_delimiter = None
                state = "normal"
                continue
            result.append(char)
            index += 1
            continue

    return "".join(result)


def connect():
    """Conecta ao PostgreSQL configurado ou ao SQLite local."""
    if DATABASE_URL:
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as exc:
            raise RuntimeError(
                "Driver PostgreSQL ausente. Instale psycopg[binary]."
            ) from exc
        return psycopg.connect(
            DATABASE_URL,
            sslmode="require",
            connect_timeout=10,
            row_factory=dict_row,
        )

    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 30000")
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _validate_timeout_ms(value, name: str):
    if value is None:
        return None
    return _positive_integer(value, name)


@contextmanager
def db_session(
    immediate: bool = False,
    *,
    statement_timeout_ms: int | None = None,
    lock_timeout_ms: int | None = None,
):
    """Garante transação e fechamento; limites PostgreSQL são locais à transação."""
    statement_timeout_ms = _validate_timeout_ms(
        statement_timeout_ms, "statement_timeout_ms"
    )
    lock_timeout_ms = _validate_timeout_ms(lock_timeout_ms, "lock_timeout_ms")
    conn = connect()
    try:
        if not DATABASE_URL and immediate:
            conn.execute("BEGIN IMMEDIATE")
        with conn:
            if DATABASE_URL:
                if statement_timeout_ms is not None:
                    conn.execute(
                        "SELECT set_config('statement_timeout', %s, true)",
                        (f"{statement_timeout_ms}ms",),
                    )
                if lock_timeout_ms is not None:
                    conn.execute(
                        "SELECT set_config('lock_timeout', %s, true)",
                        (f"{lock_timeout_ms}ms",),
                    )
            yield conn
    finally:
        conn.close()


def execute(conn, sql, params=()):
    """Compatibiliza placeholders SQLite e PostgreSQL."""
    if DATABASE_URL:
        sql = _convert_sql_placeholders(sql)
    return conn.execute(sql, params)


def _get_table_columns(conn, table_name: str) -> set[str]:
    if table_name not in {"candidates", "sources", "extraction_queue"}:
        raise ValueError("Tabela não permitida para inspeção.")
    if DATABASE_URL:
        rows = execute(
            conn,
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_schema = current_schema() AND table_name = ?
            """,
            (table_name,),
        ).fetchall()
        return {row["column_name"] for row in rows}
    rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
    return {row["name"] for row in rows}


def _ensure_column(
    conn,
    table_name: str,
    column_name: str,
    column_definition: str,
):
    allowed_columns = {
        "candidates": {"normalized_url", "evidence_json"},
        "sources": {"official_site_url", "authorization_evidence_url"},
        "extraction_queue": {"normalized_url"},
    }
    if column_name not in allowed_columns.get(table_name, set()):
        raise ValueError("Coluna não permitida para migração.")
    if column_name in _get_table_columns(conn, table_name):
        return
    if DATABASE_URL:
        conn.execute(
            f"ALTER TABLE {table_name} ADD COLUMN IF NOT EXISTS "
            f"{column_name} {column_definition}"
        )
    else:
        conn.execute(
            f"ALTER TABLE {table_name} ADD COLUMN "
            f"{column_name} {column_definition}"
        )


def _json_dumps(value) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _json_load(value, *, context: str):
    try:
        return json.loads(value or "{}")
    except (TypeError, ValueError) as exc:
        raise RuntimeError(f"JSON inválido ou corrompido: {context}.") from exc


def serialize_source(row):
    if row is None:
        return None
    result = dict(row)
    result["enabled"] = bool(result["enabled"])
    return result


def _serialize_discovery_payload(result) -> str:
    if hasattr(result, "model_dump"):
        payload = result.model_dump(mode="json")
    elif is_dataclass(result) and not isinstance(result, type):
        payload = asdict(result)
    elif isinstance(result, dict):
        payload = result
    elif hasattr(result, "__dict__"):
        payload = vars(result)
    else:
        raise TypeError("Formato de resultado de descoberta não suportado.")
    try:
        return _json_dumps(payload)
    except (TypeError, ValueError, OverflowError, RecursionError) as exc:
        raise ValueError(
            "Não foi possível serializar o resultado bruto."
        ) from exc


def _create_candidate_and_source_tables(conn):
    if DATABASE_URL:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS candidates (
                id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                title TEXT NOT NULL,
                company TEXT NOT NULL,
                location TEXT,
                mode TEXT NOT NULL,
                source_name TEXT NOT NULL,
                source_url TEXT NOT NULL,
                original_job_url TEXT NOT NULL,
                normalized_url TEXT,
                application_url TEXT,
                score INTEGER NOT NULL,
                status TEXT NOT NULL
                    CHECK(status IN ('approved', 'review', 'rejected')),
                reasons_json TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                evidence_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS sources (
                source_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                source_type TEXT NOT NULL,
                base_url TEXT NOT NULL,
                official_site_url TEXT,
                authorization_evidence_url TEXT,
                "authorization" TEXT NOT NULL,
                enabled BOOLEAN NOT NULL DEFAULT FALSE,
                notes TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)
    else:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS candidates (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                company TEXT NOT NULL,
                location TEXT,
                mode TEXT NOT NULL,
                source_name TEXT NOT NULL,
                source_url TEXT NOT NULL,
                original_job_url TEXT NOT NULL,
                normalized_url TEXT,
                application_url TEXT,
                score INTEGER NOT NULL,
                status TEXT NOT NULL
                    CHECK(status IN ('approved', 'review', 'rejected')),
                reasons_json TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                evidence_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS sources (
                source_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                source_type TEXT NOT NULL,
                base_url TEXT NOT NULL,
                official_site_url TEXT,
                authorization_evidence_url TEXT,
                "authorization" TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 0,
                notes TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)


def _create_discovery_tables(conn):
    if DATABASE_URL:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS discovery_results (
                id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                municipality_code TEXT NOT NULL,
                municipality_name TEXT NOT NULL,
                state TEXT NOT NULL,
                category TEXT NOT NULL,
                query TEXT NOT NULL,
                normalized_url TEXT NOT NULL,
                result_json TEXT NOT NULL,
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                UNIQUE (municipality_code, category, query, normalized_url)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS discovery_result_history (
                id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                discovery_result_id BIGINT NOT NULL,
                previous_result_json TEXT NOT NULL,
                previous_last_seen_at TEXT NOT NULL,
                archived_at TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS extraction_queue (
                id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                discovery_result_id BIGINT NOT NULL UNIQUE,
                normalized_url TEXT,
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK(status IN ('pending', 'running', 'completed', 'failed')),
                attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts >= 0),
                max_attempts INTEGER NOT NULL DEFAULT 5 CHECK(max_attempts >= 1),
                available_at TEXT NOT NULL,
                lease_token TEXT,
                lease_expires_at TEXT,
                last_error TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                completed_at TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS extracted_jobs (
                id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                normalized_url TEXT NOT NULL UNIQUE,
                page_url TEXT NOT NULL,
                canonical_url TEXT,
                job_url TEXT,
                identifier TEXT,
                discovery_result_id BIGINT,
                source_name TEXT,
                source_url TEXT,
                status TEXT NOT NULL
                    CHECK(status IN ('incomplete', 'complete')),
                extraction_json TEXT NOT NULL,
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS extracted_job_discoveries (
                extracted_job_id BIGINT NOT NULL
                    REFERENCES extracted_jobs(id) ON DELETE CASCADE,
                discovery_result_id BIGINT NOT NULL
                    REFERENCES discovery_results(id) ON DELETE CASCADE,
                first_seen_at TEXT NOT NULL,
                PRIMARY KEY (extracted_job_id, discovery_result_id)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS candidate_verification_queue (
                id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                extracted_job_id BIGINT NOT NULL UNIQUE
                    REFERENCES extracted_jobs(id) ON DELETE CASCADE,
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK(status IN ('pending', 'running', 'completed', 'failed')),
                attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts >= 0),
                max_attempts INTEGER NOT NULL DEFAULT 5 CHECK(max_attempts >= 1),
                available_at TEXT NOT NULL,
                lease_token TEXT,
                lease_expires_at TEXT,
                last_error TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                completed_at TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS official_vacancy_listings (
                id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                source_key TEXT NOT NULL UNIQUE,
                source_name TEXT NOT NULL,
                source_url TEXT NOT NULL,
                document_url TEXT NOT NULL,
                publication_date TEXT,
                municipality_name TEXT NOT NULL,
                state TEXT NOT NULL,
                title TEXT NOT NULL,
                quantity INTEGER NOT NULL CHECK(quantity >= 1),
                workplace TEXT,
                contract_type TEXT,
                salary TEXT,
                education TEXT,
                experience TEXT,
                status TEXT NOT NULL DEFAULT 'review'
                    CHECK(status IN ('review', 'stale')),
                payload_json TEXT NOT NULL,
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)
    else:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS discovery_results (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                municipality_code TEXT NOT NULL,
                municipality_name TEXT NOT NULL,
                state TEXT NOT NULL,
                category TEXT NOT NULL,
                query TEXT NOT NULL,
                normalized_url TEXT NOT NULL,
                result_json TEXT NOT NULL,
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                UNIQUE (municipality_code, category, query, normalized_url)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS discovery_result_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                discovery_result_id INTEGER NOT NULL,
                previous_result_json TEXT NOT NULL,
                previous_last_seen_at TEXT NOT NULL,
                archived_at TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS extraction_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                discovery_result_id INTEGER NOT NULL UNIQUE,
                normalized_url TEXT,
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK(status IN ('pending', 'running', 'completed', 'failed')),
                attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts >= 0),
                max_attempts INTEGER NOT NULL DEFAULT 5 CHECK(max_attempts >= 1),
                available_at TEXT NOT NULL,
                lease_token TEXT,
                lease_expires_at TEXT,
                last_error TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                completed_at TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS extracted_jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                normalized_url TEXT NOT NULL UNIQUE,
                page_url TEXT NOT NULL,
                canonical_url TEXT,
                job_url TEXT,
                identifier TEXT,
                discovery_result_id INTEGER,
                source_name TEXT,
                source_url TEXT,
                status TEXT NOT NULL CHECK(status IN ('incomplete', 'complete')),
                extraction_json TEXT NOT NULL,
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS extracted_job_discoveries (
                extracted_job_id INTEGER NOT NULL
                    REFERENCES extracted_jobs(id) ON DELETE CASCADE,
                discovery_result_id INTEGER NOT NULL
                    REFERENCES discovery_results(id) ON DELETE CASCADE,
                first_seen_at TEXT NOT NULL,
                PRIMARY KEY (extracted_job_id, discovery_result_id)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS candidate_verification_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                extracted_job_id INTEGER NOT NULL UNIQUE
                    REFERENCES extracted_jobs(id) ON DELETE CASCADE,
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK(status IN ('pending', 'running', 'completed', 'failed')),
                attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts >= 0),
                max_attempts INTEGER NOT NULL DEFAULT 5 CHECK(max_attempts >= 1),
                available_at TEXT NOT NULL,
                lease_token TEXT,
                lease_expires_at TEXT,
                last_error TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                completed_at TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS official_vacancy_listings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_key TEXT NOT NULL UNIQUE,
                source_name TEXT NOT NULL,
                source_url TEXT NOT NULL,
                document_url TEXT NOT NULL,
                publication_date TEXT,
                municipality_name TEXT NOT NULL,
                state TEXT NOT NULL,
                title TEXT NOT NULL,
                quantity INTEGER NOT NULL CHECK(quantity >= 1),
                workplace TEXT,
                contract_type TEXT,
                salary TEXT,
                education TEXT,
                experience TEXT,
                status TEXT NOT NULL DEFAULT 'review'
                    CHECK(status IN ('review', 'stale')),
                payload_json TEXT NOT NULL,
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)

    indexes = (
        "CREATE INDEX IF NOT EXISTS ix_discovery_results_municipality "
        "ON discovery_results(municipality_code)",
        "CREATE INDEX IF NOT EXISTS ix_discovery_results_state "
        "ON discovery_results(state)",
        "CREATE INDEX IF NOT EXISTS ix_discovery_history_result "
        "ON discovery_result_history(discovery_result_id, id)",
        "CREATE INDEX IF NOT EXISTS ix_extraction_queue_pending "
        "ON extraction_queue(status, available_at, id)",
        "CREATE INDEX IF NOT EXISTS ix_extraction_queue_lease "
        "ON extraction_queue(status, lease_expires_at)",
        "CREATE INDEX IF NOT EXISTS ix_extracted_jobs_status "
        "ON extracted_jobs(status, last_seen_at)",
        "CREATE INDEX IF NOT EXISTS ix_extracted_job_discoveries_discovery "
        "ON extracted_job_discoveries(discovery_result_id, extracted_job_id)",
        "CREATE INDEX IF NOT EXISTS ix_candidate_verification_pending "
        "ON candidate_verification_queue(status, available_at, id)",
        "CREATE INDEX IF NOT EXISTS ix_candidate_verification_lease "
        "ON candidate_verification_queue(status, lease_expires_at)",
        "CREATE INDEX IF NOT EXISTS ix_official_vacancy_listings_location "
        "ON official_vacancy_listings(state, municipality_name, status)",
        "CREATE INDEX IF NOT EXISTS ix_official_vacancy_listings_date "
        "ON official_vacancy_listings(publication_date, last_seen_at)",
    )
    for statement in indexes:
        conn.execute(statement)


def init_db():
    """Cria e atualiza tabelas sem apagar registros; migrações são serializadas."""
    with db_session(immediate=True) as conn:
        if DATABASE_URL:
            conn.execute(
                "SELECT pg_advisory_xact_lock(%s)", (MIGRATION_LOCK_ID,)
            )

        _create_candidate_and_source_tables(conn)
        _ensure_column(conn, "candidates", "normalized_url", "TEXT")
        _ensure_column(
            conn, "candidates", "evidence_json", "TEXT NOT NULL DEFAULT '{}'"
        )
        _ensure_column(conn, "sources", "official_site_url", "TEXT")
        _ensure_column(
            conn, "sources", "authorization_evidence_url", "TEXT"
        )

        rows = execute(
            conn,
            """
            SELECT id, original_job_url
            FROM candidates
            WHERE normalized_url IS NULL OR normalized_url = ''
            ORDER BY id
            """,
        ).fetchall()
        for row in rows:
            try:
                normalized = normalize_job_url(row["original_job_url"])
            except ValueError as exc:
                raise RuntimeError(
                    "Migração interrompida: URL original inválida "
                    f"na oportunidade ID {row['id']}. Nenhum registro foi apagado."
                ) from exc
            execute(
                conn,
                "UPDATE candidates SET normalized_url = ? WHERE id = ?",
                (normalized, row["id"]),
            )

        duplicates = execute(
            conn,
            """
            SELECT normalized_url, COUNT(*) AS total
            FROM candidates
            WHERE normalized_url IS NOT NULL AND normalized_url != ''
            GROUP BY normalized_url
            HAVING COUNT(*) > 1
            LIMIT 5
            """,
        ).fetchall()
        if duplicates:
            examples = ", ".join(
                f"{row['normalized_url']} ({row['total']} registros)"
                for row in duplicates
            )
            raise RuntimeError(
                "Migração interrompida: existem URLs normalizadas duplicadas "
                "em candidates. Nenhum registro foi apagado. "
                f"Exemplos: {examples}"
            )

        conn.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS ux_candidates_normalized_url
            ON candidates(normalized_url)
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS ix_sources_enabled ON sources(enabled)
        """)
        _create_discovery_tables(conn)
        _ensure_column(conn, "extraction_queue", "normalized_url", "TEXT")

        # Backfill the normalized source URL for tasks created by older versions.
        pending_url_backfill = execute(
            conn,
            """
            SELECT q.id, d.normalized_url
            FROM extraction_queue q
            JOIN discovery_results d ON d.id = q.discovery_result_id
            WHERE q.normalized_url IS NULL OR q.normalized_url = ''
            ORDER BY q.id
            """,
        ).fetchall()
        for queue_row in pending_url_backfill:
            execute(
                conn,
                "UPDATE extraction_queue SET normalized_url = ? WHERE id = ?",
                (queue_row["normalized_url"], queue_row["id"]),
            )

        # Keep every historical queue row, but suppress duplicate tasks for the
        # same URL before creating the unique index. Completed work has priority,
        # then a running task, then pending, and finally failed.
        duplicate_url_rows = execute(
            conn,
            """
            SELECT normalized_url
            FROM extraction_queue
            WHERE normalized_url IS NOT NULL AND normalized_url != ''
            GROUP BY normalized_url
            HAVING COUNT(*) > 1
            ORDER BY normalized_url
            """,
        ).fetchall()
        migration_now = utc_now()
        for duplicate_url in duplicate_url_rows:
            url = duplicate_url["normalized_url"]
            queue_rows = execute(
                conn,
                """
                SELECT id, status, last_error
                FROM extraction_queue
                WHERE normalized_url = ?
                ORDER BY
                    CASE WHEN last_error LIKE 'Deduplicada por URL;%%' THEN 1 ELSE 0 END,
                    CASE status
                        WHEN 'completed' THEN 0
                        WHEN 'running' THEN 1
                        WHEN 'pending' THEN 2
                        ELSE 3
                    END, id
                """,
                (url,),
            ).fetchall()
            keeper_id = queue_rows[0]["id"]
            for duplicate in queue_rows[1:]:
                execute(
                    conn,
                    """
                    UPDATE extraction_queue
                    SET status = 'completed', lease_token = NULL,
                        lease_expires_at = NULL,
                        last_error = ?,
                        completed_at = COALESCE(completed_at, ?),
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        f"Deduplicada por URL; tarefa principal ID {keeper_id} mantida. "
                        "Descobertas brutas e municípios associados foram preservados.",
                        migration_now,
                        migration_now,
                        duplicate["id"],
                    ),
                )

        conn.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS ux_extraction_queue_normalized_url
            ON extraction_queue(normalized_url)
            WHERE normalized_url IS NOT NULL
              AND normalized_url != ''
              AND status != 'completed'
        """)

        # Recover provenance for intermediate extractions saved before this
        # many-to-many table existed. Social discoveries remain separate.
        execute(
            conn,
            """
            INSERT INTO extracted_job_discoveries (
                extracted_job_id, discovery_result_id, first_seen_at
            )
            SELECT ej.id, d.id, COALESCE(ej.created_at, d.first_seen_at)
            FROM extracted_jobs ej
            JOIN discovery_results d ON d.normalized_url = ej.source_url
            WHERE ej.source_url IS NOT NULL AND ej.source_url != ''
              AND d.category NOT LIKE 'social:%%'
            ON CONFLICT DO NOTHING
            """,
        )
        execute(
            conn,
            """
            INSERT INTO extracted_job_discoveries (
                extracted_job_id, discovery_result_id, first_seen_at
            )
            SELECT ej.id, d.id, COALESCE(ej.created_at, d.first_seen_at)
            FROM extracted_jobs ej
            JOIN discovery_results d ON d.id = ej.discovery_result_id
            WHERE d.category NOT LIKE 'social:%%'
            ON CONFLICT DO NOTHING
            """,
        )


def _validate_municipality_fields(
    municipality_code: str,
    municipality_name: str,
    state: str,
    category: str,
    query: str,
):
    municipality_code = str(municipality_code).strip()
    municipality_name = str(municipality_name).strip()
    state = str(state).strip().upper()
    category = str(category).strip()
    query = str(query).strip()
    if not re.fullmatch(r"\d{7}", municipality_code):
        raise ValueError("Código IBGE do município inválido.")
    if not municipality_name:
        raise ValueError("Nome do município obrigatório.")
    if not re.fullmatch(r"[A-Z]{2}", state):
        raise ValueError("UF inválida.")
    if not category:
        raise ValueError("Categoria da descoberta obrigatória.")
    if not query:
        raise ValueError("Consulta de pesquisa obrigatória.")
    return municipality_code, municipality_name, state, category, query


def save_discovery_result(
    *,
    municipality_code: str,
    municipality_name: str,
    state: str,
    category: str,
    query: str,
    normalized_url: str,
    result,
):
    """Armazena descoberta bruta e arquiva a versão anterior quando ela muda."""
    (
        municipality_code,
        municipality_name,
        state,
        category,
        query,
    ) = _validate_municipality_fields(
        municipality_code, municipality_name, state, category, query
    )
    normalized_url = normalize_job_url(normalized_url)
    result_json = _serialize_discovery_payload(result)
    now = utc_now()

    with db_session(immediate=True) as conn:
        existing = execute(
            conn,
            """
            SELECT id, result_json, last_seen_at
            FROM discovery_results
            WHERE municipality_code = ? AND category = ?
              AND query = ? AND normalized_url = ?
            """ + (" FOR UPDATE" if DATABASE_URL else ""),
            (municipality_code, category, query, normalized_url),
        ).fetchone()

        if existing and existing["result_json"] != result_json:
            execute(
                conn,
                """
                INSERT INTO discovery_result_history (
                    discovery_result_id, previous_result_json,
                    previous_last_seen_at, archived_at
                ) VALUES (?, ?, ?, ?)
                """,
                (
                    existing["id"],
                    existing["result_json"],
                    existing["last_seen_at"],
                    now,
                ),
            )

        cur = execute(
            conn,
            """
            INSERT INTO discovery_results (
                municipality_code, municipality_name, state, category,
                query, normalized_url, result_json, first_seen_at, last_seen_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (municipality_code, category, query, normalized_url)
            DO UPDATE SET
                municipality_name = excluded.municipality_name,
                state = excluded.state,
                result_json = excluded.result_json,
                last_seen_at = excluded.last_seen_at
            RETURNING id
            """,
            (
                municipality_code, municipality_name, state, category,
                query, normalized_url, result_json, now, now,
            ),
        )
        row = cur.fetchone()

    return {
        "id": row["id"],
        "municipality_code": municipality_code,
        "municipality_name": municipality_name,
        "state": state,
        "category": category,
        "query": query,
        "normalized_url": normalized_url,
    }


def list_discovery_results(
    municipality_code: str | None = None,
    state: str | None = None,
    category: str | None = None,
    limit: int = 100,
):
    """Lista descobertas brutas; não as transforma em candidatas."""
    limit = _positive_integer(limit, "limit", maximum=1000)
    conditions = []
    params = []
    if municipality_code is not None:
        code = str(municipality_code).strip()
        if not re.fullmatch(r"\d{7}", code):
            raise ValueError("Código IBGE do município inválido.")
        conditions.append("municipality_code = ?")
        params.append(code)
    if state is not None:
        normalized_state = str(state).strip().upper()
        if not re.fullmatch(r"[A-Z]{2}", normalized_state):
            raise ValueError("UF inválida.")
        conditions.append("state = ?")
        params.append(normalized_state)
    if category is not None:
        if (
            not isinstance(category, str)
            or not category.strip()
            or len(category.strip()) > 80
        ):
            raise ValueError("Categoria de descoberta inválida.")
        conditions.append("category = ?")
        params.append(category.strip())

    sql = "SELECT * FROM discovery_results"
    if conditions:
        sql += " WHERE " + " AND ".join(conditions)
    sql += " ORDER BY last_seen_at DESC, id DESC LIMIT ?"
    params.append(limit)

    with db_session() as conn:
        rows = execute(conn, sql, tuple(params)).fetchall()

    results = []
    for row in rows:
        item = dict(row)
        item["result"] = _json_load(
            item.pop("result_json"),
            context=f"descoberta ID {row['id']}",
        )
        results.append(item)
    return results


def list_discovery_history(discovery_result_id: int, limit: int = 100):
    """Consulta versões anteriores arquivadas de uma descoberta."""
    _positive_integer(discovery_result_id, "discovery_result_id")
    limit = _positive_integer(limit, "limit", maximum=1000)
    with db_session() as conn:
        rows = execute(
            conn,
            """
            SELECT * FROM discovery_result_history
            WHERE discovery_result_id = ?
            ORDER BY id DESC LIMIT ?
            """,
            (discovery_result_id, limit),
        ).fetchall()
    results = []
    for row in rows:
        item = dict(row)
        item["previous_result"] = _json_load(
            item.pop("previous_result_json"),
            context=f"histórico da descoberta ID {discovery_result_id}",
        )
        results.append(item)
    return results


# ---------------------------------------------------------------------------
# Fila persistente de extração
# ---------------------------------------------------------------------------


def _extraction_eligibility_for_row(row):
    """Avalia uma descoberta sem gravar sinais ou alterar o registro bruto."""
    discovery = dict(row)
    result_json = discovery.pop("result_json", "{}")
    discovery["result"] = _json_load(
        result_json,
        context=f"descoberta ID {discovery.get('id', 'desconhecida')}",
    )
    return assess_extraction_eligibility(discovery)


def enqueue_extraction(
    discovery_result_id: int,
    *,
    max_attempts: int = 5,
):
    """Enfileira uma descoberta elegível; chamadas repetidas são idempotentes.

    A chamada explícita não é um atalho para ignorar os filtros: páginas
    genéricas, notícias, grupos sociais, vagas antigas e localidades ambíguas
    precisam permanecer fora da leitura automática.
    """
    _positive_integer(discovery_result_id, "discovery_result_id")
    _positive_integer(max_attempts, "max_attempts", maximum=100)
    now = utc_now()

    with db_session(immediate=True) as conn:
        exists = execute(
            conn,
            """
            SELECT id, municipality_name, state, category, normalized_url,
                   result_json
            FROM discovery_results WHERE id = ?
            """,
            (discovery_result_id,),
        ).fetchone()
        if not exists:
            raise ValueError("Resultado de descoberta não encontrado.")
        if str(exists["category"]).startswith("social:"):
            raise ValueError(
                "Descobertas de redes sociais ficam em revisão separada e "
                "não podem entrar na extração automática de páginas."
            )
        eligibility = _extraction_eligibility_for_row(exists)
        if not eligibility["eligible"]:
            reason = "; ".join(eligibility["reasons"])
            raise ValueError(
                "Descoberta não elegível para extração automática: " + reason
            )

        # A page discovered for different municipalities still gets one fetch.
        row = execute(
            conn,
            """
            SELECT * FROM extraction_queue
            WHERE normalized_url = ?
            ORDER BY id
            LIMIT 1
            """,
            (exists["normalized_url"],),
        ).fetchone()
        if not row:
            execute(
                conn,
                """
                INSERT INTO extraction_queue (
                    discovery_result_id, normalized_url, status, attempts,
                    max_attempts, available_at, created_at, updated_at
                ) VALUES (?, ?, 'pending', 0, ?, ?, ?, ?)
                ON CONFLICT DO NOTHING
                """,
                (discovery_result_id, exists["normalized_url"], max_attempts, now, now, now),
            )
            row = execute(
                conn,
                """
                SELECT * FROM extraction_queue
                WHERE normalized_url = ?
                ORDER BY id
                LIMIT 1
                """,
                (exists["normalized_url"],),
            ).fetchone()
        if not row:
            row = execute(
                conn,
                "SELECT * FROM extraction_queue WHERE discovery_result_id = ?",
                (discovery_result_id,),
            ).fetchone()
        if not row:
            raise RuntimeError("Não foi possível localizar a tarefa de extração por URL.")
    return dict(row)


def enqueue_single_extraction(
    discovery_result_id: int,
    *,
    max_attempts: int = 5,
):
    """Enfileira exatamente uma descoberta sem varrer ou recuperar outras tarefas.

    Este caminho é destinado a execuções manuais controladas. Ele não inicializa
    esquema, não faz varredura de descobertas e recusa qualquer URL que já tenha
    histórico na fila, evitando processar acidentalmente outra descoberta.
    """
    _positive_integer(discovery_result_id, "discovery_result_id")
    _positive_integer(max_attempts, "max_attempts", maximum=100)
    now = utc_now()

    with db_session(
        immediate=True,
        statement_timeout_ms=10_000,
        lock_timeout_ms=5_000,
    ) as conn:
        discovery_lock = " FOR UPDATE" if DATABASE_URL else ""
        discovery = execute(
            conn,
            """
            SELECT id, municipality_name, state, category, normalized_url,
                   result_json, first_seen_at, last_seen_at
            FROM discovery_results WHERE id = ?
            """ + discovery_lock,
            (discovery_result_id,),
        ).fetchone()
        if not discovery:
            raise ValueError("Resultado de descoberta não encontrado.")
        if str(discovery["category"]).startswith("social:"):
            raise ValueError(
                "Descobertas de redes sociais ficam em revisão separada e "
                "não podem entrar na extração automática de páginas."
            )

        eligibility = _extraction_eligibility_for_row(discovery)
        if not eligibility["eligible"]:
            reason = "; ".join(eligibility["reasons"])
            raise ValueError(
                "Descoberta não elegível para extração automática: " + reason
            )

        normalized_url = discovery["normalized_url"]
        queue_lock = " FOR UPDATE" if DATABASE_URL else ""
        existing_rows = execute(
            conn,
            """
            SELECT id, discovery_result_id, normalized_url, status, attempts,
                   max_attempts, available_at, lease_token, lease_expires_at
            FROM extraction_queue
            WHERE discovery_result_id = ? OR normalized_url = ?
            ORDER BY id
            """ + queue_lock,
            (discovery_result_id, normalized_url),
        ).fetchall()

        if existing_rows:
            if len(existing_rows) != 1:
                raise ValueError(
                    "A URL já possui múltiplos registros na fila; execução "
                    "controlada recusada para evitar duplicidade."
                )
            existing = dict(existing_rows[0])
            if (
                existing["discovery_result_id"] != discovery_result_id
                or existing["normalized_url"] != normalized_url
            ):
                raise ValueError(
                    "A URL já está associada a outra descoberta; execução "
                    "controlada recusada."
                )
            if existing["attempts"] >= existing["max_attempts"]:
                raise ValueError("A tarefa específica já atingiu o limite de tentativas.")
            if existing["status"] != "pending":
                raise ValueError(
                    "A tarefa específica não está pendente "
                    f"(status atual: {existing['status']})."
                )
            if existing["lease_token"] or existing["lease_expires_at"]:
                raise ValueError("A tarefa específica possui lease ativo.")
            if existing["available_at"] > now:
                raise ValueError(
                    "A tarefa específica está aguardando o intervalo de nova tentativa."
                )
            return {**existing, "created": False}

        inserted = execute(
            conn,
            """
            INSERT INTO extraction_queue (
                discovery_result_id, normalized_url, status, attempts,
                max_attempts, available_at, created_at, updated_at
            ) VALUES (?, ?, 'pending', 0, ?, ?, ?, ?)
            ON CONFLICT DO NOTHING
            RETURNING id, discovery_result_id, normalized_url, status, attempts,
                      max_attempts, available_at, lease_token, lease_expires_at
            """,
            (discovery_result_id, normalized_url, max_attempts, now, now, now),
        ).fetchone()
        if not inserted:
            raise ValueError(
                "A URL foi enfileirada simultaneamente por outra execução; "
                "nenhuma tarefa foi reservada."
            )
        return {**dict(inserted), "created": True}


def enqueue_pending_extractions(
    limit: int = 500,
    *,
    max_attempts: int = 5,
):
    """Enfileira somente descobertas recentes e elegíveis, com varredura limitada.

    A seleção percorre descobertas vistas mais recentemente primeiro para
    priorizar resultados recém-atualizados. O limite controla quantas páginas
    são enfileiradas; a
    varredura de triagem nunca ultrapassa 5.000 descobertas por execução.
    """
    limit = _positive_integer(limit, "limit", maximum=5000)
    _positive_integer(max_attempts, "max_attempts", maximum=100)
    now = utc_now()
    scan_limit = min(max(limit * 20, 500), 5000)
    scan_batch_size = 250
    scanned = 0
    inserted_count = 0
    cursor_last_seen = None
    cursor_id = None

    with db_session(
        immediate=True,
        statement_timeout_ms=10_000,
        lock_timeout_ms=5_000,
    ) as conn:
        while inserted_count < limit and scanned < scan_limit:
            remaining = min(scan_batch_size, scan_limit - scanned)
            cursor_filter = (
                " AND (d.last_seen_at < ? OR (d.last_seen_at = ? AND d.id < ?))"
                if cursor_last_seen is not None else ""
            )
            params = (
                [cursor_last_seen, cursor_last_seen, cursor_id]
                if cursor_last_seen is not None else []
            )
            params.append(remaining)
            lock_clause = " FOR UPDATE OF d SKIP LOCKED" if DATABASE_URL else ""
            rows = execute(
                conn,
                """
                SELECT d.id, d.municipality_name, d.state, d.category,
                       d.normalized_url, d.result_json, d.last_seen_at
                FROM discovery_results d
                LEFT JOIN extraction_queue q ON q.discovery_result_id = d.id
                WHERE q.id IS NULL
                  AND d.category NOT LIKE 'social:%%'
                  AND NOT EXISTS (
                      SELECT 1
                      FROM extraction_queue existing_q
                      WHERE existing_q.normalized_url = d.normalized_url
                  )
                """ + cursor_filter + " ORDER BY d.last_seen_at DESC, d.id DESC LIMIT ?" + lock_clause,
                tuple(params),
            ).fetchall()
            if not rows:
                break

            scanned += len(rows)
            cursor_last_seen = rows[-1]["last_seen_at"]
            cursor_id = rows[-1]["id"]
            for row in rows:
                try:
                    eligibility = _extraction_eligibility_for_row(row)
                except (TypeError, ValueError, KeyError):
                    # Descoberta malformada permanece armazenada para auditoria,
                    # mas não é convertida em uma requisição de rede.
                    continue
                if not eligibility["eligible"]:
                    continue

                inserted = execute(
                    conn,
                    """
                    INSERT INTO extraction_queue (
                        discovery_result_id, normalized_url, status, attempts,
                        max_attempts, available_at, created_at, updated_at
                    ) VALUES (?, ?, 'pending', 0, ?, ?, ?, ?)
                    ON CONFLICT DO NOTHING
                    RETURNING id
                    """,
                    (row["id"], row["normalized_url"], max_attempts, now, now, now),
                ).fetchone()
                if inserted:
                    inserted_count += 1
                    if inserted_count >= limit:
                        break

    return inserted_count


def claim_next_extraction(
    *,
    lease_seconds: int = 300,
    discovery_result_id: int | None = None,
):
    """Reserva somente tarefas ainda elegíveis no instante da execução.

    A revalidação protege também tarefas antigas já presentes na fila antes
    de uma mudança nas regras de classificação. Descobertas bloqueadas são
    marcadas como failed, sem incrementar tentativas nem apagar o histórico
    bruto; o worker continua procurando a próxima tarefa elegível.
    """
    lease_seconds = _positive_integer(
        lease_seconds, "lease_seconds", maximum=86_400
    )
    if discovery_result_id is not None:
        _positive_integer(discovery_result_id, "discovery_result_id")
    now_dt = datetime.now(timezone.utc)
    now = now_dt.isoformat()
    expires_at = (now_dt + timedelta(seconds=lease_seconds)).isoformat()
    token = secrets.token_urlsafe(32)
    max_invalid_to_skip = 100

    with db_session(
        immediate=True,
        statement_timeout_ms=10_000,
        lock_timeout_ms=5_000,
    ) as conn:
        lock_clause = " FOR UPDATE OF q SKIP LOCKED" if DATABASE_URL else ""
        for _ in range(max_invalid_to_skip):
            discovery_filter = (
                " AND q.discovery_result_id = ?"
                if discovery_result_id is not None else ""
            )
            query_params = (now, discovery_result_id) if discovery_result_id is not None else (now,)
            row = execute(
                conn,
                """
                SELECT
                    q.id, q.discovery_result_id, q.attempts, q.max_attempts,
                    q.last_error,
                    d.id AS source_discovery_id,
                    d.municipality_code, d.municipality_name, d.state,
                    d.category, d.query, d.normalized_url, d.result_json,
                    d.first_seen_at, d.last_seen_at
                FROM extraction_queue q
                LEFT JOIN discovery_results d
                    ON d.id = q.discovery_result_id
                WHERE q.status = 'pending' AND q.available_at <= ?
                  AND q.attempts < q.max_attempts
                """ + discovery_filter + """
                ORDER BY q.available_at ASC, q.id ASC
                LIMIT 1
                """ + lock_clause,
                query_params,
            ).fetchone()
            if not row:
                return None

            blocked_reason = None
            if row["source_discovery_id"] is None:
                blocked_reason = "Resultado de descoberta não encontrado."
            else:
                discovery_row = {
                    "id": row["source_discovery_id"],
                    "municipality_code": row["municipality_code"],
                    "municipality_name": row["municipality_name"],
                    "state": row["state"],
                    "category": row["category"],
                    "query": row["query"],
                    "normalized_url": row["normalized_url"],
                    "result_json": row["result_json"],
                    "first_seen_at": row["first_seen_at"],
                    "last_seen_at": row["last_seen_at"],
                }
                try:
                    eligibility = _extraction_eligibility_for_row(discovery_row)
                    if not eligibility["eligible"]:
                        blocked_reason = "; ".join(eligibility["reasons"])
                except (TypeError, ValueError, KeyError, RuntimeError) as exc:
                    blocked_reason = f"Descoberta inválida para extração: {exc}"

            if blocked_reason:
                blocked_message = (
                    "Bloqueada antes da leitura por revalidação de elegibilidade: "
                    + blocked_reason
                )
                previous_error = row["last_error"]
                if previous_error:
                    blocked_message = f"{previous_error} | {blocked_message}"
                execute(
                    conn,
                    """
                    UPDATE extraction_queue
                    SET status = 'failed', lease_token = NULL,
                        lease_expires_at = NULL, last_error = ?, updated_at = ?
                    WHERE id = ? AND status = 'pending'
                    """,
                    (blocked_message[:2000], now, row["id"]),
                )
                # A tarefa bloqueada não consome tentativa e não gera acesso web.
                continue

            updated = execute(
                conn,
                """
                UPDATE extraction_queue
                SET status = 'running', attempts = attempts + 1,
                    lease_token = ?, lease_expires_at = ?,
                    last_error = NULL, updated_at = ?
                WHERE id = ? AND status = 'pending'
                RETURNING id, discovery_result_id, attempts, max_attempts,
                          lease_token, lease_expires_at
                """,
                (token, expires_at, now, row["id"]),
            ).fetchone()
            if not updated:
                return None

            discovery_data = {
                "id": row["source_discovery_id"],
                "municipality_code": row["municipality_code"],
                "municipality_name": row["municipality_name"],
                "state": row["state"],
                "category": row["category"],
                "query": row["query"],
                "normalized_url": row["normalized_url"],
                "first_seen_at": row["first_seen_at"],
                "last_seen_at": row["last_seen_at"],
                "result": _json_load(
                    row["result_json"],
                    context=f"descoberta ID {row['source_discovery_id']}",
                ),
            }
            return {
                **dict(updated),
                "discovery_result": discovery_data,
            }

    # Limite defensivo: não manter uma transação longa se houver uma fila
    # excepcionalmente grande de itens antigos que precisem ser bloqueados.
    return None


def heartbeat_extraction(
    queue_id: int,
    lease_token: str,
    *,
    lease_seconds: int = 300,
):
    """Renova o lease somente para o worker que ainda possui o token atual."""
    _positive_integer(queue_id, "queue_id")
    _positive_integer(lease_seconds, "lease_seconds", maximum=86_400)
    if not isinstance(lease_token, str) or not lease_token:
        raise ValueError("lease_token obrigatório.")
    now_dt = datetime.now(timezone.utc)
    now = now_dt.isoformat()
    expires = (now_dt + timedelta(seconds=lease_seconds)).isoformat()
    with db_session(immediate=True) as conn:
        row = execute(
            conn,
            """
            UPDATE extraction_queue
            SET lease_expires_at = ?, updated_at = ?
            WHERE id = ? AND status = 'running' AND lease_token = ?
            RETURNING id, discovery_result_id, attempts, max_attempts,
                      lease_expires_at
            """,
            (expires, now, queue_id, lease_token),
        ).fetchone()
    return dict(row) if row else None


def mark_extraction_completed(queue_id: int, lease_token: str):
    """Conclui tarefa somente se o token de lease ainda for o atual."""
    _positive_integer(queue_id, "queue_id")
    if not isinstance(lease_token, str) or not lease_token:
        raise ValueError("lease_token obrigatório.")
    now = utc_now()
    with db_session(immediate=True) as conn:
        row = execute(
            conn,
            """
            UPDATE extraction_queue
            SET status = 'completed', lease_token = NULL,
                lease_expires_at = NULL, last_error = NULL,
                completed_at = ?, updated_at = ?
            WHERE id = ? AND status = 'running' AND lease_token = ?
            RETURNING id, discovery_result_id, status, attempts, completed_at
            """,
            (now, now, queue_id, lease_token),
        ).fetchone()
    return dict(row) if row else None


def mark_extraction_failed(
    queue_id: int,
    lease_token: str,
    error: str,
    *,
    retry_delay_seconds: int = 300,
):
    """Registra falha; devolve a tarefa à fila até atingir max_attempts."""
    _positive_integer(queue_id, "queue_id")
    _positive_integer(
        retry_delay_seconds, "retry_delay_seconds", maximum=7 * 24 * 3600
    )
    if not isinstance(lease_token, str) or not lease_token:
        raise ValueError("lease_token obrigatório.")
    if not isinstance(error, str) or not error.strip():
        raise ValueError("Mensagem de erro obrigatória.")
    now_dt = datetime.now(timezone.utc)
    now = now_dt.isoformat()
    available = (now_dt + timedelta(seconds=retry_delay_seconds)).isoformat()
    safe_error = error.strip()[:2000]

    with db_session(immediate=True) as conn:
        current = execute(
            conn,
            """
            SELECT attempts, max_attempts FROM extraction_queue
            WHERE id = ? AND status = 'running' AND lease_token = ?
            """,
            (queue_id, lease_token),
        ).fetchone()
        if not current:
            return None
        next_status = (
            "failed" if current["attempts"] >= current["max_attempts"]
            else "pending"
        )
        row = execute(
            conn,
            """
            UPDATE extraction_queue
            SET status = ?, available_at = ?, lease_token = NULL,
                lease_expires_at = NULL, last_error = ?, updated_at = ?
            WHERE id = ? AND status = 'running' AND lease_token = ?
            RETURNING id, discovery_result_id, status, attempts,
                      max_attempts, available_at, last_error
            """,
            (next_status, available, safe_error, now, queue_id, lease_token),
        ).fetchone()
    return dict(row) if row else None


def recover_interrupted_extractions(*, stale_after_seconds: int = 900):
    """Recupera leases vencidos sem permitir que um worker antigo os conclua."""
    if (
        isinstance(stale_after_seconds, bool)
        or not isinstance(stale_after_seconds, int)
        or stale_after_seconds < 0
        or stale_after_seconds > 7 * 24 * 3600
    ):
        raise ValueError(
            "stale_after_seconds deve ser um inteiro não negativo de até sete dias."
        )
    cutoff = (
        datetime.now(timezone.utc) - timedelta(seconds=stale_after_seconds)
    ).isoformat()
    now = utc_now()
    with db_session(immediate=True) as conn:
        rows = execute(
            conn,
            """
            UPDATE extraction_queue
            SET status = CASE
                    WHEN attempts >= max_attempts THEN 'failed'
                    ELSE 'pending'
                END,
                available_at = ?, lease_token = NULL,
                lease_expires_at = NULL,
                last_error = CASE
                    WHEN last_error IS NULL OR last_error = ''
                    THEN 'Lease expirado; tarefa recuperada.'
                    ELSE substr(last_error || ' | Lease expirado; tarefa recuperada.', 1, 2000)
                END,
                updated_at = ?
            WHERE status = 'running'
              AND (
                    (lease_expires_at IS NOT NULL AND lease_expires_at <= ?)
                    OR (lease_expires_at IS NULL AND updated_at <= ?)
              )
            RETURNING id
            """,
            (now, now, now, cutoff),
        ).fetchall()
    return len(rows)


def list_extraction_queue(
    status: str | None = None,
    limit: int = 100,
):
    """Lista tarefas da fila sem expor tokens de lease."""
    limit = _positive_integer(limit, "limit", maximum=1000)
    if status is not None and status not in EXTRACTION_STATUSES:
        raise ValueError("Status de extração inválido.")
    with db_session() as conn:
        if status:
            rows = execute(
                conn,
                """
                SELECT id, discovery_result_id, normalized_url, status,
                       attempts, max_attempts, available_at, lease_expires_at, last_error,
                       created_at, updated_at, completed_at
                FROM extraction_queue WHERE status = ?
                ORDER BY id DESC LIMIT ?
                """,
                (status, limit),
            ).fetchall()
        else:
            rows = execute(
                conn,
                """
                SELECT id, discovery_result_id, normalized_url, status,
                       attempts, max_attempts, available_at, lease_expires_at, last_error,
                       created_at, updated_at, completed_at
                FROM extraction_queue ORDER BY id DESC LIMIT ?
                """,
                (limit,),
            ).fetchall()
    return [dict(row) for row in rows]


# ---------------------------------------------------------------------------
# Armazenamento intermediário de extrações
# ---------------------------------------------------------------------------


def _coerce_extracted_job(value) -> ExtractedJobData:
    if isinstance(value, ExtractedJobData):
        return value
    if hasattr(value, "model_dump"):
        data = value.model_dump(mode="json")
    elif is_dataclass(value) and not isinstance(value, type):
        data = asdict(value)
    elif isinstance(value, dict):
        data = value
    elif hasattr(value, "__dict__"):
        data = vars(value)
    else:
        raise TypeError("Formato de extração não suportado.")
    return ExtractedJobData.model_validate(data)


def _merge_unique_strings(old_values, new_values, *, limit: int = 50):
    result = []
    seen = set()
    for value in [*(old_values or []), *(new_values or [])]:
        text = str(value).strip()
        key = text.casefold()
        if text and key not in seen:
            seen.add(key)
            result.append(text)
        if len(result) >= limit:
            break
    return result


def _resolved_missing_fields(payload: dict, missing_fields) -> list[str]:
    """Remove da lista somente campos cuja informação já está preenchida."""
    field_values = {
        "title": payload.get("title"),
        "company": payload.get("company"),
        "description": payload.get("description"),
        "location": payload.get("location"),
        "employment_type": payload.get("employment_type"),
        "date_posted": payload.get("date_posted"),
        "valid_through": payload.get("valid_through"),
    }
    result = []
    seen = set()
    for field in missing_fields or []:
        name = str(field).strip()
        key = name.casefold()
        if not name or key in seen:
            continue
        seen.add(key)
        value = field_values.get(key)
        resolved = (
            not _is_placeholder(value)
            if key == "company"
            else value not in (None, "", [], {})
        ) if key in field_values else False
        if not resolved:
            result.append(name)
    return result[:30]


def _current_extraction_warnings(warnings, payload: dict, *, limit: int = 50) -> list[str]:
    """Descarta apenas avisos conhecidos que se tornaram obsoletos."""
    company_known = not _is_placeholder(payload.get("company"))
    description_known = bool(
        isinstance(payload.get("description"), str)
        and payload["description"].strip()
    )
    result = []
    seen = set()
    for warning in warnings or []:
        value = str(warning).strip()
        key = value.casefold()
        if not value or key in seen:
            continue
        if company_known and "empresa não identificada" in key:
            continue
        if description_known and (
            "descrição da vaga ausente" in key
            or "descrição não encontrada" in key
        ):
            continue
        seen.add(key)
        result.append(value)
        if len(result) >= limit:
            break
    return result


def _merge_extracted_payload(old_data: dict, new_data: dict) -> dict:
    merged = dict(old_data)
    for key, new_value in new_data.items():
        old_value = merged.get(key)
        if key in {"description", "requirements"}:
            if isinstance(new_value, str) and new_value.strip():
                if not isinstance(old_value, str) or len(new_value.strip()) > len(old_value.strip()):
                    merged[key] = new_value
        elif key == "application_urls":
            merged[key] = _merge_unique_strings(old_value, new_value, limit=20)
        elif key in {"missing_fields", "warnings"}:
            merged[key] = _merge_unique_strings(old_value, new_value, limit=50)
        elif key in {"title", "location", "employment_type", "company", "company_hint"}:
            if isinstance(new_value, str) and new_value.strip():
                old_is_placeholder = _is_placeholder(old_value)
                new_is_placeholder = _is_placeholder(new_value)
                if old_is_placeholder and not new_is_placeholder:
                    merged[key] = new_value
                elif key in {"title", "location"} and len(new_value.strip()) > len(str(old_value or "").strip()):
                    merged[key] = new_value
        elif key == "mode":
            if new_value and new_value != "Não informado":
                merged[key] = new_value
        elif isinstance(new_value, bool):
            merged[key] = bool(old_value) or new_value
        elif key == "valid_through" and new_value:
            if old_value in (None, "") or str(new_value) > str(old_value):
                merged[key] = new_value
        elif new_value not in (None, "", [], {}):
            if old_value in (None, "", [], {}):
                merged[key] = new_value
        # An extraction with missing values never erases a previous value.
    merged["missing_fields"] = _resolved_missing_fields(
        merged, merged.get("missing_fields", [])
    )
    merged["warnings"] = _current_extraction_warnings(
        merged.get("warnings", []), merged
    )
    return merged


def _link_extracted_job_discoveries(
    conn,
    *,
    extracted_job_id: int,
    discovery_result_id: int | None,
    source_url: str | None,
    now: str,
):
    """Associates an extracted page with every raw discovery of its source URL."""
    discovery_ids = set()
    if discovery_result_id is not None:
        direct = execute(
            conn,
            """
            SELECT id FROM discovery_results
            WHERE id = ? AND category NOT LIKE 'social:%%'
            """,
            (discovery_result_id,),
        ).fetchone()
        if direct:
            discovery_ids.add(direct["id"])
    if source_url:
        rows = execute(
            conn,
            """
            SELECT id FROM discovery_results
            WHERE normalized_url = ? AND category NOT LIKE 'social:%%'
            """,
            (source_url,),
        ).fetchall()
        discovery_ids.update(row["id"] for row in rows)
    for linked_discovery_id in sorted(discovery_ids):
        execute(
            conn,
            """
            INSERT INTO extracted_job_discoveries (
                extracted_job_id, discovery_result_id, first_seen_at
            ) VALUES (?, ?, ?)
            ON CONFLICT DO NOTHING
            """,
            (extracted_job_id, linked_discovery_id, now),
        )


def save_extracted_job(
    extracted_job,
    *,
    discovery_result_id: int | None = None,
    source_name: str | None = None,
    source_url: str | None = None,
):
    """Persiste extração incompleta ou completa sem criar candidato ou pontuar."""
    job = _coerce_extracted_job(extracted_job)
    if discovery_result_id is not None:
        _positive_integer(discovery_result_id, "discovery_result_id")
    if source_name is not None and (
        not isinstance(source_name, str) or not source_name.strip()
    ):
        raise ValueError("source_name deve ser uma string não vazia.")
    if source_url is not None:
        source_url = normalize_job_url(source_url)

    payload = job.model_dump(mode="json")
    identity_url = (
        str(job.canonical_url or job.job_url or job.page_url)
    )
    normalized_url = normalize_job_url(identity_url)
    status = "complete" if job.title and job.company else "incomplete"
    now = utc_now()

    with db_session(immediate=True) as conn:
        existing = execute(
            conn,
            "SELECT id, extraction_json, first_seen_at FROM extracted_jobs WHERE normalized_url = ?"
            + (" FOR UPDATE" if DATABASE_URL else ""),
            (normalized_url,),
        ).fetchone()
        if existing:
            previous = _json_load(
                existing["extraction_json"],
                context=f"extração ID {existing['id']}",
            )
            payload = _merge_extracted_payload(previous, payload)
            job = ExtractedJobData.model_validate(payload)
            status = "complete" if job.title and job.company else "incomplete"
            cur = execute(
                conn,
                """
                UPDATE extracted_jobs
                SET page_url = ?, canonical_url = ?, job_url = ?, identifier = ?,
                    discovery_result_id = COALESCE(?, discovery_result_id),
                    source_name = COALESCE(?, source_name),
                    source_url = COALESCE(?, source_url), status = ?,
                    extraction_json = ?, last_seen_at = ?, updated_at = ?
                WHERE id = ?
                RETURNING id
                """,
                (
                    str(job.page_url),
                    str(job.canonical_url) if job.canonical_url else None,
                    str(job.job_url) if job.job_url else None,
                    job.identifier,
                    discovery_result_id,
                    source_name.strip() if source_name else None,
                    source_url,
                    status,
                    _json_dumps(job.model_dump(mode="json")),
                    now,
                    now,
                    existing["id"],
                ),
            )
            row = cur.fetchone()
            outcome = "updated"
        else:
            cur = execute(
                conn,
                """
                INSERT INTO extracted_jobs (
                    normalized_url, page_url, canonical_url, job_url,
                    identifier, discovery_result_id, source_name, source_url,
                    status, extraction_json, first_seen_at, last_seen_at,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(normalized_url) DO NOTHING
                RETURNING id
                """,
                (
                    normalized_url,
                    str(job.page_url),
                    str(job.canonical_url) if job.canonical_url else None,
                    str(job.job_url) if job.job_url else None,
                    job.identifier,
                    discovery_result_id,
                    source_name.strip() if source_name else None,
                    source_url,
                    status,
                    _json_dumps(payload),
                    now,
                    now,
                    now,
                    now,
                ),
            )
            row = cur.fetchone()
            outcome = "created"
            if not row:
                # Handles a simultaneous insert on PostgreSQL without losing data.
                existing = execute(
                    conn,
                    "SELECT id, extraction_json FROM extracted_jobs WHERE normalized_url = ?"
                    + (" FOR UPDATE" if DATABASE_URL else ""),
                    (normalized_url,),
                ).fetchone()
                if not existing:
                    raise RuntimeError("Não foi possível localizar a extração salva.")
                previous = _json_load(
                    existing["extraction_json"],
                    context=f"extração ID {existing['id']}",
                )
                merged = ExtractedJobData.model_validate(
                    _merge_extracted_payload(previous, payload)
                )
                status = "complete" if merged.title and merged.company else "incomplete"
                cur = execute(
                    conn,
                    """
                    UPDATE extracted_jobs
                    SET page_url = ?, canonical_url = ?, job_url = ?,
                        identifier = ?, extraction_json = ?, status = ?,
                        last_seen_at = ?, updated_at = ?,
                        discovery_result_id = COALESCE(?, discovery_result_id),
                        source_name = COALESCE(?, source_name),
                        source_url = COALESCE(?, source_url)
                    WHERE id = ? RETURNING id
                    """,
                    (
                        str(merged.page_url),
                        str(merged.canonical_url) if merged.canonical_url else None,
                        str(merged.job_url) if merged.job_url else None,
                        merged.identifier,
                        _json_dumps(merged.model_dump(mode="json")), status,
                        now, now, discovery_result_id,
                        source_name.strip() if source_name else None,
                        source_url, existing["id"],
                    ),
                )
                row = cur.fetchone()
                outcome = "updated"

        _link_extracted_job_discoveries(
            conn,
            extracted_job_id=row["id"],
            discovery_result_id=discovery_result_id,
            source_url=source_url,
            now=now,
        )

    return {
        "id": row["id"],
        "normalized_url": normalized_url,
        "status": status,
        "result": outcome,
    }


def get_extracted_job(normalized_url: str):
    """Recupera uma extração pelo endereço canônico normalizado."""
    normalized_url = normalize_job_url(normalized_url)
    with db_session() as conn:
        row = execute(
            conn,
            "SELECT * FROM extracted_jobs WHERE normalized_url = ?",
            (normalized_url,),
        ).fetchone()
    if not row:
        return None
    result = dict(row)
    result["extracted_job"] = ExtractedJobData.model_validate(
        _json_load(
            result.pop("extraction_json"),
            context=f"extração ID {row['id']}",
        )
    ).model_dump(mode="json")
    return result


def list_extracted_jobs(
    status: str | None = None,
    limit: int = 100,
):
    """Lista extrações intermediárias, sem atribuir aprovação ou pontuação."""
    limit = _positive_integer(limit, "limit", maximum=1000)
    if status is not None and status not in EXTRACTED_JOB_STATUSES:
        raise ValueError("Status de extração intermediária inválido.")
    with db_session() as conn:
        if status:
            rows = execute(
                conn,
                "SELECT * FROM extracted_jobs WHERE status = ? ORDER BY last_seen_at DESC, id DESC LIMIT ?",
                (status, limit),
            ).fetchall()
        else:
            rows = execute(
                conn,
                "SELECT * FROM extracted_jobs ORDER BY last_seen_at DESC, id DESC LIMIT ?",
                (limit,),
            ).fetchall()
    results = []
    for row in rows:
        item = dict(row)
        item["extracted_job"] = ExtractedJobData.model_validate(
            _json_load(
                item.pop("extraction_json"),
                context=f"extração ID {row['id']}",
            )
        ).model_dump(mode="json")
        results.append(item)
    return results


def save_official_vacancy_listing(listing, *, source_key: str):
    """Persiste uma linha de lista oficial separada das candidatas e filas.

    O mesmo documento pode conter milhares de oportunidades; por isso esta
    tabela usa uma chave de conteúdo independente e não inventa URLs de vaga.
    """
    if hasattr(listing, "to_dict"):
        payload = listing.to_dict()
    elif isinstance(listing, dict):
        payload = dict(listing)
    else:
        raise TypeError("Formato de oportunidade oficial não suportado.")
    if not isinstance(source_key, str) or not re.fullmatch(r"[0-9a-f]{64}", source_key):
        raise ValueError("source_key deve ser SHA-256 hexadecimal.")

    required = ("source_name", "source_url", "document_url", "municipality_name", "state", "title")
    for field in required:
        value = payload.get(field)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"Campo obrigatório ausente na lista oficial: {field}.")
    for field in ("source_url", "document_url"):
        try:
            parsed_url = urlsplit(payload[field])
            host = (parsed_url.hostname or "").lower()
        except ValueError as exc:
            raise ValueError(f"URL oficial inválida: {field}.") from exc
        if (
            parsed_url.scheme.lower() != "https"
            or not host
            or parsed_url.username is not None
            or parsed_url.password is not None
            or not (host == "gov.br" or host.endswith(".gov.br"))
        ):
            raise ValueError(f"{field} precisa ser HTTPS em domínio governamental .gov.br.")
    if not re.fullmatch(r"[A-Za-z]{2}", payload["state"]):
        raise ValueError("UF inválida na lista oficial.")
    quantity = payload.get("quantity")
    if isinstance(quantity, bool) or not isinstance(quantity, int) or not 1 <= quantity <= 10_000:
        raise ValueError("Quantidade de vagas inválida na lista oficial.")
    status = payload.get("status", "review")
    if status not in {"review", "stale"}:
        raise ValueError("Status inválido para lista oficial.")
    publication_date = payload.get("publication_date")
    if publication_date is not None:
        if not isinstance(publication_date, str):
            raise ValueError("Data de publicação inválida na lista oficial.")
        try:
            datetime.strptime(publication_date, "%Y-%m-%d")
        except ValueError as exc:
            raise ValueError("Data de publicação inválida na lista oficial.") from exc

    now = utc_now()
    with db_session(immediate=True) as conn:
        row = execute(
            conn,
            """
            INSERT INTO official_vacancy_listings (
                source_key, source_name, source_url, document_url, publication_date,
                municipality_name, state, title, quantity, workplace, contract_type,
                salary, education, experience, status, payload_json,
                first_seen_at, last_seen_at, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(source_key) DO UPDATE SET
                source_name = excluded.source_name,
                source_url = excluded.source_url,
                document_url = excluded.document_url,
                publication_date = excluded.publication_date,
                municipality_name = excluded.municipality_name,
                state = excluded.state, title = excluded.title,
                quantity = excluded.quantity, workplace = excluded.workplace,
                contract_type = excluded.contract_type, salary = excluded.salary,
                education = excluded.education, experience = excluded.experience,
                status = excluded.status, payload_json = excluded.payload_json,
                last_seen_at = excluded.last_seen_at, updated_at = excluded.updated_at
            RETURNING id
            """,
            (
                source_key, payload["source_name"].strip()[:150], payload["source_url"],
                payload["document_url"], publication_date,
                payload["municipality_name"].strip()[:150], payload["state"].upper(),
                payload["title"].strip()[:250], quantity,
                payload.get("workplace"), payload.get("contract_type"),
                payload.get("salary"), payload.get("education"),
                payload.get("experience"), status, _json_dumps(payload),
                now, now, now, now,
            ),
        ).fetchone()
    return {"id": row["id"], "source_key": source_key, "status": status}


def list_official_vacancy_listings(
    *, state: str | None = None, municipality_name: str | None = None,
    status: str | None = None, limit: int = 100,
):
    """Lista registros extraídos de documentos oficiais, sempre sem aprová-los."""
    limit = _positive_integer(limit, "limit", maximum=5000)
    conditions = []
    params = []
    if state is not None:
        normalized = str(state).strip().upper()
        if not re.fullmatch(r"[A-Z]{2}", normalized):
            raise ValueError("UF inválida.")
        conditions.append("state = ?")
        params.append(normalized)
    if municipality_name is not None:
        if not isinstance(municipality_name, str) or not municipality_name.strip():
            raise ValueError("Município inválido.")
        conditions.append("lower(municipality_name) = lower(?)")
        params.append(municipality_name.strip())
    if status is not None:
        if status not in {"review", "stale"}:
            raise ValueError("Status inválido para lista oficial.")
        conditions.append("status = ?")
        params.append(status)
    sql = "SELECT * FROM official_vacancy_listings"
    if conditions:
        sql += " WHERE " + " AND ".join(conditions)
    sql += " ORDER BY publication_date DESC, id DESC LIMIT ?"
    params.append(limit)
    with db_session() as conn:
        rows = execute(conn, sql, tuple(params)).fetchall()
    results = []
    for row in rows:
        item = dict(row)
        item["payload"] = _json_load(
            item.pop("payload_json"),
            context=f"lista oficial ID {row['id']}",
        )
        results.append(item)
    return results


def enqueue_candidate_verification(
    extracted_job_id: int,
    *,
    max_attempts: int = 5,
):
    """Enfileira uma extração completa; chamadas repetidas são idempotentes."""
    _positive_integer(extracted_job_id, "extracted_job_id")
    _positive_integer(max_attempts, "max_attempts", maximum=100)
    now = utc_now()

    with db_session(immediate=True) as conn:
        extracted = execute(
            conn,
            "SELECT id, status FROM extracted_jobs WHERE id = ?",
            (extracted_job_id,),
        ).fetchone()
        if not extracted:
            raise ValueError("Extração não encontrada.")
        if extracted["status"] != "complete":
            raise ValueError("Somente extrações completas podem ser verificadas.")

        execute(
            conn,
            """
            INSERT INTO candidate_verification_queue (
                extracted_job_id, status, attempts, max_attempts,
                available_at, created_at, updated_at
            ) VALUES (?, 'pending', 0, ?, ?, ?, ?)
            ON CONFLICT(extracted_job_id) DO NOTHING
            """,
            (extracted_job_id, max_attempts, now, now, now),
        )
        row = execute(
            conn,
            "SELECT * FROM candidate_verification_queue WHERE extracted_job_id = ?",
            (extracted_job_id,),
        ).fetchone()
    return dict(row)


def enqueue_pending_candidate_verifications(
    limit: int = 500,
    *,
    max_attempts: int = 5,
):
    """Enfileira em lote somente extrações completas ainda não enfileiradas."""
    limit = _positive_integer(limit, "limit", maximum=5000)
    _positive_integer(max_attempts, "max_attempts", maximum=100)
    now = utc_now()

    with db_session(
        immediate=True,
        statement_timeout_ms=10_000,
        lock_timeout_ms=5_000,
    ) as conn:
        lock_clause = " FOR UPDATE OF j SKIP LOCKED" if DATABASE_URL else ""
        rows = execute(
            conn,
            """
            SELECT j.id
            FROM extracted_jobs j
            LEFT JOIN candidate_verification_queue q
                ON q.extracted_job_id = j.id
            WHERE j.status = 'complete' AND q.id IS NULL
            ORDER BY j.id ASC
            LIMIT ?
            """ + lock_clause,
            (limit,),
        ).fetchall()

        inserted_count = 0
        for row in rows:
            inserted = execute(
                conn,
                """
                INSERT INTO candidate_verification_queue (
                    extracted_job_id, status, attempts, max_attempts,
                    available_at, created_at, updated_at
                ) VALUES (?, 'pending', 0, ?, ?, ?, ?)
                ON CONFLICT(extracted_job_id) DO NOTHING
                RETURNING id
                """,
                (row["id"], max_attempts, now, now, now),
            ).fetchone()
            if inserted:
                inserted_count += 1
    return inserted_count


def claim_next_candidate_verification(*, lease_seconds: int = 300):
    """Reserva uma verificação pendente e devolve a extração associada."""
    lease_seconds = _positive_integer(
        lease_seconds, "lease_seconds", maximum=86_400
    )
    now_dt = datetime.now(timezone.utc)
    now = now_dt.isoformat()
    expires_at = (now_dt + timedelta(seconds=lease_seconds)).isoformat()
    token = secrets.token_urlsafe(32)

    with db_session(
        immediate=True,
        statement_timeout_ms=10_000,
        lock_timeout_ms=5_000,
    ) as conn:
        lock_clause = " FOR UPDATE OF q SKIP LOCKED" if DATABASE_URL else ""
        row = execute(
            conn,
            """
            SELECT q.id, q.extracted_job_id, q.attempts, q.max_attempts,
                   j.extraction_json, j.normalized_url, j.page_url,
                   j.canonical_url, j.job_url, j.identifier,
                   j.source_name, j.source_url,
                   d.municipality_name AS discovery_municipality,
                   d.state AS discovery_state,
                   d.category AS discovery_category,
                   j.status AS job_status
            FROM candidate_verification_queue q
            JOIN extracted_jobs j ON j.id = q.extracted_job_id
            LEFT JOIN discovery_results d ON d.id = j.discovery_result_id
            WHERE q.status = 'pending' AND q.available_at <= ?
              AND j.status = 'complete'
            ORDER BY q.available_at ASC, q.id ASC
            LIMIT 1
            """ + lock_clause,
            (now,),
        ).fetchone()
        if not row:
            return None

        updated = execute(
            conn,
            """
            UPDATE candidate_verification_queue
            SET status = 'running', attempts = attempts + 1,
                lease_token = ?, lease_expires_at = ?,
                last_error = NULL, updated_at = ?
            WHERE id = ? AND status = 'pending'
            RETURNING id, extracted_job_id, attempts, max_attempts,
                      lease_token, lease_expires_at
            """,
            (token, expires_at, now, row["id"]),
        ).fetchone()
        if not updated:
            return None

        extracted_data = _json_load(
            row["extraction_json"],
            context=f"extração ID {row['extracted_job_id']}",
        )
        extracted_job = ExtractedJobData.model_validate(
            extracted_data
        ).model_dump(mode="json")

        return {
            **dict(updated),
            "extracted_job": extracted_job,
            "normalized_url": row["normalized_url"],
            "page_url": row["page_url"],
            "canonical_url": row["canonical_url"],
            "job_url": row["job_url"],
            "identifier": row["identifier"],
            "source_name": row["source_name"],
            "source_url": row["source_url"],
            "discovery_municipality": row["discovery_municipality"],
            "discovery_state": row["discovery_state"],
            "discovery_category": row["discovery_category"],
        }


def heartbeat_candidate_verification(
    queue_id: int,
    lease_token: str,
    *,
    lease_seconds: int = 300,
):
    """Renova o lease apenas para o worker que possui o token atual."""
    _positive_integer(queue_id, "queue_id")
    _positive_integer(lease_seconds, "lease_seconds", maximum=86_400)
    if not isinstance(lease_token, str) or not lease_token:
        raise ValueError("lease_token obrigatório.")

    now_dt = datetime.now(timezone.utc)
    now = now_dt.isoformat()
    expires = (now_dt + timedelta(seconds=lease_seconds)).isoformat()
    with db_session(immediate=True) as conn:
        row = execute(
            conn,
            """
            UPDATE candidate_verification_queue
            SET lease_expires_at = ?, updated_at = ?
            WHERE id = ? AND status = 'running' AND lease_token = ?
            RETURNING id, extracted_job_id, attempts, max_attempts,
                      lease_expires_at
            """,
            (expires, now, queue_id, lease_token),
        ).fetchone()
    return dict(row) if row else None


def mark_candidate_verification_completed(queue_id: int, lease_token: str):
    """Conclui a tarefa somente se o token de lease ainda for o atual."""
    _positive_integer(queue_id, "queue_id")
    if not isinstance(lease_token, str) or not lease_token:
        raise ValueError("lease_token obrigatório.")

    now = utc_now()
    with db_session(immediate=True) as conn:
        row = execute(
            conn,
            """
            UPDATE candidate_verification_queue
            SET status = 'completed', lease_token = NULL,
                lease_expires_at = NULL, last_error = NULL,
                completed_at = ?, updated_at = ?
            WHERE id = ? AND status = 'running' AND lease_token = ?
            RETURNING id, extracted_job_id, status, attempts, completed_at
            """,
            (now, now, queue_id, lease_token),
        ).fetchone()
    return dict(row) if row else None


def mark_candidate_verification_failed(
    queue_id: int,
    lease_token: str,
    error: str,
    *,
    retry_delay_seconds: int = 300,
):
    """Registra falha e agenda nova tentativa até atingir max_attempts."""
    _positive_integer(queue_id, "queue_id")
    _positive_integer(
        retry_delay_seconds, "retry_delay_seconds", maximum=7 * 24 * 3600
    )
    if not isinstance(lease_token, str) or not lease_token:
        raise ValueError("lease_token obrigatório.")
    if not isinstance(error, str) or not error.strip():
        raise ValueError("Mensagem de erro obrigatória.")

    now_dt = datetime.now(timezone.utc)
    now = now_dt.isoformat()
    available = (now_dt + timedelta(seconds=retry_delay_seconds)).isoformat()
    safe_error = error.strip()[:2000]

    with db_session(immediate=True) as conn:
        current = execute(
            conn,
            """
            SELECT attempts, max_attempts
            FROM candidate_verification_queue
            WHERE id = ? AND status = 'running' AND lease_token = ?
            """,
            (queue_id, lease_token),
        ).fetchone()
        if not current:
            return None

        next_status = (
            "failed"
            if current["attempts"] >= current["max_attempts"]
            else "pending"
        )
        row = execute(
            conn,
            """
            UPDATE candidate_verification_queue
            SET status = ?, available_at = ?, lease_token = NULL,
                lease_expires_at = NULL, last_error = ?, updated_at = ?
            WHERE id = ? AND status = 'running' AND lease_token = ?
            RETURNING id, extracted_job_id, status, attempts,
                      max_attempts, available_at, last_error
            """,
            (next_status, available, safe_error, now, queue_id, lease_token),
        ).fetchone()
    return dict(row) if row else None


def recover_interrupted_candidate_verifications(
    *,
    stale_after_seconds: int = 900,
):
    """Recupera leases vencidos sem permitir conclusão por worker antigo."""
    if (
        isinstance(stale_after_seconds, bool)
        or not isinstance(stale_after_seconds, int)
        or stale_after_seconds < 0
        or stale_after_seconds > 7 * 24 * 3600
    ):
        raise ValueError(
            "stale_after_seconds deve ser um inteiro não negativo de até sete dias."
        )

    cutoff = (
        datetime.now(timezone.utc) - timedelta(seconds=stale_after_seconds)
    ).isoformat()
    now = utc_now()
    with db_session(immediate=True) as conn:
        rows = execute(
            conn,
            """
            UPDATE candidate_verification_queue
            SET status = CASE
                    WHEN attempts >= max_attempts THEN 'failed'
                    ELSE 'pending'
                END,
                available_at = ?, lease_token = NULL,
                lease_expires_at = NULL,
                last_error = CASE
                    WHEN last_error IS NULL OR last_error = ''
                    THEN 'Lease expirado; verificação recuperada.'
                    ELSE substr(
                        last_error || ' | Lease expirado; verificação recuperada.',
                        1, 2000
                    )
                END,
                updated_at = ?
            WHERE status = 'running'
              AND (
                    (lease_expires_at IS NOT NULL AND lease_expires_at <= ?)
                    OR (lease_expires_at IS NULL AND updated_at <= ?)
              )
            RETURNING id
            """,
            (now, now, now, cutoff),
        ).fetchall()
    return len(rows)


def list_candidate_verification_queue(
    status: str | None = None,
    limit: int = 100,
):
    """Lista tarefas de verificação sem executar verificações."""
    limit = _positive_integer(limit, "limit", maximum=1000)
    if status is not None and status not in VERIFICATION_QUEUE_STATUSES:
        raise ValueError("Status da fila de verificação inválido.")

    with db_session() as conn:
        if status:
            rows = execute(
                conn,
                """
                SELECT * FROM candidate_verification_queue
                WHERE status = ?
                ORDER BY available_at ASC, id ASC
                LIMIT ?
                """,
                (status, limit),
            ).fetchall()
        else:
            rows = execute(
                conn,
                """
                SELECT * FROM candidate_verification_queue
                ORDER BY available_at ASC, id ASC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
    return [dict(row) for row in rows]


# ---------------------------------------------------------------------------
# Evidências, candidatos e fontes
# ---------------------------------------------------------------------------


def _evidence_timestamp(record: EvidenceRecord) -> float:
    return CandidateEvidence._timestamp(record.checked_at)


def _merge_evidence(
    existing_data: dict | None,
    new_evidence: CandidateEvidence,
) -> CandidateEvidence:
    existing = CandidateEvidence.model_validate(existing_data or {})
    records_by_key = {}
    for record in [*existing.evidence_records, *new_evidence.evidence_records]:
        encoded = _json_dumps(record.model_dump(mode="json"))
        records_by_key[encoded] = record
    records = list(records_by_key.values())
    records.sort(key=_evidence_timestamp, reverse=True)
    records = records[:250]

    flags = {}
    for criterion, flag_name in (
        ("company_verified", "company_verified"),
        ("original_page_verified", "original_page_verified"),
        ("application_link_verified", "application_link_verified"),
        ("job_content_verified", "job_content_verified"),
        ("date_verified", "date_verified"),
    ):
        matching = [record for record in records if record.criterion == criterion]
        if not matching:
            flags[flag_name] = False
            continue
        latest_timestamp = max(_evidence_timestamp(record) for record in matching)
        latest = [
            record for record in matching
            if _evidence_timestamp(record) == latest_timestamp
        ]
        flags[flag_name] = all(record.result == "verified" for record in latest)

    return CandidateEvidence(
        **flags,
        evidence_records=records,
        rejected_reason=(
            new_evidence.rejected_reason or existing.rejected_reason
        ),
    )


def _is_placeholder(value) -> bool:
    if not isinstance(value, str):
        return True
    normalized = re.sub(r"\s+", " ", value.strip().casefold())
    return (
        not normalized
        or normalized in {
            "não informado", "nao informado", "não identificada",
            "nao identificada", "desconhecida", "unknown", "n/a",
            "confidencial", "empresa confidencial",
        }
        or "confidencial" in normalized
    )


def _merge_candidate_payload(existing_payload: dict, new_payload: dict) -> CandidateIn:
    """Mescla somente dados úteis; campos ausentes nunca apagam conteúdo."""
    allowed = set(CandidateIn.model_fields)
    merged = {key: value for key, value in existing_payload.items() if key in allowed}

    long_text_fields = {"description", "requirements"}
    append_fields = {"application_urls"}
    url_fields = {"application_url"}

    for key, new_value in new_payload.items():
        if key not in allowed:
            continue
        old_value = merged.get(key)

        if key == "company":
            if _is_placeholder(old_value) and not _is_placeholder(new_value):
                merged[key] = new_value
        elif key in long_text_fields:
            if isinstance(new_value, str) and new_value.strip():
                if not isinstance(old_value, str) or len(new_value) > len(old_value):
                    merged[key] = new_value
        elif key in append_fields:
            merged[key] = _merge_unique_strings(old_value, new_value, limit=20)
        elif key in {"missing_fields", "extraction_warnings"}:
            merged[key] = _merge_unique_strings(old_value, new_value, limit=50)
        elif key in url_fields:
            if new_value:
                merged[key] = new_value
        elif key == "mode":
            if new_value and new_value != "Não informado":
                merged[key] = new_value
        elif key in {"title", "location", "employment_type", "advertiser_company", "hiring_company", "intermediary_name", "company_hint", "date_posted", "valid_through", "canonical_url", "identifier", "job_url", "extraction_method"}:
            if new_value not in (None, ""):
                if old_value in (None, ""):
                    merged[key] = new_value
                elif key in {"title", "location"} and len(str(new_value)) > len(str(old_value)):
                    merged[key] = new_value
                elif key in {"employment_type", "advertiser_company", "hiring_company", "intermediary_name", "company_hint"} and _is_placeholder(old_value) and not _is_placeholder(new_value):
                    merged[key] = new_value
                elif key == "valid_through":
                    # A data de validade posterior é preferida se ambas forem válidas.
                    if str(new_value) > str(old_value):
                        merged[key] = new_value
        elif key in {"structured_data_found"}:
            merged[key] = bool(old_value) or bool(new_value)
        elif key in {"source_name", "source_url", "original_job_url"}:
            if old_value in (None, "") and new_value not in (None, ""):
                merged[key] = new_value
        elif new_value not in (None, "", [], {}):
            if old_value in (None, "", [], {}):
                merged[key] = new_value

    merged["missing_fields"] = _resolved_missing_fields(
        merged, merged.get("missing_fields", [])
    )
    merged["extraction_warnings"] = _current_extraction_warnings(
        merged.get("extraction_warnings", []), merged
    )

    # Reconstroi o modelo para sincronizar application_url/application_urls e
    # garantir que a mesclagem ainda respeite todas as validações de CandidateIn.
    return CandidateIn.model_validate(merged)


def save_candidate(
    candidate: CandidateIn,
    evidence: CandidateEvidence | None = None,
):
    """Insere uma candidata ou enriquece registro existente pela URL normalizada."""
    if not isinstance(candidate, CandidateIn):
        candidate = CandidateIn.model_validate(candidate)
    evidence = evidence or CandidateEvidence()
    payload = candidate.model_dump(mode="json")
    incoming_evidence_json = evidence.model_dump(mode="json")
    now = utc_now()
    original_url = str(candidate.original_job_url)
    normalized_url = normalize_job_url(original_url)

    with db_session(
        immediate=True,
        statement_timeout_ms=15_000,
        lock_timeout_ms=5_000,
    ) as conn:
        inserted = execute(
            conn,
            """
            INSERT INTO candidates (
                title, company, location, mode, source_name, source_url,
                original_job_url, normalized_url, application_url, score,
                status, reasons_json, payload_json, evidence_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(normalized_url) DO NOTHING
            RETURNING id
            """,
            (
                candidate.title,
                candidate.company,
                candidate.location,
                candidate.mode,
                candidate.source_name,
                str(candidate.source_url),
                original_url,
                normalized_url,
                str(candidate.application_url) if candidate.application_url else None,
                0,
                "review",
                "[]",
                _json_dumps(payload),
                _json_dumps(incoming_evidence_json),
                now,
            ),
        ).fetchone()

        if inserted:
            score, status, reasons = score_candidate(evidence)
            execute(
                conn,
                """
                UPDATE candidates
                SET score = ?, status = ?, reasons_json = ?
                WHERE id = ?
                """,
                (score, status, _json_dumps(reasons), inserted["id"]),
            )
            return {
                "id": inserted["id"],
                "status": status,
                "score": score,
                "reasons": reasons,
            }

        lock_clause = " FOR UPDATE" if DATABASE_URL else ""
        existing = execute(
            conn,
            """
            SELECT * FROM candidates WHERE normalized_url = ?
            """ + lock_clause,
            (normalized_url,),
        ).fetchone()
        if not existing:
            raise RuntimeError(
                "Não foi possível salvar ou localizar a oportunidade."
            )

        old_payload = _json_load(
            existing["payload_json"],
            context=f"candidata ID {existing['id']}",
        )
        old_evidence = _json_load(
            existing["evidence_json"],
            context=f"evidências da candidata ID {existing['id']}",
        )
        merged_candidate = _merge_candidate_payload(old_payload, payload)
        merged_evidence = _merge_evidence(old_evidence, evidence)
        score, status, reasons = score_candidate(merged_evidence)
        merged_payload = merged_candidate.model_dump(mode="json")

        # Colunas de consulta e JSON são atualizadas na mesma transação.
        execute(
            conn,
            """
            UPDATE candidates
            SET title = ?, company = ?, location = ?, mode = ?,
                source_name = ?, source_url = ?, application_url = ?,
                score = ?, status = ?, reasons_json = ?, payload_json = ?,
                evidence_json = ?
            WHERE id = ?
            """,
            (
                merged_candidate.title,
                merged_candidate.company,
                merged_candidate.location,
                merged_candidate.mode,
                merged_candidate.source_name,
                str(merged_candidate.source_url),
                str(merged_candidate.application_url)
                if merged_candidate.application_url else None,
                score,
                status,
                _json_dumps(reasons),
                _json_dumps(merged_payload),
                _json_dumps(merged_evidence.model_dump(mode="json")),
                existing["id"],
            ),
        )

        return {
            "id": existing["id"],
            "status": "duplicate",
            "existing_status": status,
            "score": score,
            "reasons": reasons,
        }


def save_source(source: SourceCreate):
    """Armazena fonte e dados declarados de legitimidade; não a ativa por padrão."""
    if not isinstance(source, SourceCreate):
        source = SourceCreate.model_validate(source)
    data = source.model_dump(mode="json")
    now = utc_now()
    with db_session(immediate=True) as conn:
        inserted = execute(
            conn,
            """
            INSERT INTO sources (
                source_id, name, source_type, base_url, official_site_url,
                authorization_evidence_url, "authorization", enabled,
                notes, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(source_id) DO NOTHING
            RETURNING source_id
            """,
            (
                data["source_id"], data["name"], data["source_type"],
                str(data["base_url"]),
                str(data["official_site_url"]) if data.get("official_site_url") else None,
                str(data["authorization_evidence_url"])
                if data.get("authorization_evidence_url") else None,
                data["authorization"], data["enabled"], data.get("notes"),
                now, now,
            ),
        ).fetchone()
        if not inserted:
            raise ValueError("Já existe uma fonte com esse identificador.")
    return get_source_record(data["source_id"])


def get_source_record(source_id: str):
    with db_session() as conn:
        row = execute(
            conn,
            "SELECT * FROM sources WHERE source_id = ?",
            (source_id,),
        ).fetchone()
    return serialize_source(row) if row else None


def list_sources(enabled_only: bool = False, limit: int = 500):
    limit = _positive_integer(limit, "limit", maximum=500)
    with db_session() as conn:
        if enabled_only:
            rows = execute(
                conn,
                "SELECT * FROM sources WHERE enabled = ? ORDER BY name ASC LIMIT ?",
                (True, limit),
            ).fetchall()
        else:
            rows = execute(
                conn,
                "SELECT * FROM sources ORDER BY name ASC LIMIT ?",
                (limit,),
            ).fetchall()
    return [serialize_source(row) for row in rows]


def update_source_status(source_id: str, enabled: bool):
    if not isinstance(enabled, bool):
        raise ValueError("enabled deve ser booleano.")
    with db_session(immediate=True) as conn:
        updated = execute(
            conn,
            """
            UPDATE sources SET enabled = ?, updated_at = ?
            WHERE source_id = ? RETURNING source_id
            """,
            (enabled, utc_now(), source_id),
        ).fetchone()
    return get_source_record(source_id) if updated else None


def list_candidates(status: str | None = None, limit: int = 50):
    """Lista candidatas e seus dados completos de extração e evidência."""
    limit = _positive_integer(limit, "limit", maximum=500)
    if status is not None and status not in CANDIDATE_STATUSES:
        raise ValueError("Status de candidata inválido.")
    with db_session() as conn:
        if status:
            rows = execute(
                conn,
                "SELECT * FROM candidates WHERE status = ? ORDER BY id DESC LIMIT ?",
                (status, limit),
            ).fetchall()
        else:
            rows = execute(
                conn,
                "SELECT * FROM candidates ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()

    results = []
    for row in rows:
        payload = _json_load(
            row["payload_json"], context=f"candidata ID {row['id']}"
        )
        evidence_data = _json_load(
            row["evidence_json"], context=f"evidências da candidata ID {row['id']}"
        )
        try:
            evidence = CandidateEvidence.model_validate(evidence_data).model_dump(mode="json")
        except Exception as exc:
            raise RuntimeError(
                "Evidências inválidas ou corrompidas "
                f"na oportunidade ID {row['id']}."
            ) from exc

        results.append({
            "id": row["id"],
            "title": row["title"],
            "company": row["company"],
            "location": row["location"],
            "mode": row["mode"],
            "source_name": row["source_name"],
            "source_url": row["source_url"],
            "original_job_url": row["original_job_url"],
            "application_url": row["application_url"],
            "application_urls": payload.get("application_urls", []),
            "employment_type": payload.get("employment_type"),
            "advertiser_company": payload.get("advertiser_company"),
            "hiring_company": payload.get("hiring_company"),
            "intermediary_name": payload.get("intermediary_name"),
            "company_hint": payload.get("company_hint"),
            "description": payload.get("description"),
            "requirements": payload.get("requirements"),
            "date_posted": payload.get("date_posted"),
            "valid_through": payload.get("valid_through"),
            "canonical_url": payload.get("canonical_url"),
            "identifier": payload.get("identifier"),
            "job_url": payload.get("job_url"),
            "extraction_method": payload.get("extraction_method"),
            "structured_data_found": payload.get("structured_data_found", False),
            "missing_fields": payload.get("missing_fields", []),
            "extraction_warnings": payload.get("extraction_warnings", []),
            "score": row["score"],
            "status": row["status"],
            "reasons": _json_load(
                row["reasons_json"], context=f"motivos da candidata ID {row['id']}"
            ),
            "evidence": evidence,
            "created_at": row["created_at"],
        })
    return results
