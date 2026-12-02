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
    if table_name not in {"candidates", "sources"}:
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
                discovery
