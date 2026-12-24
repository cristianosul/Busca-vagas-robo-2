"""Consulta somente metadados do esquema público do painel SINE-MG.

Faz um GET de modelsAndExploration e um POST de conceptualschema.
Não chama querydata, não lê registros de vagas, não usa banco e não grava dados.
O manifesto permanece mínimo: os caminhos fixos são definidos neste código.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import httpx

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "data" / "sine_mg_schema_targets.json"
EXPECTED_HOST = "wabi-brazil-south-b-primary-api.analysis.windows.net"
EXPECTED_MODELS_PATH = "/public/reports/87c59407-9ce3-46a1-b354-11284dbb3dab/modelsAndExploration"
SCHEMA_PATH = "/public/reports/conceptualschema"
MAX_REQUESTS = 2
MAX_TABLES = 100
MAX_COLUMNS_PER_TABLE = 100


def normalize_target(raw_target: object) -> dict:
    """Completa em memória o alvo do manifesto, sem alterar o arquivo.

    Somente o host e o caminho público esperados são aceitos. O segundo
    endpoint é constante e não pode ser substituído por querydata.
    """
    if not isinstance(raw_target, dict):
        raise ValueError("Alvo ausente ou inválido no manifesto.")
    target = dict(raw_target)
    expected_models_endpoint = f"https://{EXPECTED_HOST}{EXPECTED_MODELS_PATH}"
    if target.get("allowed_host") != EXPECTED_HOST:
        raise ValueError("Host do manifesto não corresponde ao alvo autorizado.")
    if target.get("models_path") != EXPECTED_MODELS_PATH:
        raise ValueError("Caminho modelsAndExploration não autorizado.")
    if target.get("models_endpoint") != expected_models_endpoint:
        raise ValueError("URL modelsAndExploration não corresponde ao caminho autorizado.")
    if not isinstance(target.get("resource_key"), str) or not target["resource_key"].strip():
        raise ValueError("Chave pública do recurso ausente.")
    limit = target.get("max_response_bytes")
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 2 * 1024 * 1024:
        raise ValueError("Limite de resposta ausente ou inválido.")
    target["schema_path"] = SCHEMA_PATH
    target["schema_endpoint"] = f"https://{EXPECTED_HOST}{SCHEMA_PATH}"
    target["max_requests"] = MAX_REQUESTS
    return target


def allowed_url(url: str, target: dict, method: str) -> bool:
    """Autoriza somente GET modelsAndExploration e POST conceptualschema."""
    try:
        parsed = urlsplit(url)
        common = (
            parsed.scheme == "https"
            and parsed.hostname == target["allowed_host"]
            and parsed.port in (None, 443)
            and parsed.username is None
            and parsed.password is None
            and not parsed.fragment
        )
        if method == "GET":
            return (
                common
                and parsed.path == target["models_path"]
                and parsed.query == "preferReadOnlySession=true"
            )
        if method == "POST":
            return common and parsed.path == target["schema_path"] and not parsed.query
        return False
    except (ValueError, TypeError, KeyError):
        return False


def _first_string(obj: dict, keys: tuple[str, ...]) -> str | None:
    for key in keys:
        value = obj.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:160]
    return None


def _as_items(value):
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        return list(value.values())
    return []


def summarize_schema(payload: object) -> dict:
    """Retorna somente nomes de tabelas/colunas e tipos; nunca linhas."""
    tables_out: list[dict] = []
    structural_paths: list[dict] = []
    visited = 0

    def walk(node, path="$", depth=0):
        nonlocal visited
        if visited >= 6000 or depth > 30:
            return
        visited += 1
        if isinstance(node, dict):
            for key, value in node.items():
                lower = str(key).lower()
                child_path = f"{path}.{str(key)[:80]}"
                if lower in {"tables", "entities", "columns", "fields", "measures"}:
                    count = len(value) if isinstance(value, (list, dict)) else None
                    structural_paths.append({"path": child_path[:240], "kind": type(value).__name__, "count": count})
                if lower in {"tables", "entities"}:
                    for table_node in _as_items(value):
                        if not isinstance(table_node, dict):
                            continue
                        table_name = _first_string(table_node, ("name", "displayName", "caption"))
                        cols_value = None
                        for col_key in ("columns", "Columns", "fields", "Fields", "properties", "Properties"):
                            if col_key in table_node:
                                cols_value = table_node[col_key]
                                break
                        columns_out = []
                        for col_node in _as_items(cols_value):
                            if not isinstance(col_node, dict):
                                continue
                            col_name = _first_string(col_node, ("name", "displayName", "caption"))
                            if not col_name:
                                continue
                            dtype = _first_string(col_node, ("dataType", "type", "kind"))
                            columns_out.append({"name": col_name, "type": dtype})
                            if len(columns_out) >= MAX_COLUMNS_PER_TABLE:
                                break
                        if table_name or columns_out:
                            tables_out.append({
                                "name": table_name or "(sem nome no esquema)",
                                "columns_count_reported": len(_as_items(cols_value)),
                                "columns": columns_out,
                            })
                            if len(tables_out) >= MAX_TABLES:
                                break
                for key, value in node.items():
                    if isinstance(value, (dict, list)):
                        walk(value, f"{path}.{str(key)[:80]}", depth + 1)
        elif isinstance(node, list):
            for index, value in enumerate(node[:1500]):
                if isinstance(value, (dict, list)):
                    walk(value, f"{path}[{index}]", depth + 1)

    walk(payload)
    unique = {}
    for table in tables_out:
        key = table["name"]
        old = unique.get(key)
        if old is None or len(table["columns"]) > len(old["columns"]):
            unique[key] = table
    return {
        "root_type": type(payload).__name__,
        "root_keys": list(payload.keys())[:80] if isinstance(payload, dict) else [],
        "tables": list(unique.values())[:MAX_TABLES],
        "structural_blocks": structural_paths[:300],
        "schema_only": True,
        "row_values_included": False,
    }


async def _read_limited(response: httpx.Response, maximum: int) -> bytes:
    body = bytearray()
    async for chunk in response.aiter_bytes():
        if len(body) + len(chunk) > maximum:
            raise ValueError(f"Resposta excedeu o limite de {maximum} bytes; interrompida.")
        body.extend(chunk)
    return bytes(body)


async def run(target: dict) -> dict:
    result = {
        "target_id": "sine_mg_public_powerbi",
        "request_limit": MAX_REQUESTS,
        "requests_expected": ["GET modelsAndExploration", "POST conceptualschema"],
        "querydata_called": False,
        "table_rows_read": False,
        "records_read": 0,
        "database_access": False,
        "neon_access": False,
        "writes_performed": False,
        "candidates_created": False,
        "publishing_enabled": False,
    }
    headers = {
        "User-Agent": "SINE-MG-Public-Schema-Audit/1.1",
        "Accept": "application/json",
        "X-PowerBI-ResourceKey": target["resource_key"],
        "Referer": "https://app.powerbi.com/",
        "ActivityId": str(uuid.uuid4()),
        "RequestId": str(uuid.uuid4()),
    }
    timeout = httpx.Timeout(30.0, connect=15.0)
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False, headers=headers) as client:
        models_url = target["models_endpoint"] + "?preferReadOnlySession=true"
        async with client.stream("GET", models_url) as response:
            result["models_http_status"] = response.status_code
            if not allowed_url(str(response.request.url), target, "GET"):
                raise ValueError("GET fora da allowlist exata.")
            if response.status_code != 200:
                raise RuntimeError(f"modelsAndExploration respondeu HTTP {response.status_code}.")
            raw = await _read_limited(response, target["max_response_bytes"])
        models_payload = json.loads(raw.decode("utf-8-sig"))
        models = models_payload.get("models") if isinstance(models_payload, dict) else None
        if not isinstance(models, list) or not models or not isinstance(models[0], dict):
            raise ValueError("O JSON não contém models[0] utilizável.")
        model_id = models[0].get("id")
        if not isinstance(model_id, (str, int)) or isinstance(model_id, bool):
            raise ValueError("ID do modelo ausente ou inválido.")
        async with client.stream("POST", target["schema_endpoint"], json={"modelIds": [model_id]}) as response:
            result["schema_http_status"] = response.status_code
            if not allowed_url(str(response.request.url), target, "POST"):
                raise ValueError("POST fora da allowlist exata.")
            if response.status_code != 200:
                body = await _read_limited(response, 4096)
                result["schema_error_excerpt"] = body.decode("utf-8", errors="replace")[:800]
                raise RuntimeError(f"conceptualschema respondeu HTTP {response.status_code}.")
            schema_raw = await _read_limited(response, target["max_response_bytes"])
        schema_payload = json.loads(schema_raw.decode("utf-8-sig"))
        result["models_body_bytes"] = len(raw)
        result["schema_body_bytes"] = len(schema_raw)
        result["schema"] = summarize_schema(schema_payload)
        result["interpretation"] = (
            "Somente metadados de tabelas/colunas foram consultados. "
            "Nenhuma linha de vaga foi lida; a consulta de até 5 registros será uma etapa separada."
        )
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", required=True)
    args = parser.parse_args()
    try:
        manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
        raw_target = manifest.get("targets", {}).get(args.target)
        target = normalize_target(raw_target)
        if not allowed_url(target["models_endpoint"] + "?preferReadOnlySession=true", target, "GET"):
            raise ValueError("URL GET fora da allowlist.")
        if not allowed_url(target["schema_endpoint"], target, "POST"):
            raise ValueError("URL POST fora da allowlist.")
        output = asyncio.run(run(target))
        print(json.dumps(output, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:
        print(json.dumps({
            "target_id": "sine_mg_public_powerbi",
            "error": f"{type(exc).__name__}: {str(exc)[:500]}",
            "request_limit": MAX_REQUESTS,
            "querydata_called": False,
            "records_read": 0,
            "database_access": False,
            "neon_access": False,
            "writes_performed": False,
            "publishing_enabled": False,
        }, ensure_ascii=False, indent=2))
        return 1


if __name__ == "__main__":
    sys.exit(main())
