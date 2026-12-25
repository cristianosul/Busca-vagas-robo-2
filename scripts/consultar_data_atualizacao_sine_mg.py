from __future__ import annotations
"""Le somente o resultado Min do cartão público de atualização do SINE-MG."""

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
# Reproduz o cartão: Min(Ultima atualização.Última atualização).
# No SemanticQueryDataShapeCommand, Function=3 representa Min para Aggregation.
AGGREGATION_FUNCTION_MIN = 3
QUERY_NAME = f"Min({ENTITY}.{PROPERTY})"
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
    column = {
        "Expression": {"SourceRef": {"Source": "u"}},
        "Property": PROPERTY,
    }
    query = {
        "Version": 2,
        "From": [{"Name": "u", "Entity": ENTITY, "Type": 0}],
        "Select": [{
            "Aggregation": {
                "Expression": {"Column": column},
                "Function": AGGREGATION_FUNCTION_MIN,
            },
            "Name": QUERY_NAME,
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


def _inconclusive(reason: str, shape: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "response_state": "estrutura_inesperada",
        "diagnostic_reason": reason,
        "last_update_value": None,
        "response_structure": shape or {},
    }


def inspect_single_value(payload: dict[str, Any]) -> dict[str, Any]:
    """Inspeciona só a célula do agregado Min autorizado; nunca imprime linhas brutas."""
    shape: dict[str, Any] = {"result_count": 0}
    results = payload.get("results") if isinstance(payload, dict) else None
    if not isinstance(results, list):
        return _inconclusive("lista_results_ausente", shape)
    shape["result_count"] = len(results)
    if len(results) != 1 or not isinstance(results[0], dict):
        return _inconclusive("quantidade_de_resultados_diferente_de_um", shape)

    result = results[0].get("result")
    data = result.get("data") if isinstance(result, dict) else None
    shape["data_block_present"] = isinstance(data, dict)
    if not isinstance(data, dict):
        return _inconclusive("bloco_de_dados_ausente", shape)

    descriptor = data.get("descriptor")
    selects = descriptor.get("Select") if isinstance(descriptor, dict) else None
    shape["selected_column_count"] = len(selects) if isinstance(selects, list) else 0
    if not isinstance(selects, list) or len(selects) != 1 or not isinstance(selects[0], dict):
        return _inconclusive("descritor_nao_contem_uma_coluna", shape)
    selected_name = selects[0].get("Name") or selects[0].get("Value")
    shape["requested_aggregate_confirmed"] = selected_name == QUERY_NAME
    if selected_name != QUERY_NAME:
        return _inconclusive("agregado_retornado_nao_corresponde_ao_Min_autorizado", shape)

    dsr = data.get("dsr")
    datasets = dsr.get("DS") if isinstance(dsr, dict) else None
    shape["dataset_count"] = len(datasets) if isinstance(datasets, list) else 0
    if not isinstance(datasets, list) or len(datasets) != 1 or not isinstance(datasets[0], dict):
        return _inconclusive("conjunto_de_dados_ausente_ou_inesperado", shape)

    dataset = datasets[0]
    phases = dataset.get("PH")
    shape["phase_count"] = len(phases) if isinstance(phases, list) else 0
    if not isinstance(phases, list) or len(phases) != 1 or not isinstance(phases[0], dict):
        return _inconclusive("bloco_de_valores_ausente_ou_inesperado", shape)

    rows = phases[0].get("DM0")
    shape["dm0_present"] = isinstance(rows, list)
    shape["dm0_record_count"] = len(rows) if isinstance(rows, list) else 0
    if not isinstance(rows, list):
        return _inconclusive("lista_de_registros_ausente", shape)
    if not rows:
        return {
            "response_state": "nenhuma_linha",
            "diagnostic_reason": "O agregado Min retornou zero registros para a entidade/campo solicitados.",
            "last_update_value": None,
            "response_structure": shape,
        }
    if len(rows) != 1:
        return _inconclusive("agregado_retornou_mais_de_uma_linha", shape)

    row = rows[0]
    if not isinstance(row, dict):
        return _inconclusive("primeiro_registro_nao_e_objeto", shape)
    structure = row.get("S")
    shape["first_record_has_structure"] = isinstance(structure, list)
    shape["first_record_column_count"] = len(structure) if isinstance(structure, list) else 0
    if not isinstance(structure, list) or len(structure) != 1 or not isinstance(structure[0], dict):
        return _inconclusive("estrutura_nao_confirma_uma_coluna", shape)

    copy_mask, null_mask = row.get("R", 0), row.get("Ø", 0)
    if (not isinstance(copy_mask, int) or isinstance(copy_mask, bool)
            or not isinstance(null_mask, int) or isinstance(null_mask, bool)):
        return _inconclusive("mascaras_de_compactacao_invalidas", shape)
    shape["copy_mask_marks_field"] = bool(copy_mask & 1)
    shape["null_mask_marks_field"] = bool(null_mask & 1)
    if copy_mask & 1:
        return _inconclusive("valor_herdado_nao_esperado_em_agregado_de_uma_linha", shape)
    if null_mask & 1:
        shape["first_record_has_cells"] = "C" in row
        shape["first_record_cell_count"] = len(row["C"]) if isinstance(row.get("C"), list) else 0
        return {
            "response_state": "uma_linha_com_valor_em_branco",
            "diagnostic_reason": "A máscara do Power BI marca a única célula agregada como nula.",
            "last_update_value": None,
            "response_structure": shape,
        }

    cells = row.get("C")
    shape["first_record_has_cells"] = isinstance(cells, list)
    shape["first_record_cell_count"] = len(cells) if isinstance(cells, list) else 0
    if cells is None or cells == []:
        return {
            "response_state": "uma_linha_com_celula_omitida",
            "diagnostic_reason": "O agregado Min retornou um registro, mas a célula foi omitida na resposta compactada.",
            "last_update_value": None,
            "response_structure": shape,
        }
    if not isinstance(cells, list) or len(cells) != 1:
        return _inconclusive("quantidade_de_celulas_diferente_de_uma", shape)

    value: Any = cells[0]
    dict_name = structure[0].get("DN")
    value_dicts = dataset.get("ValueDicts", {})
    dictionary = value_dicts.get(dict_name) if isinstance(value_dicts, dict) and isinstance(dict_name, str) else None
    if isinstance(dictionary, list) and isinstance(value, int) and not isinstance(value, bool):
        if not 0 <= value < len(dictionary):
            return _inconclusive("indice_de_dicionario_fora_do_intervalo", shape)
        value = dictionary[value]

    if value is None:
        return {
            "response_state": "uma_linha_com_valor_em_branco",
            "diagnostic_reason": "A única célula agregada veio explicitamente nula.",
            "last_update_value": None,
            "response_structure": shape,
        }
    if isinstance(value, (str, int, float)) and not isinstance(value, bool):
        return {
            "response_state": "valor_encontrado",
            "diagnostic_reason": "O agregado Min retornou um valor escalar para o campo do cartão.",
            "last_update_value": value,
            "response_structure": shape,
        }
    return _inconclusive("valor_em_formato_nao_escalar", shape)


async def run(target: dict[str, Any]) -> dict[str, Any]:
    target = validate_target(target)
    limit = min(target["max_response_bytes"], MAX_BYTES)
    headers = {
        "User-Agent": "SINE-MG-Public-Date-ReadOnly-Diagnostic/1.2",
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

        report_id = MODELS_PATH.split("/")[3]
        payload = build_payload(model_id, dataset_id, report_id)
        query = payload["queries"][0]["Query"]["Commands"][0]["SemanticQueryDataShapeCommand"]["Query"]
        select = query["Select"][0] if len(query["Select"]) == 1 else {}
        expected_column = {
            "Expression": {"SourceRef": {"Source": "u"}},
            "Property": PROPERTY,
        }
        expected_aggregation = {
            "Expression": {"Column": expected_column},
            "Function": AGGREGATION_FUNCTION_MIN,
        }
        if (
            query["From"] != [{"Name": "u", "Entity": ENTITY, "Type": 0}]
            or len(query["Select"]) != 1
            or select.get("Aggregation") != expected_aggregation
            or select.get("Name") != QUERY_NAME
        ):
            raise ValueError("Consulta excedeu o escopo agregado Min autorizado.")

        query_url = f"https://{HOST}{QUERYDATA_PATH}?synchronous=true"
        async with client.stream("POST", query_url, json=payload) as response:
            if not allowed_url(str(response.request.url), "POST"):
                raise ValueError("POST bloqueado pela allowlist.")
            if response.status_code != 200:
                raise RuntimeError(f"querydata HTTP {response.status_code}.")
            query_raw = await bounded_body(response, limit)

    diagnosis = inspect_single_value(json.loads(query_raw.decode("utf-8-sig")))
    return {
        "status": "success" if diagnosis["response_state"] != "estrutura_inesperada" else "inconclusive",
        "entity_queried": ENTITY,
        "field_queried": PROPERTY,
        "aggregation_used": "Min",
        "query_name": QUERY_NAME,
        "maximum_rows_requested": 1,
        **diagnosis,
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
        return 0 if result["status"] == "success" else 2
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
