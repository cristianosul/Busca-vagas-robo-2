"""Inspeciona nomes e tipos das propriedades do esquema público SINE-MG.

Consulta somente modelsAndExploration e conceptualschema. Não chama
querydata, não percorre linhas de tabelas e não acessa banco de dados.
Os endpoints fixos são completados em memória; o manifesto não é alterado.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "data" / "sine_mg_schema_targets.json"
EXPECTED_HOST = "wabi-brazil-south-b-primary-api.analysis.windows.net"
EXPECTED_MODELS_PATH = "/public/reports/87c59407-9ce3-46a1-b354-11284dbb3dab/modelsAndExploration"
SCHEMA_PATH = "/public/reports/conceptualschema"
MAX_REQUESTS = 2
SAFE_PROPERTY_KEYS = {
    "Name", "EdmName", "DataType", "DataCategory", "Hidden", "IsNullable",
    "FormatString", "Ordinal", "Position", "StableName",
}
SAFE_ENTITY_KEYS = {"Name", "EdmName", "Hidden", "StableName"}
MAX_ENTITIES = 50
MAX_PROPERTIES_PER_ENTITY = 200
MAX_SCALAR_LENGTH = 160


def normalize_target(raw_target: object) -> dict[str, Any]:
    """Valida a configuração existente e completa rotas fixas em memória."""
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


def allowed_url(url: str, target: dict[str, Any], method: str) -> bool:
    """Autoriza somente os dois endpoints/metodos definidos para o SINE-MG."""
    try:
        parsed = urlsplit(url)
        common = (
            parsed.scheme == "https" and parsed.hostname == target["allowed_host"]
            and parsed.port in (None, 443) and parsed.username is None
            and parsed.password is None and not parsed.fragment
        )
        if method == "GET":
            return parsed_common_path(common, parsed, target["models_path"], "preferReadOnlySession=true")
        if method == "POST":
            return common and parsed.path == target["schema_path"] and not parsed.query
        return False
    except (KeyError, TypeError, ValueError):
        return False


def parsed_common_path(common: bool, parsed, path: str, query: str) -> bool:
    return common and parsed.path == path and parsed.query == query


def safe_scalar(value: Any) -> str | int | float | bool | None:
    """Mantém apenas escalares curtos; objetos/listas nunca são serializados."""
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value if value == value and abs(value) != float("inf") else None
    if isinstance(value, str):
        return value[:MAX_SCALAR_LENGTH]
    return None


def _safe_metadata(source: dict[str, Any], allowed: set[str]) -> dict[str, Any]:
    output: dict[str, Any] = {}
    for key in allowed:
        if key in source:
            value = safe_scalar(source[key])
            if value is not None:
                output[key] = value
    return output


def inspect_schema(payload: Any) -> dict[str, Any]:
    """Extrai apenas metadados em schemas[*].schema.Entities[*].Properties."""
    if not isinstance(payload, dict):
        raise ValueError("Resposta conceptualschema não é um objeto JSON.")
    schemas = payload.get("schemas")
    if not isinstance(schemas, list):
        raise ValueError("Campo schemas ausente ou inválido.")
    entities_out: list[dict[str, Any]] = []
    for schema_item in schemas[:10]:
        if not isinstance(schema_item, dict):
            continue
        schema = schema_item.get("schema")
        if not isinstance(schema, dict):
            continue
        entities = schema.get("Entities")
        if not isinstance(entities, list):
            continue
        for entity in entities[:MAX_ENTITIES]:
            if not isinstance(entity, dict):
                continue
            entity_meta = _safe_metadata(entity, SAFE_ENTITY_KEYS)
            properties = entity.get("Properties")
            if not isinstance(properties, list):
                properties = []
            fields: list[dict[str, Any]] = []
            for prop in properties[:MAX_PROPERTIES_PER_ENTITY]:
                if not isinstance(prop, dict):
                    continue
                field_meta = _safe_metadata(prop, SAFE_PROPERTY_KEYS)
                if not isinstance(field_meta.get("Name"), str):
                    continue
                fields.append(field_meta)
            entities_out.append({
                "entity": entity_meta.get("Name", "(sem nome)"),
                "entity_metadata": entity_meta,
                "property_count_reported": len(properties),
                "fields_returned": len(fields),
                "fields": fields,
            })
    return {
        "entity_count": len(entities_out),
        "entities": entities_out,
        "metadata_only": True,
        "row_values_included": False,
    }


async def read_limited(response: httpx.Response, limit: int) -> bytes:
    body = bytearray()
    async for chunk in response.aiter_bytes():
        if len(body) + len(chunk) > limit:
            raise ValueError(f"Resposta excedeu o limite de {limit} bytes.")
        body.extend(chunk)
    return bytes(body)


async def run(target: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {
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
        "User-Agent": "SINE-MG-Schema-Fields-Inspector/1.1",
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
            result["models_http_status"] = response.status_code
            if not allowed_url(str(response.request.url), target, "GET"):
                raise ValueError("GET fora da allowlist.")
            if response.status_code != 200:
                raise RuntimeError(f"modelsAndExploration HTTP {response.status_code}")
            models_raw = await read_limited(response, target["max_response_bytes"])
        models = json.loads(models_raw.decode("utf-8-sig"))
        model_list = models.get("models") if isinstance(models, dict) else None
        if not isinstance(model_list, list) or not model_list or not isinstance(model_list[0], dict):
            raise ValueError("models[0] ausente ou inválido.")
        model_id = model_list[0].get("id")
        if not isinstance(model_id, (str, int)) or isinstance(model_id, bool):
            raise ValueError("ID do modelo inválido.")
        async with client.stream("POST", target["schema_endpoint"], json={"modelIds": [model_id]}) as response:
            result["schema_http_status"] = response.status_code
            if not allowed_url(str(response.request.url), target, "POST"):
                raise ValueError("POST fora da allowlist.")
            if response.status_code != 200:
                raise RuntimeError(f"conceptualschema HTTP {response.status_code}")
            schema_raw = await read_limited(response, target["max_response_bytes"])
    schema_payload = json.loads(schema_raw.decode("utf-8-sig"))
    result["models_body_bytes"] = len(models_raw)
    result["schema_body_bytes"] = len(schema_raw)
    result["inspection"] = inspect_schema(schema_payload)
    result["interpretation"] = (
        "Nomes e tipos de propriedades obtidos somente do conceptualschema. "
        "Nenhuma linha de vaga foi consultada."
    )
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", required=True)
    args = parser.parse_args()
    try:
        manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
        target = normalize_target(manifest.get("targets", {}).get(args.target))
        if not allowed_url(target["models_endpoint"] + "?preferReadOnlySession=true", target, "GET"):
            raise ValueError("Endpoint GET não autorizado.")
        if not allowed_url(target["schema_endpoint"], target, "POST"):
            raise ValueError("Endpoint POST não autorizado.")
        result = asyncio.run(run(target))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:
        print(json.dumps({
            "error": f"{type(exc).__name__}: {str(exc)[:400]}",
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
