"""Auditoria somente de leitura das listas oficiais armazenadas."""
from __future__ import annotations

import argparse
import os
import sys

from app.repository import DATABASE_URL, connect, execute

DEFAULT_DOCUMENT_FRAGMENT = "QUADRO-DE-VAGAS-02.12.2026.pdf"


def audit(document_fragment: str) -> dict:
    if not document_fragment or len(document_fragment) > 300:
        raise ValueError("Trecho do documento inválido (1 a 300 caracteres).")

    conn = connect()
    try:
        if DATABASE_URL:
            # Primeira instrução da transação: impede qualquer escrita.
            conn.execute("SET TRANSACTION READ ONLY")
            conn.execute("SET LOCAL statement_timeout = '15s'")
            table = execute(
                conn,
                """
                SELECT COUNT(*) AS total
                FROM information_schema.tables
                WHERE table_schema = current_schema()
                  AND table_name = 'official_vacancy_listings'
                """,
            ).fetchone()
        else:
            conn.execute("PRAGMA query_only = ON")
            table = execute(
                conn,
                """
                SELECT COUNT(*) AS total
                FROM sqlite_master
                WHERE type = 'table' AND name = 'official_vacancy_listings'
                """,
            ).fetchone()

        if not table or int(table["total"]) != 1:
            raise RuntimeError(
                "Tabela official_vacancy_listings não encontrada. "
                "A auditoria não cria tabelas nem executa migrações."
            )

        pattern = f"%{document_fragment}%"

        def one(sql, params=(pattern,)):
            return execute(conn, sql, params).fetchone()

        def many(sql, params=(pattern,)):
            return execute(conn, sql, params).fetchall()

        totals = one(
            """
            SELECT COUNT(*) AS records,
                   COALESCE(SUM(quantity), 0) AS quantity_sum,
                   COUNT(DISTINCT municipality_name) AS municipalities,
                   COUNT(DISTINCT state) AS states,
                   COUNT(DISTINCT title) AS distinct_titles,
                   SUM(CASE WHEN municipality_name IS NULL OR TRIM(municipality_name) = '' THEN 1 ELSE 0 END) AS missing_municipality,
                   SUM(CASE WHEN title IS NULL OR TRIM(title) = '' THEN 1 ELSE 0 END) AS missing_title,
                   SUM(CASE WHEN quantity IS NULL OR quantity < 1 THEN 1 ELSE 0 END) AS invalid_quantity,
                   MIN(publication_date) AS first_date,
                   MAX(publication_date) AS last_date
            FROM official_vacancy_listings
            WHERE document_url LIKE ?
            """
        )
        if int(totals["records"]) == 0:
            raise RuntimeError(
                "Nenhum registro encontrado para esse PDF. "
                "Confira o trecho do nome do documento."
            )

        statuses = many(
            """
            SELECT status, COUNT(*) AS records, COALESCE(SUM(quantity), 0) AS quantity
            FROM official_vacancy_listings WHERE document_url LIKE ?
            GROUP BY status ORDER BY status
            """
        )
        states = many(
            """
            SELECT state, COUNT(*) AS records, COALESCE(SUM(quantity), 0) AS quantity
            FROM official_vacancy_listings WHERE document_url LIKE ?
            GROUP BY state ORDER BY state
            """
        )
        cities = many(
            """
            SELECT municipality_name, state, COUNT(*) AS records,
                   COALESCE(SUM(quantity), 0) AS quantity
            FROM official_vacancy_listings WHERE document_url LIKE ?
            GROUP BY municipality_name, state
            ORDER BY municipality_name, state LIMIT 25
            """
        )
        titles = many(
            """
            SELECT title, COUNT(*) AS records, COALESCE(SUM(quantity), 0) AS quantity
            FROM official_vacancy_listings WHERE document_url LIKE ?
            GROUP BY title ORDER BY records DESC, title LIMIT 25
            """
        )
        duplicate_keys = one(
            """
            SELECT COUNT(*) AS groups_count FROM (
                SELECT source_key FROM official_vacancy_listings
                WHERE document_url LIKE ? GROUP BY source_key HAVING COUNT(*) > 1
            ) AS duplicated
            """
        )
        repeated_rows = one(
            """
            SELECT COUNT(*) AS groups_count FROM (
                SELECT municipality_name, state, title, quantity, workplace,
                       contract_type, salary, education, experience
                FROM official_vacancy_listings
                WHERE document_url LIKE ?
                GROUP BY municipality_name, state, title, quantity, workplace,
                         contract_type, salary, education, experience
                HAVING COUNT(*) > 1
            ) AS repeated
            """
        )

        return {
            "totals": dict(totals),
            "statuses": [dict(row) for row in statuses],
            "states": [dict(row) for row in states],
            "cities": [dict(row) for row in cities],
            "titles": [dict(row) for row in titles],
            "duplicate_key_groups": int(duplicate_keys["groups_count"]),
            "repeated_content_groups": int(repeated_rows["groups_count"]),
        }
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Auditoria read-only dos registros de listas oficiais."
    )
    parser.add_argument(
        "--document-fragment",
        default=DEFAULT_DOCUMENT_FRAGMENT,
        help="Trecho identificador presente na URL do PDF.",
    )
    args = parser.parse_args()

    if not DATABASE_URL:
        print("ERRO: DATABASE_URL não configurada.", file=sys.stderr)
        return 2
    if os.getenv("PUBLISHING_ENABLED", "false").strip().lower() != "false":
        print("ERRO: PUBLISHING_ENABLED precisa ser false.", file=sys.stderr)
        return 2

    try:
        report = audit(args.document_fragment)
    except Exception as exc:
        print(f"ERRO NA AUDITORIA: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    t = report["totals"]
    expected_records, expected_quantity = 177, 793
    print("AUDITORIA DE LISTAS OFICIAIS — SOMENTE LEITURA")
    print(f"Registros encontrados: {t['records']} (referência: {expected_records})")
    print(f"Soma das quantidades: {t['quantity_sum']} (referência: {expected_quantity})")
    print(f"Municípios: {t['municipalities']} | UFs: {t['states']} | Cargos distintos: {t['distinct_titles']}")
    print(f"Data: {t['first_date']} até {t['last_date']}")
    print(f"Município ausente: {t['missing_municipality'] or 0}")
    print(f"Cargo ausente: {t['missing_title'] or 0}")
    print(f"Quantidade inválida: {t['invalid_quantity'] or 0}")
    print(f"Grupos com chave duplicada: {report['duplicate_key_groups']}")
    print(f"Grupos com conteúdo repetido: {report['repeated_content_groups']}")

    print("\nSTATUS:")
    for row in report["statuses"]:
        print(f"- {row['status']}: {row['records']} linhas / {row['quantity']} vagas")
    print("\nUFs:")
    for row in report["states"]:
        print(f"- {row['state']}: {row['records']} linhas / {row['quantity']} vagas")
    print("\nMUNICÍPIOS (amostra de até 25):")
    for row in report["cities"]:
        print(f"- {row['municipality_name']}/{row['state']}: {row['records']} linhas / {row['quantity']} vagas")
    print("\nCARGOS (amostra de até 25):")
    for row in report["titles"]:
        print(f"- {row['title']}: {row['records']} linhas / {row['quantity']} vagas")

    passed = (
        int(t["records"]) == expected_records
        and int(t["quantity_sum"]) == expected_quantity
        and int(t["missing_municipality"] or 0) == 0
        and int(t["missing_title"] or 0) == 0
        and int(t["invalid_quantity"] or 0) == 0
        and report["duplicate_key_groups"] == 0
    )
    print("\nCANDIDATAS: tabela de candidatas não é consultada nem alterada.")
    print("BANCO: nenhuma escrita ou migração. PUBLICAÇÃO: DESATIVADA.")
    print("RESULTADO: " + ("REFERÊNCIA CONFERIDA" if passed else "DIVERGÊNCIAS PARA REVISÃO"))
    # Não falha o workflow apenas por divergência: preserva o relatório para análise.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
