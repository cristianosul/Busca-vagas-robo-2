from __future__ import annotations

"""Exibe somente as mesmas cinco linhas já limitadas pelo leitor público SINE-MG."""

import asyncio
import importlib.util
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
READER_PATH = ROOT / "scripts" / "ler_ate_5_registros_sine_mg.py"
MANIFEST_PATH = ROOT / "data" / "sine_mg_schema_targets.json"

spec = importlib.util.spec_from_file_location("sine_mg_reader", READER_PATH)
if spec is None or spec.loader is None:
    raise RuntimeError("Não foi possível carregar o leitor SINE-MG.")
reader = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reader)

captured_rows: list[dict] = []
original_parser = reader.parse_querydata_rows

def capture_at_most_five(payload, maximum=reader.MAX_RECORDS):
    rows = original_parser(payload, maximum)
    if len(rows) > 5:
        raise RuntimeError("Proteção acionada: mais de cinco registros.")
    captured_rows.extend(rows)
    return rows

reader.parse_querydata_rows = capture_at_most_five

def main() -> int:
    if os.getenv("DATABASE_URL", "").strip() or os.getenv("NEON_DATABASE_URL", "").strip():
        raise RuntimeError("Banco/Neon precisam permanecer desconectados.")
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    target = manifest.get("targets", {}).get(reader.TARGET_ID)
    result = asyncio.run(reader.run_read(target))
    if len(captured_rows) > 5:
        raise RuntimeError("Proteção acionada: limite excedido.")
    result["individual_records_printed"] = True
    result["records"] = captured_rows
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
