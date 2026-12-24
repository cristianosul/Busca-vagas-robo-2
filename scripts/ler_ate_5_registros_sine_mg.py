from __future__ import annotations

"""Leitura pontual, pública e somente leitura do Power BI SINE-MG.

Faz exatamente 1 GET de modelsAndExploration e 1 POST de querydata.
A consulta solicita no máximo 5 linhas e o parser nunca materializa mais de 5.
Não usa banco, Neon, disco, arquivos de saída, fila, candidatos ou publicação.
Os logs exibem somente resumo agregado; nenhuma linha individual é impressa.
"""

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
DEFAULT_MANIFEST = ROOT / "data" / "sine_mg_schema_targets.json"
TARGET_ID = "sine_mg_public_powerbi"
EXPECTED_HOST = "wabi-brazil-south-b-primary-api.analysis.windows.net"
EXPECTED_MODELS_PATH = (
    "/public/reports/87c59407-9ce3-46a1-b354-11284dbb3dab/modelsAndExploration"
)
QUERYDATA_PATH = "/public/reports/querydata"
MAX_RECORDS = 5
MAX_RESPONSE_BYTES = 1_048_576
TIMEOUT = httpx.Timeout(30.0, connect=15.0)

# Os nomes abaixo foram confirmados no conceptualschema público do relatório.
DIMENSIONS = (
    ("Município", "Município"),
    ("Mesorregião", "Mesorregião"),
    ("Unidade SINE", "Unidade SINE"),
    ("Ocupação", "Ocupação"),
    ("PCD", "PCD"),
)
MEASURES = (
    ("Vagas para PCD", "Vagas para PCD"),
    ("Vagas para não PCD", "Vagas para não PCD"),
    ("Total de Vagas", "Total de Vagas"),
)


def _validate_target(target: object) -> dict[str, Any]:
    if not isinstance(target, dict):
        raise ValueError("Alvo público ausente ou inválido no manifesto.")
    if target.get("allowed_host") != EXPECTED_HOST:
        raise ValueError("Host não autorizado; nenhum pedido foi feito.")
    if target.get("models_path") != EXPECTED_MODELS_PATH:
        raise ValueError("Caminho de metadados não autorizado; nenhum pedido foi feito.")
    expected_url = f"https://{EXPECTED_HOST}{EXPECTED_MODELS_PATH}"
    if target.get("models_endpoint") != expected_url:
        raise ValueError("Endpoint de metadados não autorizado; nenhum pedido foi feito.")
    key = target.get("resource_key")
    if not isinstance(key, str) or not key.strip():
        raise ValueError("Chave pública do relatório ausente no manifesto.")
    limit = target.get("max_response_bytes")
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_RESPONSE_BYTES:
        raise ValueError("Limite de resposta ausente ou fora do limite seguro.")
    return dict(target)


def _allowed_url(url: str, *, method: str, target: dict[str, Any]) -> bool:
    try:
        parsed = urlsplit(url)
        common = (
            parsed.scheme == "https"
            and parsed.hostname == EXPECTED_HOST
            and parsed.port in (None, 443)
            and parsed.username is None
            and parsed.password is None
            and not parsed.fragment
        )
        if method == "GET":
            return (
                common
                and parsed.path == EXPECTED_MODELS_PATH
                and parsed.query == "preferReadOnlySession=true"
            )
        if method == "POST":
            return common and parsed.path == QUERYDATA_PATH and parsed.query == "synchronous=true"
        return False
    except (TypeError, ValueError):
        return False


def _source_ref(alias: str) -> dict[str, Any]:
    return {"Column": {"Expression": {"SourceRef": {"Source": alias}}}}


