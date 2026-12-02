"""Auditoria somente leitura das descobertas do piloto municipal do Robô 2."""
import json
import os
import sys
from collections import defaultdict
from app.discovery_quality import assess_discovery
from app.repository import list_discovery_results

PILOT = {
    "4305108": ("Caxias do Sul", "RS"),
    "3550308": ("São Paulo", "SP"),
    "2611606": ("Recife", "PE"),
}
EXPECTED_PER_CATEGORY = 3

def main():
    if not os.getenv("DATABASE_URL", "").strip():
        print("ERRO: DATABASE_URL não configurada.", file=sys.stderr)
        return 2
    # Somente SELECT: sem init_db, Tavily, extração ou gravação.
    rows = list_discovery_results(limit=1000)
    selected = defaultdict(list)
    for row in rows:
        code, category = str(row.get("municipality_code", "")), str(row.get("category", ""))
        if code in PILOT and category in (f"municipality:{PILOT[code][1]}", "social:facebook"):
            if len(selected[(code, category)]) < EXPECTED_PER_CATEGORY:
                selected[(code, category)].append(row)
    total = 0
    print("AUDITORIA SOMENTE LEITURA — PILOTO MUNICIPAL ROBÔ 2")
    print("Nenhuma alteração será feita no Neon.")
    print("Classificação auxiliar: não aprova, não exclui e não cria candidatas.")
    for code, (name, state) in PILOT.items():
        print(f"=== {name}/{state} — IBGE {code} ===")
        for category in (f"municipality:{state}", "social:facebook"):
            items = selected[(code, category)]
            print(f"Categoria: {category} | registros exibidos: {len(items)}")
            for item in items:
                result = item.get("result") or {}
                quality = assess_discovery(result, municipality_name=name, state=state)
                record = {
                    "id": item.get("id"),
                    "last_seen_at": item.get("last_seen_at"),
                    "last_seen_at_is_not_publication_date": True,
                    "category": category,
                    "title": result.get("title", ""),
                    "url": result.get("url", item.get("normalized_url", "")),
                    "snippet": result.get("snippet", ""),
                    "provider": result.get("provider", ""),
                    "quality": quality,
                }
                print(json.dumps(record, ensure_ascii=False))
                total += 1
            if len(items) < EXPECTED_PER_CATEGORY:
                print(f"AVISO: esperados até {EXPECTED_PER_CATEGORY}; encontrados {len(items)}.")
    print(f"TOTAL DE REGISTROS EXIBIDOS: {total}")
    print("AÇÃO: somente SELECT; sem extração, fila, aprovação ou publicação.")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
