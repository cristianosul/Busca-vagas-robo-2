"""Inspeciona a estrutura de entidades do conceptualschema do Power BI.

Somente metadados; não chama querydata nem lê linhas de dados.
Os caminhos dos dois endpoints são fixos e completados em memória.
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
SAFE_SCALAR_KEYS = {
    "name", "displayname", "caption", "description", "datatype", "type",
    "kind", "objecttype", "isnullable", "ishidden", "formatstring",
    "queryref", "expressiontype", "mode", "cardinality", "sourcecolumn",
    "lineagetag", "ordinal", "position",
}
CONTAINER_KEYS = {
    "entities", "attributes", "columns", "fields", "properties", "measures",
    "hierarchies", "levels", "relationships",
}


def normalize_target(raw_target: object) -> dict:
    """Valida o alvo e cria apenas em memória a rota fixa conceptualschema."""
    if not isinstance(raw_target, dict):
        raise ValueError("Alvo ausente ou inválido no manifesto.")
    target = dict(raw_target)
    if target.get("allowed_host") != EXPECTED_HOST:
        raise ValueError("Host do manifesto não corresponde ao alvo autorizado.")
    if target.get("models_path") != EXPECTED_MODELS_PATH:
        raise ValueError("Caminho modelsAndExploration não autorizado.")
    if target.get("models_endpoint") != f"https://{EXPECTED_HOST}{EXPECTED_MODELS_PATH}":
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


def allowed_url(url, target, method):
    try:
        parsed = urlsplit(url)
        common = (
            parsed.scheme == "https" and parsed.hostname == target["allowed_host"]
            and parsed.port in (None, 443) and parsed.username is None
            and parsed.password is None and not parsed.fragment
        )
        if method == "GET":
            return (
                common and parsed.path == target["models_path"]
                and parsed.query == "preferReadOnlySession=true"
            )
        if method == "POST":
            return common and parsed.path == target["schema_path"] and not parsed.query
        return False
    except (ValueError, TypeError, KeyError):
        return False


def safe_value(value):
    if isinstance(value, (str, int, float, bool)) or value is None:
        return str(value)[:180] if value is not None else None
    return None


def inspect_entities(payload):
    entities = []
    structural = []
    visited = 0

    def walk(node, path="$", depth=0):
        nonlocal visited
        if visited > 10000 or depth > 35:
            return
        visited += 1
        if isinstance(node, dict):
            for key, value in node.items():
                lower = str(key).lower()
                current_path = f"{path}.{key}"
                if lower in CONTAINER_KEYS and isinstance(value, (list, dict)):
                    structural.append({
                        "path": current_path[:260],
                        "kind": type(value).__name__,
                        "count": len(value),
                    })
                    if lower == "entities":
                        entity_values = list(value.values()) if isinstance(value, dict) else value
                        for idx, entity in enumerate(entity_values):
                            if not isinstance(entity, dict):
                                continue
                            info = {
                                "path": f"{current_path}[{idx}]",
                                "keys": list(entity.keys())[:100],
                                "metadata": {},
                                "nested": [],
                            }
                            for entity_key, entity_value in entity.items():
                                entity_key_lower = str(entity_key).lower()
                                if entity_key_lower in SAFE_SCALAR_KEYS:
                                    scalar = safe_value(entity_value)
                                    if scalar is not None:
                                        info["metadata"][str(entity_key)] = scalar
                                if isinstance(entity_value, (dict, list)):
                                    child_keys = []
                                    if isinstance(entity_value, dict):
                                        child_keys = list(entity_value.keys())[:100]
                                    elif entity_value and isinstance(entity_value[0], dict):
                                        child_keys = list(entity_value[0].keys())[:100]
                                    info["nested"].append({
                                        "key": str(entity_key)[:100],
                                        "kind": type(entity_value).__name__,
                                        "count": len(entity_value),
                                        "child_keys": child_keys,
                                    })
                            entities.append(info)
                if isinstance(value, (dict, list)):
                    walk(value, current_path, depth + 1)
        elif isinstance(node, list):
            for index, value in enumerate(node[:2000]):
                if isinstance(value, (dict, list)):
                    walk(value, f"{path}[{index}]", depth + 1)

    walk(payload)
    seen = set()
    output = []
    for entity in entities:
        signature = (entity["path"], tuple(entity["keys"]))
        if signature not in seen:
            seen.add(signature)
            output.append(entity)
    return {
        "root_keys": list(payload.keys())[:80] if isinstance(payload, dict) else [],
        "entity_count": len(output),
        "entities": output[:100],
        "structural_blocks": structural[:300],
        "schema_only": True,
        "row_values_included": False,
    }


async def read_limited(response, limit):
    data = bytearray()
    async for chunk in response.aiter_bytes():
        if len(data) + len(chunk) > limit:
            raise ValueError(f"Resposta excedeu {limit} bytes.")
        data.extend(chunk)
    return bytes(data)


async def run(target):
    output = {
        "request_limit": MAX_REQUESTS,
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
        "User-Agent": "SINE-MG-Public-Schema-Inspector/1.2",
        "Accept": "application/json",
        "X-PowerBI-ResourceKey": target["resource_key"],
        "Referer": "https://app.powerbi.com/",
        "ActivityId": str(uuid.uuid4()),
        "RequestId": str(uuid.uuid4()),
    }
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(30, connect=15), follow_redirects=False, headers=headers
    ) as client:
        models_url = target["models_endpoint"] + "?preferReadOnlySession=true"
        async with client.stream("GET", models_url) as response:
            output["models_http_status"] = response.status_code
            if not allowed_url(str(response.request.url), target, "GET"):
                raise ValueError("GET fora da allowlist")
            if response.status_code != 200:
                raise RuntimeError(f"modelsAndExploration HTTP {response.status_code}")
            models_raw = await read_limited(response, target["max_response_bytes"])
        models = json.loads(models_raw.decode("utf-8-sig"))
        model_list = models.get("models") if isinstance(models, dict) else None
        if not isinstance(model_list, list) or not model_list or not isinstance(model_list[0], dict):
            raise ValueError("models[0] ausente")
        model_id = model_list[0].get("id")
        if not isinstance(model_id, (str, int)) or isinstance(model_id, bool):
            raise ValueError("model id inválido")
        async with client.stream("POST", target["schema_endpoint"], json={"modelIds": [model_id]}) as response:
            output["schema_http_status"] = response.status_code
            if not allowed_url(str(response.request.url), target, "POST"):
                raise ValueError("POST fora da allowlist")
            if response.status_code != 200:
                raise RuntimeError(f"conceptualschema HTTP {response.status_code}")
            schema_raw = await read_limited(response, target["max_response_bytes"])
        schema = json.loads(schema_raw.decode("utf-8-sig"))
    output["models_body_bytes"] = len(models_raw)
    output["schema_body_bytes"] = len(schema_raw)
    output["inspection"] = inspect_entities(schema)
    output["interpretation"] = (
        "Inspeção de metadados de entidades e propriedades. "
        "Nenhuma linha de vaga foi consultada."
    )
    return output


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", required=True)
    args = parser.parse_args()
    try:
        manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
        target = normalize_target(manifest.get("targets", {}).get(args.target))
        if not allowed_url(target["models_endpoint"] + "?preferReadOnlySession=true", target, "GET"):
            raise ValueError("GET não autorizado")
        if not allowed_url(target["schema_endpoint"], target, "POST"):
            raise ValueError("POST não autorizado")
        result = asyncio.run(run(target))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:
        print(json.dumps({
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