def build_query_payload(model_id: str | int, dataset_id: str, report_id: str) -> dict[str, Any]:
    alias = "v"
    source = {"Name": alias, "Entity": "vagas drive", "Type": 0}
    select: list[dict[str, Any]] = []
    for field, output_name in DIMENSIONS:
        select.append({
            "Column": {
                "Expression": {"SourceRef": {"Source": alias}},
                "Property": field,
            },
            "Name": output_name,
        })
    for field, output_name in MEASURES:
        select.append({
            "Aggregation": {
                "Expression": {
                    "Column": {
                        "Expression": {"SourceRef": {"Source": alias}},
                        "Property": field,
                    }
                },
                "Function": 0,
            },
            "Name": output_name,
        })

    query = {"Version": 2, "From": [source], "Select": select}
    projections = list(range(len(select)))
    command = {
        "SemanticQueryDataShapeCommand": {
            "Query": query,
            "Binding": {
                "Primary": {"Groupings": [{"Projections": projections}]},
                "DataReduction": {
                    "DataVolume": 4,
                    "Primary": {"Window": {"Count": MAX_RECORDS}},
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


def _resolve_dictionary_value(value: Any, descriptor: dict[str, Any], value_dicts: dict[str, Any]) -> Any:
    dictionary_name = descriptor.get("DN")
    if dictionary_name and isinstance(value, int) and not isinstance(value, bool):
        values = value_dicts.get(dictionary_name)
        if isinstance(values, list) and 0 <= value < len(values):
            return values[value]
    return value


def parse_querydata_rows(payload: dict[str, Any], maximum: int = MAX_RECORDS) -> list[dict[str, Any]]:
    """Decodifica no máximo `maximum` linhas da resposta comprimida do Power BI."""
    if maximum != MAX_RECORDS:
        # Mantém o limite desta etapa fixo, mesmo se alguém alterar a chamada.
        raise ValueError("Esta rotina está fixada em exatamente no máximo cinco registros.")
    results = payload.get("results")
    if not isinstance(results, list) or not results:
        raise ValueError("Resposta sem results do Power BI.")
    result = results[0].get("result") if isinstance(results[0], dict) else None
    data = result.get("data") if isinstance(result, dict) else None
    if not isinstance(data, dict):
        raise ValueError("Resposta sem bloco de dados esperado.")
    descriptor_block = data.get("descriptor")
    select_descriptors = descriptor_block.get("Select") if isinstance(descriptor_block, dict) else None
    dsr = data.get("dsr")
    datasets = dsr.get("DS") if isinstance(dsr, dict) else None
    if not isinstance(select_descriptors, list) or not isinstance(datasets, list) or not datasets:
        raise ValueError("Formato de resposta do Power BI não reconhecido.")
    dataset = datasets[0]
    value_dicts = dataset.get("ValueDicts", {}) if isinstance(dataset, dict) else {}
    if not isinstance(value_dicts, dict):
        value_dicts = {}
    ph = dataset.get("PH") if isinstance(dataset, dict) else None
    if not isinstance(ph, list) or not ph or not isinstance(ph[0], dict):
        raise ValueError("Resposta sem bloco PH.")
    raw_rows = ph[0].get("DM0")
    if not isinstance(raw_rows, list) or not raw_rows:
        return []

    first_schema = raw_rows[0].get("S") if isinstance(raw_rows[0], dict) else None
    if not isinstance(first_schema, list):
        raise ValueError("A primeira linha não trouxe o esquema de colunas.")
    column_count = len(first_schema)
    if not 1 <= column_count <= 30:
        raise ValueError("Quantidade de colunas inesperada; leitura interrompida.")

    headers_by_id: dict[str, str] = {}
    for item in select_descriptors:
        if isinstance(item, dict) and isinstance(item.get("Value"), str):
            label = item.get("Name")
            if not isinstance(label, str) or not label:
                label = item["Value"]
            headers_by_id[item["Value"]] = label

    column_names: list[str] = []
    column_dictionaries: list[list[Any] | None] = []
    for i in range(column_count):
        col = first_schema[i]
        if not isinstance(col, dict) or not isinstance(col.get("N"), str):
            raise ValueError("Descritor de coluna inválido.")
        column_names.append(headers_by_id.get(col["N"], col["N"]))
        dict_name = col.get("DN")
        dictionary = value_dicts.get(dict_name) if isinstance(dict_name, str) else None
        column_dictionaries.append(dictionary if isinstance(dictionary, list) else None)

    previous = [None] * column_count
    output: list[dict[str, Any]] = []
    # A iteração é deliberadamente truncada antes de tocar em uma sexta linha.
    for raw in raw_rows[:MAX_RECORDS]:
        if not isinstance(raw, dict):
            continue
        cells = raw.get("C", [])
        if not isinstance(cells, list):
            raise ValueError("Linha de dados inválida.")
        copy_mask = raw.get("R", 0)
        null_mask = raw.get("Ø", 0)
        if not isinstance(copy_mask, int) or not isinstance(null_mask, int):
            raise ValueError("Máscara de compactação inválida.")
        current: list[Any] = [None] * column_count
        cell_index = 0
        bit = 1
        for col_index in range(column_count):
            if copy_mask & bit:
                value = previous[col_index]
            elif null_mask & bit:
                value = None
            elif cell_index < len(cells):
                value = cells[cell_index]
                dictionary = column_dictionaries[col_index]
                if dictionary is not None and isinstance(value, int) and not isinstance(value, bool):
                    if 0 <= value < len(dictionary):
                        value = dictionary[value]
                cell_index += 1
            else:
                value = None
            current[col_index] = value
            bit <<= 1
        previous = current
        output.append(dict(zip(column_names, current)))
    return output


async def _bounded_body(response: httpx.Response, limit: int) -> bytes:
    body = bytearray()
    async for chunk in response.aiter_bytes():
        if len(body) + len(chunk) > limit:
            raise ValueError("Resposta excedeu o limite de bytes; leitura interrompida.")
        body.extend(chunk)
    return bytes(body)


async def run_read(target: dict[str, Any]) -> dict[str, Any]:
    target = _validate_target(target)
    headers = {
        "User-Agent": "SINE-MG-Public-ReadOnly-Audit/1.0",
        "Accept": "application/json",
        "Content-Type": "application/json;charset=UTF-8",
        "X-PowerBI-ResourceKey": target["resource_key"],
        "Origin": "https://app.powerbi.com",
        "Referer": "https://app.powerbi.com/",
    }
    max_bytes = min(target["max_response_bytes"], MAX_RESPONSE_BYTES)
    async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False, headers=headers) as client:
        models_url = target["models_endpoint"] + "?preferReadOnlySession=true"
        async with client.stream("GET", models_url) as response:
            if not _allowed_url(str(response.request.url), method="GET", target=target):
                raise ValueError("GET bloqueado pela allowlist.")
            if response.status_code != 200:
                raise RuntimeError(f"modelsAndExploration HTTP {response.status_code}.")
            metadata_raw = await _bounded_body(response, max_bytes)

        metadata = json.loads(metadata_raw.decode("utf-8-sig"))
        models = metadata.get("models") if isinstance(metadata, dict) else None
        if not isinstance(models, list) or not models or not isinstance(models[0], dict):
            raise ValueError("Modelo público não identificado; querydata não foi chamado.")
        model = models[0]
        model_id = model.get("id")
        dataset_id = model.get("dbName")
        if not isinstance(model_id, (str, int)) or isinstance(model_id, bool):
            raise ValueError("ID do modelo inválido; querydata não foi chamado.")
        if not isinstance(dataset_id, str) or not dataset_id.strip():
            raise ValueError("ID do conjunto de dados ausente; querydata não foi chamado.")
        report_id = EXPECTED_MODELS_PATH.split("/")[3]
        body = build_query_payload(model_id, dataset_id, report_id)
        query_url = f"https://{EXPECTED_HOST}{QUERYDATA_PATH}?synchronous=true"
        async with client.stream("POST", query_url, json=body) as response:
            if not _allowed_url(str(response.request.url), method="POST", target=target):
                raise ValueError("POST querydata bloqueado pela allowlist.")
            if response.status_code != 200:
                excerpt = (await _bounded_body(response, min(max_bytes, 4096))).decode("utf-8", errors="replace")
                raise RuntimeError(f"querydata HTTP {response.status_code}: {excerpt[:300]}")
            data_raw = await _bounded_body(response, max_bytes)

    response_payload = json.loads(data_raw.decode("utf-8-sig"))
    rows = parse_querydata_rows(response_payload)
    # Os registros permanecem somente em memória. O workflow não imprime
    # município, ocupação, unidade nem linhas individuais nos logs persistentes.
    numeric_totals: dict[str, float] = {}
    for row in rows:
        for key, value in row.items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                numeric_totals[key] = numeric_totals.get(key, 0) + value
    return {
        "status": "success",
        "requests": {"GET modelsAndExploration": 1, "POST querydata": 1},
        "http_status": 200,
        "requested_max_records": MAX_RECORDS,
        "records_returned_and_parsed": len(rows),
        "fields_returned": sorted({key for row in rows for key in row}),
        "numeric_totals_across_sample": numeric_totals,
        "individual_records_printed": False,
        "database_access": False,
        "neon_access": False,
        "writes_performed": False,
        "files_created": False,
        "candidates_created": False,
        "publishing_enabled": False,
        "data_persisted_by_script": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Lê até 5 registros públicos do painel SINE-MG, sem persistir.")
    parser.add_argument("--manifest", default=str(DEFAULT_MANIFEST), help="Caminho do manifesto já existente no repositório.")
    parser.add_argument("--target", default=TARGET_ID)
    args = parser.parse_args()
    try:
        # Bloqueia banco mesmo que uma variável venha configurada no PC.
        if os.getenv("DATABASE_URL", "").strip() or os.getenv("NEON_DATABASE_URL", "").strip():
            raise ValueError("Para esta leitura, DATABASE_URL e NEON_DATABASE_URL precisam estar vazias.")
        manifest_path = Path(args.manifest).expanduser().resolve()
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        raw_target = manifest.get("targets", {}).get(args.target) if isinstance(manifest, dict) else None
        target = _validate_target(raw_target)
        result = asyncio.run(run_read(target))
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        return 0
    except Exception as exc:
        print(json.dumps({
            "status": "blocked_or_failed",
            "error": f"{type(exc).__name__}: {str(exc)[:400]}",
            "records_read": 0,
            "database_access": False,
            "neon_access": False,
            "writes_performed": False,
            "files_created": False,
            "publishing_enabled": False,
        }, ensure_ascii=False, indent=2))
        return 1


if __name__ == "__main__":
    sys.exit(main())
