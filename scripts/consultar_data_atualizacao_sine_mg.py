from __future__ import annotations
"""Consulta somente o valor do campo público Última atualização do SINE-MG."""
import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "data" / "sine_mg_schema_targets.json"
TARGET_ID = "sine_mg_public_powerbi"
HOST = "wabi-brazil-south-b-primary-api.analysis.windows.net"
MODELS_PATH = "/public/reports/87c59407-9ce3-46a1-b354-11284dbb3dab/modelsAndExploration"
QUERYDATA_PATH = "/public/reports/querydata"
ENTITY = "Ultima atualização"
PROPERTY = "Última atualização"
MAX_BYTES = 1_048_576


def validate_target(raw: object) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("Alvo público ausente ou inválido.")
    if raw.get("allowed_host") != HOST or raw.get("models_path") != MODELS_PATH:
        raise ValueError("Alvo fora da allowlist.")
    if raw.get("models_endpoint") != f"https://{HOST}{MODELS_PATH}":
        raise ValueError("Endpoint fora da allowlist.")
    key, limit = raw.get("resource_key"), raw.get("max_response_bytes")
    if not isinstance(key, str) or not key.strip():
        raise ValueError("Chave pública ausente.")
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_BYTES:
        raise ValueError("Limite de resposta inválido.")
    return dict(raw)


def allowed_url(url: str, method: str) -> bool:
    try:
        p = urlsplit(url)
        common = (
            p.scheme == "https" and p.hostname == HOST and p.port in (None, 443)
            and p.username is None and p.password is None and not p.fragment
        )
        if method == "GET":
            return common and p.path == MODELS_PATH and p.query == "preferReadOnlySession=true"
        if method == "POST":
            return common and p.path == QUERYDATA_PATH and p.query == "synchronous=true"
        return False
    except (TypeError, ValueError):
        return False


def build_payload(model_id: str | int, dataset_id: str, report_id: str) -> dict[str, Any]:
    query = {
        "Version": 2,
        "From": [{"Name": "u", "Entity": ENTITY, "Type": 0}],
        "Select": [{
            "Column": {
                "Expression": {"SourceRef": {"Source": "u"}},
                "Property": PROPERTY,
            },
            "Name": PROPERTY,
        }],
    }
    command = {
        "SemanticQueryDataShapeCommand": {
            "Query": query,
            "Binding": {
                "Primary": {"Groupings": [{"Projections": [0]}]},
                "DataReduction": {
                    "DataVolume": 4,
                    "Primary": {"Window": {"Count": 1}},
                },
                "Version": 1,
            },
        }
    }
    return {
        "version": "1.0.0",
        "queries": [{
            "Query": {"Commands": [command]},
            "CacheKey": "",
            "QueryId": "",
            "ApplicationContext": {
                "DatasetId": dataset_id,
                "Sources": [{"ReportId": report_id}],
            },
        }],
        "cancelQueries": [],
        "modelId": model_id,
    }


async def bounded_body(response: httpx.Response, limit: int) -> bytes:
    body = bytearray()
    async for chunk in response.aiter_bytes():
        if len(body) + len(chunk) > limit:
            raise ValueError("Resposta excedeu o limite seguro.")
        body.extend(chunk)
    return bytes(body)


