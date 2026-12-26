"""Auditoria read-only das URLs SINE descobertas no Robô 2.

Não inicializa schema, não executa migrações, não baixa páginas/PDFs e não
altera descobertas, filas, listas oficiais ou candidatas. Consulta somente
as linhas recentes de discovery_results no banco D5.
"""
from __future__ import annotations

import argparse
import json
import sys
import unicodedata
from collections import Counter
from urllib.parse import urlsplit

from app.official_sine_sources import VERIFIED_SINE_SOURCES

DEFAULT_SCAN_LIMIT = 10_000
DEFAULT_MAX_OUTPUT = 100
MAX_SCAN_LIMIT = 50_000
MAX_OUTPUT = 500


def _fold(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", str(value or "").casefold())
    return "".join(char for char in normalized if not unicodedata.combining(char))


def _https_parts(url: str) -> tuple[str, str] | None:
    if not isinstance(url, str) or not url.strip():
        return None
    try:
        parsed = urlsplit(url.strip())
        host = (parsed.hostname or "").lower().rstrip(".")
        if (
            parsed.scheme.lower() != "https"
            or not host
            or parsed.username is not None
            or parsed.password is not None
            or parsed.port not in (None, 443)
        ):
            return None
        return host, parsed.path or "/"
    except (TypeError, ValueError):
        return None


def _is_official_gov_url(url: str) -> bool:
    parts = _https_parts(url)
    if not parts:
        return False
    host, _path = parts
    return host == "gov.br" or host.endswith(".gov.br")


def match_registered_source_page(source_url: str) -> dict | None:
    """Retorna o cadastro que corresponde exatamente a host e caminho da página."""
    parsed = _https_parts(source_url)
    if not parsed:
        return None
    host, path = parsed
    normalized_path = path.rstrip("/") or "/"
    for entry in VERIFIED_SINE_SOURCES:
        for allowed_host, prefix in entry["source_hosts"]:
            normalized_prefix = prefix.rstrip("/") or "/"
            if host != allowed_host:
                continue
            if (
                normalized_path == normalized_prefix
                or normalized_path.startswith(normalized_prefix.rstrip("/") + "/")
            ):
                return {
                    "source_id": entry["source_id"],
                    "document_hosts": tuple(entry["document_hosts"]),
                }
    return None


def _has_sine_signal(text: str) -> bool:
    folded = _fold(text)
    signals = (
        "sine",
        "fgtas",
        "sistema nacional de emprego",
        "agencia do trabalho",
        "agencia de trabalho",
        "casa do trabalhador",
        "painel de vagas do sine",
    )
    return any(signal in folded for signal in signals)


def classify_discovery(source: dict) -> dict | None:
    """Classifica uma descoberta oficial sem fazer requisições externas."""
    if not isinstance(source, dict):
        return None
    category = source.get("category")
    if isinstance(category, str) and category.casefold().startswith("social:"):
        return None

    url = source.get("normalized_url")
    if not isinstance(url, str) or not _is_official_gov_url(url):
        return None

    result = source.get("result") if isinstance(source.get("result"), dict) else {}
    title = str(result.get("title") or "")[:300]
    snippet = str(result.get("snippet") or "")[:700]
    query = str(source.get("query") or "")[:300]
    context = " ".join((title, snippet, query, url))

    page_match = match_registered_source_page(url)
    if page_match:
        status = "REGISTERED_SOURCE_PAGE"
        source_id = page_match["source_id"]
        document_hosts = page_match["document_hosts"]
    else:
        path = (_https_parts(url) or ("", "/"))[1].lower()
        if path.endswith(".pdf") or "/documents/d/guest/" in path:
            status = "OFFICIAL_DOCUMENT_WITHOUT_SOURCE_PAGE_MATCH"
        elif _has_sine_signal(context):
            status = "UNREGISTERED_OFFICIAL_SINE_CANDIDATE"
        else:
            return None
        source_id = None
        document_hosts = ()

    return {
        "status": status,
        "source_id": source_id,
        "document_hosts": document_hosts,
        "url": url,
        "title": title or "(sem título)",
        "state": str(source.get("state") or "")[:2].upper(),
        "municipality": str(source.get("municipality_name") or "")[:100],
        "last_seen_at": str(source.get("last_seen_at") or ""),
    }


def audit_discoveries(scan_limit: int = DEFAULT_SCAN_LIMIT) -> dict:
    """Lê as descobertas recentes em transação explicitamente read-only."""
    if isinstance(scan_limit, bool) or not isinstance(scan_limit, int):
        raise ValueError("scan_limit deve ser inteiro.")
    if not 100 <= scan_limit <= MAX_SCAN_LIMIT:
        raise ValueError(f"scan_limit deve ficar entre 100 e {MAX_SCAN_LIMIT}.")

    # Import tardio: a inspeção offline das funções de classificação não
    # depende de conexão com banco e nunca chama init_db().
    from app.repository import DATABASE_URL, connect, execute

    conn = connect()
    try:
        if DATABASE_URL:
            # Deve ser a primeira instrução da transação PostgreSQL.
            conn.execute("SET TRANSACTION READ ONLY")
            conn.execute("SET LOCAL statement_timeout = '20s'")
            table = execute(
                conn,
                """
                SELECT COUNT(*) AS total
                FROM information_schema.tables
                WHERE table_schema = current_schema()
                  AND table_name = 'discovery_results'
                """,
            ).fetchone()
        else:
            conn.execute("PRAGMA query_only = ON")
            table = execute(
                conn,
                """
                SELECT COUNT(*) AS total
                FROM sqlite_master
                WHERE type = 'table' AND name = 'discovery_results'
                """,
            ).fetchone()

        if not table or int(table["total"]) != 1:
            raise RuntimeError(
                "Tabela discovery_results não encontrada. A auditoria não cria "
                "tabelas nem executa migrações."
            )

        rows = execute(
            conn,
            """
            SELECT id, municipality_code, municipality_name, state, category,
                   query, normalized_url, result_json, last_seen_at
            FROM discovery_results
            WHERE SUBSTR(category, 1, 7) <> 'social:'
            ORDER BY last_seen_at DESC, id DESC
            LIMIT ?
            """,
            (scan_limit,),
        ).fetchall()

        seen_urls: set[str] = set()
        classified: list[dict] = []
        for row in rows:
            item = dict(row)
            url = item.get("normalized_url")
            if not isinstance(url, str) or url in seen_urls:
                continue
            seen_urls.add(url)
            try:
                item["result"] = json.loads(item.pop("result_json") or "{}")
            except (TypeError, ValueError):
                item["result"] = {}
                item.pop("result_json", None)
            match = classify_discovery(item)
            if match:
                classified.append(match)

        counts = Counter(item["status"] for item in classified)
        by_source = Counter(
            item["source_id"] for item in classified if item["source_id"]
        )
        return {
            "rows_scanned": len(rows),
            "unique_urls_scanned": len(seen_urls),
            "matches": classified,
            "status_counts": dict(counts),
            "source_counts": dict(by_source),
        }
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Audita URLs SINE em discovery_results sem escrever no banco."
    )
    parser.add_argument("--scan-limit", type=int, default=DEFAULT_SCAN_LIMIT)
    parser.add_argument("--max-output", type=int, default=DEFAULT_MAX_OUTPUT)
    args = parser.parse_args(argv)

    if not 1 <= args.max_output <= MAX_OUTPUT:
        parser.error(f"--max-output deve ficar entre 1 e {MAX_OUTPUT}.")

    try:
        report = audit_discoveries(args.scan_limit)
    except Exception as exc:
        print(
            f"ERRO NA AUDITORIA: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return 1

    print("AUDITORIA DO CADASTRO SINE — SOMENTE LEITURA")
    print(f"Linhas examinadas: {report['rows_scanned']}")
    print(f"URLs distintas examinadas: {report['unique_urls_scanned']}")
    print(f"URLs classificadas como SINE/oficiais: {len(report['matches'])}")

    print("\nCONTAGEM POR CADASTRO:")
    for entry in VERIFIED_SINE_SOURCES:
        source_id = entry["source_id"]
        hosts = ", ".join(entry["document_hosts"])
        count = report["source_counts"].get(source_id, 0)
        print(f"- {source_id}: {count} página(s) encontrada(s); hosts documentais permitidos: {hosts}")

    print("\nCLASSIFICAÇÃO:")
    for status, count in sorted(report["status_counts"].items()):
        print(f"- {status}: {count}")

    print(f"\nAMOSTRA (até {args.max_output} URLs):")
    matches = report["matches"][:args.max_output]
    if not matches:
        print("- Nenhuma URL SINE/oficial correspondente no intervalo examinado.")
    for item in matches:
        location = "/".join(
            value for value in (item["municipality"], item["state"]) if value
        ) or "local não identificado"
        print(
            f"- [{item['status']}] {item['source_id'] or 'sem cadastro'} | "
            f"{location} | {item['url']} | visto: {item['last_seen_at']} | "
            f"{item['title']}"
        )

    print("\nLIMITES DESTA AUDITORIA:")
    print("- Não baixa HTML/PDF; confere as URLs armazenadas e o caminho do cadastro.")
    print("- Para uma página cadastrada, o host do PDF final ainda precisa corresponder à lista permitida.")
    print("- Página oficial ou lista oficial não confirma que cada vaga individual continua aberta.")
    print("BANCO: SELECT somente; sem init_db, migração, UPDATE, INSERT ou DELETE.")
    print("CANDIDATAS: não consultadas nem alteradas. FILA: não consultada nem alterada.")
    print("PUBLICAÇÃO: DESATIVADA.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
