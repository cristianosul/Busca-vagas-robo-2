"""Auditoria somente leitura das descobertas do piloto municipal do Robô 2."""

import json
import os
import sys
from collections import defaultdict

from app.repository import list_discovery_results

PILOT = {
    "4305108": ("Caxias do Sul", "RS"),
    "3550308": ("São Paulo", "SP"),
    "2611606": ("Recife", "PE"),
}
EXPECTED_PER_CATEGORY = 3
CATEGORIES = ("municipality", "social:facebook")


def main() -> int:
    if not os.getenv("DATABASE_URL", "").strip():
        print("ERRO: DATABASE_URL não configurada.", file=sys.stderr)
        return 2

    # Consulta somente leitura: não chama init_db, Tavily, extração ou gravação.
    rows = list_discovery_results(limit=1000)
    selected = defaultdict(list)

    for row in rows:
        code = str(row.get("municipality_code", ""))
        category = str(row.get("category", ""))
        if code in PILOT and (
            category == f"municipality:{PILOT[code][1]}"
            or category == "social:facebook"
        ):
            key = (code, category)
            if len(selected[key]) < EXPECTED_PER_CATEGORY:
                selected[key].append(row)

    total = 0
    print("AUDITORIA SOMENTE LEITURA — PILOTO MUNICIPAL ROBÔ 2")
    print("Nenhuma alteração será feita no Neon.")
    print("")

    for code, (name, state) in PILOT.items():
        print(f"=== {name}/{state} — IBGE {code} ===")
        for category in (f"municipality:{state}", "social:facebook"):
            items = selected[(code, category)]
            print(f"Categoria: {category} | registros exibidos: {len(items)}")
            for item in items:
                result = item.get("result") or {}
                record = {
                    "id": item.get("id"),
                    "last_seen_at": item.get("last_seen_at"),
                    "category": category,
                    "title": result.get("title", ""),
                    "url": result.get("url", item.get("normalized_url", "")),
                    "snippet": result.get("snippet", ""),
                    "provider": result.get("provider", ""),
                    "query": item.get("query", ""),
                }
                print(json.dumps(record, ensure_ascii=False))
                total += 1
            if len(items) < EXPECTED_PER_CATEGORY:
                print(
                    f"AVISO: esperados até {EXPECTED_PER_CATEGORY}; "
                    f"encontrados {len(items)} nesta categoria."
                )
        print("")

    print(f"TOTAL DE REGISTROS EXIBIDOS: {total}")
    print("AÇÃO: somente SELECT; sem extração, fila ou publicação.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