def extract_single_value(payload: dict[str, Any]) -> Any:
    """Extrai no máximo a primeira célula da única coluna solicitada."""
    results = payload.get("results")
    if not isinstance(results, list) or not results:
        raise ValueError("Power BI não retornou results.")
    result = results[0].get("result") if isinstance(results[0], dict) else None
    data = result.get("data") if isinstance(result, dict) else None
    if not isinstance(data, dict):
        raise ValueError("Resposta sem bloco de dados.")

    descriptor = data.get("descriptor")
    selects = descriptor.get("Select") if isinstance(descriptor, dict) else None
    if not isinstance(selects, list) or len(selects) != 1 or not isinstance(selects[0], dict):
        raise ValueError("Resposta não contém exatamente uma coluna.")
    if (selects[0].get("Name") or selects[0].get("Value")) != PROPERTY:
        raise ValueError("Coluna retornada não autorizada.")

    dsr = data.get("dsr")
    datasets = dsr.get("DS") if isinstance(dsr, dict) else None
    if not isinstance(datasets, list) or not datasets or not isinstance(datasets[0], dict):
        raise ValueError("Resposta sem conjunto de dados.")
    dataset = datasets[0]
    ph = dataset.get("PH")
    if not isinstance(ph, list) or not ph or not isinstance(ph[0], dict):
        raise ValueError("Resposta sem bloco de valores.")
    rows = ph[0].get("DM0")
    if not isinstance(rows, list) or not rows:
        return None

    row = rows[0]
    if not isinstance(row, dict) or not isinstance(row.get("S"), list) or len(row["S"]) != 1:
        raise ValueError("Resposta não contém uma linha de uma coluna.")
    copy_mask, null_mask = row.get("R", 0), row.get("Ø", 0)
    if not isinstance(copy_mask, int) or not isinstance(null_mask, int):
        raise ValueError("Máscaras de compactação inválidas.")
    if copy_mask & 1:
        raise ValueError("Valor depende de linha anterior; leitura interrompida.")
    if null_mask & 1:
        return None

    cells = row.get("C", [])
    if not isinstance(cells, list):
        raise ValueError("Células inválidas.")
    if not cells:
        return None

    value = cells[0]
    dict_name = row["S"][0].get("DN")
    value_dicts = dataset.get("ValueDicts", {})
    dictionary = value_dicts.get(dict_name) if isinstance(value_dicts, dict) and isinstance(dict_name, str) else None
    if isinstance(dictionary, list) and isinstance(value, int) and not isinstance(value, bool):
        if 0 <= value < len(dictionary):
            value = dictionary[value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise ValueError("Valor não escalar; não será exibido.")


async def run(target: dict[str, Any]) -> dict[str, Any]:
    target = validate_target(target)
    limit = min(target["max_response_bytes"], MAX_BYTES)
    headers = {
        "User-Agent": "SINE-MG-Public-Date-ReadOnly-Audit/1.0",
        "Accept": "application/json",
        "Content-Type": "application/json;charset=UTF-8",
        "X-PowerBI-ResourceKey": target["resource_key"],
        "Origin": "https://app.powerbi.com",
        "Referer": "https://app.powerbi.com/",
    }

    async with httpx.AsyncClient(
        timeout=httpx.Timeout(30, connect=15),
        follow_redirects=False,
        headers=headers,
    ) as client:
        models_url = target["models_endpoint"] + "?preferReadOnlySession=true"
        async with client.stream("GET", models_url) as response:
            if not allowed_url(str(response.request.url), "GET"):
                raise ValueError("GET bloqueado pela allowlist.")
            if response.status_code != 200:
                raise RuntimeError(f"modelsAndExploration HTTP {response.status_code}.")
            metadata_raw = await bounded_body(response, limit)

        metadata = json.loads(metadata_raw.decode("utf-8-sig"))
        models = metadata.get("models") if isinstance(metadata, dict) else None
        if not isinstance(models, list) or not models or not isinstance(models[0], dict):
            raise ValueError("Modelo público não identificado.")
        model = models[0]
        model_id, dataset_id = model.get("id"), model.get("dbName")
        if not isinstance(model_id, (str, int)) or isinstance(model_id, bool):
            raise ValueError("ID do modelo inválido.")
        if not isinstance(dataset_id, str) or not dataset_id.strip():
            raise ValueError("ID do conjunto de dados ausente.")

        payload = build_payload(model_id, dataset_id, MODELS_PATH.split("/")[3])
        query = payload["queries"][0]["Query"]["Commands"][0]["SemanticQueryDataShapeCommand"]["Query"]
        if (
            query["From"] != [{"Name": "u", "Entity": ENTITY, "Type": 0}]
            or len(query["Select"]) != 1
            or query["Select"][0]["Name"] != PROPERTY
        ):
            raise ValueError("Consulta excedeu o escopo autorizado.")

        query_url = f"https://{HOST}{QUERYDATA_PATH}?synchronous=true"
        async with client.stream("POST", query_url, json=payload) as response:
            if not allowed_url(str(response.request.url), "POST"):
                raise ValueError("POST bloqueado pela allowlist.")
            if response.status_code != 200:
                raise RuntimeError(f"querydata HTTP {response.status_code}.")
            query_raw = await bounded_body(response, limit)

    value = extract_single_value(json.loads(query_raw.decode("utf-8-sig")))
    return {
        "status": "success",
        "entity_queried": ENTITY,
        "field_queried": PROPERTY,
        "maximum_rows_requested": 1,
        "values_returned": 0 if value is None else 1,
        "last_update_value": value,
        "requests": {"GET modelsAndExploration": 1, "POST querydata": 1},
        "database_access": False,
        "neon_access": False,
        "writes_performed": False,
        "files_created_by_script": False,
        "candidates_created": False,
        "publishing_enabled": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", default=TARGET_ID)
    args = parser.parse_args()
    try:
        if os.getenv("DATABASE_URL", "").strip() or os.getenv("NEON_DATABASE_URL", "").strip():
            raise ValueError("DATABASE_URL e NEON_DATABASE_URL precisam estar vazias.")
        manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
        raw_target = manifest.get("targets", {}).get(args.target)
        result = asyncio.run(run(validate_target(raw_target)))
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        return 0
    except Exception as exc:
        print(json.dumps({
            "status": "blocked_or_failed",
            "error": f"{type(exc).__name__}: {str(exc)[:300]}",
            "maximum_rows_requested": 1,
            "database_access": False,
            "neon_access": False,
            "writes_performed": False,
            "publishing_enabled": False,
        }, ensure_ascii=False, indent=2))
        return 1


if __name__ == "__main__":
    sys.exit(main())
