from __future__ import annotations
"""Le somente o campo Última atualização do cartão público do SINE-MG.

O cartão é localizado pela assinatura exata do visual (card + entidade + campo
+ agregação Min), nunca por posição. Somente o cache desse cartão pode ser lido.
Se não houver exatamente um cartão correspondente com valor, faz uma única
consulta querydata para o mesmo campo, limitada a uma linha.
"""

import argparse
import asyncio
import base64
import json
import os
import sys
import zlib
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
AGGREGATION_FUNCTION_MIN = 3
QUERY_NAME = f"Min({ENTITY}.{PROPERTY})"
MAX_BYTES = 1_048_576
MAX_PAGES_TO_INSPECT = 20
MAX_VISUALS_TO_INSPECT = 500
MAX_VISUAL_LISTS_TO_INSPECT = 60
MAX_STRUCTURE_NODES = 8_000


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
                "DataReduction": {"DataVolume": 4, "Primary": {"Window": {"Count": 1}}},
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
            "ApplicationContext": {"DatasetId": dataset_id, "Sources": [{"ReportId": report_id}]},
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


def decode_json_string(value: Any) -> Any:
    if isinstance(value, str):
        candidate = value.strip()
        if candidate.startswith(("{", "[")):
            try:
                return json.loads(candidate)
            except json.JSONDecodeError:
                return value
    return value


def _is_exact_min_column(field: Any) -> bool:
    """Confere a árvore completa de Min(entidade.campo), sem busca aproximada."""
    field = decode_json_string(field)
    if not isinstance(field, dict):
        return False
    aggregation = decode_json_string(field.get("Aggregation"))
    if not isinstance(aggregation, dict) or aggregation.get("Function") != AGGREGATION_FUNCTION_MIN:
        return False
    expression = decode_json_string(aggregation.get("Expression"))
    column = decode_json_string(expression.get("Column")) if isinstance(expression, dict) else None
    if not isinstance(column, dict) or column.get("Property") != PROPERTY:
        return False
    column_expression = decode_json_string(column.get("Expression"))
    source_ref = decode_json_string(column_expression.get("SourceRef")) if isinstance(column_expression, dict) else None
    return isinstance(source_ref, dict) and source_ref.get("Entity") == ENTITY


def _visual_parts(container: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return the visual definition and its content without touching its cache."""
    if not isinstance(container, dict):
        return {}, {}
    content = decode_json_string(container.get("content"))
    content = content if isinstance(content, dict) else {}
    config = decode_json_string(container.get("config"))
    config = config if isinstance(config, dict) else {}

    visual = decode_json_string(content.get("visual"))
    if not isinstance(visual, dict):
        visual = decode_json_string(container.get("visual"))
    if not isinstance(visual, dict):
        visual = decode_json_string(config.get("singleVisual"))
    if not isinstance(visual, dict):
        visual = {}

    # Query state can be serialized beside the visual definition rather than
    # inside it. Copy only this metadata; never traverse or decode the cache.
    if "query" not in visual:
        query = decode_json_string(content.get("query"))
        if not isinstance(query, dict):
            query = decode_json_string(container.get("query"))
        if isinstance(query, dict):
            visual = {**visual, "query": query}
    return visual, content


def is_exact_update_card(container: Any) -> bool:
    visual, _ = _visual_parts(container)
    if visual.get("visualType") != "card":
        return False
    query = decode_json_string(visual.get("query"))
    state = decode_json_string(query.get("queryState")) if isinstance(query, dict) else None
    if not isinstance(state, dict):
        return False
    exact_projection_count = 0
    for role_data_raw in state.values():
        role_data = decode_json_string(role_data_raw)
        projections = role_data.get("projections") if isinstance(role_data, dict) else None
        if not isinstance(projections, list):
            continue
        for projection_raw in projections[:10]:
            projection = decode_json_string(projection_raw)
            if not isinstance(projection, dict):
                continue
            if projection.get("queryRef") == QUERY_NAME and _is_exact_min_column(projection.get("field")):
                exact_projection_count += 1
    return exact_projection_count == 1


def _walk_bounded(value: Any, max_nodes: int = MAX_STRUCTURE_NODES):
    """Walk JSON metadata only; callers extract named visualContainers arrays."""
    stack = [value]
    seen = 0
    while stack and seen < max_nodes:
        current = decode_json_string(stack.pop())
        seen += 1
        yield current
        if isinstance(current, dict):
            stack.extend(reversed(list(current.values())))
        elif isinstance(current, list):
            stack.extend(reversed(current))


def _collect_visual_lists(metadata: dict[str, Any]) -> tuple[list[list[Any]], bool]:
    exploration = decode_json_string(metadata.get("exploration"))
    if not isinstance(exploration, dict):
        return [], False

    # Prefer one authoritative representation at a time. Combining the compact
    # sections index with PBIR pages can count the same report twice; deduping
    # equal-looking lists would instead hide two genuinely duplicated cards.
    content = decode_json_string(exploration.get("explorationContent"))
    if isinstance(content, dict):
        document = decode_json_string(content.get("explorationDocument"))
        pages = decode_json_string(document.get("pages")) if isinstance(document, dict) else None
        if isinstance(pages, list):
            overflow = len(pages) > MAX_PAGES_TO_INSPECT
            lists = []
            for page_raw in pages[:MAX_PAGES_TO_INSPECT]:
                page = decode_json_string(page_raw)
                visuals = decode_json_string(page.get("visualContainers")) if isinstance(page, dict) else None
                if isinstance(visuals, list):
                    lists.append(visuals)
            return lists, overflow

        # Fallback for Power BI versions that nest named visual arrays in the
        # explorationContent document rather than exposing document.pages.
        lists: list[list[Any]] = []
        overflow = False
        nodes_seen = 0
        for node in _walk_bounded(content):
            nodes_seen += 1
            if isinstance(node, dict) and "visualContainers" in node:
                visuals = decode_json_string(node.get("visualContainers"))
                if isinstance(visuals, list):
                    if len(lists) >= MAX_VISUAL_LISTS_TO_INSPECT:
                        overflow = True
                        break
                    lists.append(visuals)
            if nodes_seen >= MAX_STRUCTURE_NODES:
                overflow = True
                break
        if lists or overflow:
            return lists, overflow

    # Compact exploration index: sections[*].visualContainers.
    sections = decode_json_string(exploration.get("sections"))
    if isinstance(sections, list):
        overflow = len(sections) > MAX_PAGES_TO_INSPECT
        lists = []
        for section_raw in sections[:MAX_PAGES_TO_INSPECT]:
            section = decode_json_string(section_raw)
            visuals = decode_json_string(section.get("visualContainers")) if isinstance(section, dict) else None
            if isinstance(visuals, list):
                lists.append(visuals)
        return lists, overflow
    return [], False

def find_target_visual(metadata: Any) -> tuple[dict[str, Any] | None, int, bool, int]:
    """Find one exact card across supported Power BI page/section structures."""
    if not isinstance(metadata, dict):
        return None, 0, False, 0
    visual_lists, list_overflow = _collect_visual_lists(metadata)
    matches: list[dict[str, Any]] = []
    inspected = 0
    for visuals in visual_lists:
        for visual_raw in visuals:
            inspected += 1
            if inspected > MAX_VISUALS_TO_INSPECT:
                return None, len(matches), True, inspected
            visual_container = decode_json_string(visual_raw)
            if is_exact_update_card(visual_container):
                matches.append(visual_container)
                if len(matches) > 1:
                    return None, len(matches), False, inspected
    if list_overflow:
        return None, len(matches), True, inspected
    return (matches[0] if len(matches) == 1 else None), len(matches), False, inspected

def decode_visual_cache(encoded: str, limit: int) -> dict[str, Any]:
    if not isinstance(encoded, str) or not encoded or len(encoded) > limit * 2:
        raise ValueError("Cache visual ausente ou acima do limite seguro.")
    try:
        packed = base64.b64decode(encoded, validate=True)
    except Exception as exc:
        raise ValueError("Cache visual não está em Base64 válido.") from exc
    if len(packed) > limit:
        raise ValueError("Cache visual compactado excedeu o limite seguro.")
    if packed.startswith(b"\x1f\x8b"):
        decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)
        raw = decompressor.decompress(packed, limit + 1)
        if len(raw) > limit or decompressor.unconsumed_tail:
            raise ValueError("Cache visual descompactado excedeu o limite seguro.")
        raw += decompressor.flush(limit + 1 - len(raw))
        if len(raw) > limit:
            raise ValueError("Cache visual descompactado excedeu o limite seguro.")
    else:
        raw = packed
    parsed = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(parsed, dict):
        raise ValueError("Cache visual não contém um objeto JSON.")
    return parsed


def _unwrap_data(payload: Any) -> dict[str, Any] | None:
    if not isinstance(payload, dict):
        return None
    if isinstance(payload.get("data"), dict):
        return payload["data"]
    results = payload.get("results")
    if isinstance(results, list) and len(results) == 1 and isinstance(results[0], dict):
        result = results[0].get("result")
        data = result.get("data") if isinstance(result, dict) else None
        return data if isinstance(data, dict) else None
    return None


def _inconclusive(reason: str, shape: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "response_state": "estrutura_inesperada",
        "diagnostic_reason": reason,
        "last_update_value": None,
        "response_structure": shape or {},
    }


def inspect_single_value(payload: dict[str, Any]) -> dict[str, Any]:
    """Interpreta somente a coluna Min autorizada e aceita no máximo uma linha."""
    shape: dict[str, Any] = {"result_count": 1}
    data = _unwrap_data(payload)
    shape["data_block_present"] = isinstance(data, dict)
    if not isinstance(data, dict):
        return _inconclusive("bloco_de_dados_ausente", shape)

    descriptor = data.get("descriptor")
    selects = descriptor.get("Select") if isinstance(descriptor, dict) else None
    shape["selected_column_count"] = len(selects) if isinstance(selects, list) else 0
    if not isinstance(selects, list) or len(selects) != 1 or not isinstance(selects[0], dict):
        return _inconclusive("descritor_nao_contem_uma_coluna", shape)
    selected = selects[0]
    selected_name = selected.get("Name") or selected.get("Value")
    shape["requested_aggregate_confirmed"] = selected_name == QUERY_NAME
    if selected_name != QUERY_NAME:
        return _inconclusive("agregado_retornado_nao_corresponde_ao_Min_autorizado", shape)

    dsr = data.get("dsr")
    datasets = dsr.get("DS") if isinstance(dsr, dict) else None
    shape["dataset_count"] = len(datasets) if isinstance(datasets, list) else 0
    if not isinstance(datasets, list) or len(datasets) != 1 or not isinstance(datasets[0], dict):
        return _inconclusive("conjunto_de_dados_ausente_ou_inesperado", shape)
    dataset = datasets[0]
    value_dicts = dataset.get("ValueDicts", {})
    if not isinstance(value_dicts, dict):
        value_dicts = {}
    phases = dataset.get("PH")
    shape["phase_count"] = len(phases) if isinstance(phases, list) else 0
    if not isinstance(phases, list) or len(phases) != 1 or not isinstance(phases[0], dict):
        return _inconclusive("bloco_de_valores_ausente_ou_inesperado", shape)
    rows = phases[0].get("DM0")
    shape["dm0_entry_count"] = len(rows) if isinstance(rows, list) else 0
    if not isinstance(rows, list):
        return _inconclusive("lista_de_registros_ausente", shape)
    if not rows:
        return {
            "response_state": "nenhuma_linha_de_valor",
            "diagnostic_reason": "O Power BI não retornou linha de valor para o agregado solicitado.",
            "last_update_value": None,
            "response_structure": shape,
        }

    select_value = selected.get("Value")
    schema: dict[str, Any] | None = None
    parsed_values: list[Any] = []
    previous: Any = None
    for row in rows:
        if not isinstance(row, dict):
            return _inconclusive("registro_compactado_nao_e_objeto", shape)
        if "S" in row:
            structure = row.get("S")
            if not isinstance(structure, list) or len(structure) != 1 or not isinstance(structure[0], dict):
                return _inconclusive("estrutura_nao_confirma_uma_coluna", shape)
            schema = structure[0]
            shape["schema_header_present"] = True
            shape["schema_column_count"] = 1
            shape["schema_type_code"] = schema.get("T")
            schema_name = schema.get("N")
            if isinstance(select_value, str) and schema_name not in (select_value, QUERY_NAME):
                return _inconclusive("esquema_nao_corresponde_ao_agregado_solicitado", shape)
        if schema is None:
            return _inconclusive("linha_de_valor_sem_cabecalho_de_coluna", shape)

        cells = row.get("C", [])
        copy_mask = row.get("R", 0)
        null_mask = row.get("Ø", 0)
        if not isinstance(cells, list):
            return _inconclusive("celulas_compactadas_invalidas", shape)
        if (not isinstance(copy_mask, int) or isinstance(copy_mask, bool)
                or not isinstance(null_mask, int) or isinstance(null_mask, bool)
                or copy_mask < 0 or null_mask < 0 or copy_mask > 1 or null_mask > 1):
            return _inconclusive("mascaras_de_compactacao_invalidas", shape)
        if (copy_mask & 1) and (null_mask & 1):
            return _inconclusive("mascaras_copy_e_null_em_conflito", shape)
        if "C" not in row and copy_mask == 0 and null_mask == 0:
            continue
        if copy_mask & 1:
            if not parsed_values:
                return _inconclusive("primeiro_valor_marcado_como_repeticao", shape)
            value = previous
        elif null_mask & 1:
            value = None
        elif len(cells) == 1:
            value = cells[0]
        elif len(cells) == 0:
            return _inconclusive("linha_de_valor_sem_celula_ou_mascara_nula", shape)
        else:
            return _inconclusive("quantidade_de_celulas_diferente_de_uma", shape)

        dict_name = schema.get("DN")
        dictionary = value_dicts.get(dict_name) if isinstance(dict_name, str) else None
        if isinstance(dictionary, list) and isinstance(value, int) and not isinstance(value, bool):
            if not 0 <= value < len(dictionary):
                return _inconclusive("indice_de_dicionario_fora_do_intervalo", shape)
            value = dictionary[value]
        parsed_values.append(value)
        previous = value
        if len(parsed_values) > 1:
            return _inconclusive("consulta_retornou_mais_de_uma_linha_de_valor", shape)

    shape["data_row_count"] = len(parsed_values)
    if not parsed_values:
        shape["schema_only_header"] = bool(schema)
        return {
            "response_state": "somente_cabecalho_sem_linha_de_valor",
            "diagnostic_reason": "A resposta contém o esquema da coluna, mas nenhuma linha de valor.",
            "last_update_value": None,
            "response_structure": shape,
        }
    value = parsed_values[0]
    if value is None:
        return {
            "response_state": "uma_linha_com_valor_em_branco",
            "diagnostic_reason": "A única linha de valor do agregado veio explicitamente nula.",
            "last_update_value": None,
            "response_structure": shape,
        }
    if isinstance(value, (str, int, float)) and not isinstance(value, bool):
        return {
            "response_state": "valor_encontrado",
            "diagnostic_reason": "O agregado Min retornou o valor da coluna autorizada.",
            "last_update_value": value,
            "response_structure": shape,
        }
    return _inconclusive("valor_em_formato_nao_escalar", shape)


def inspect_visual_cache(metadata: dict[str, Any], limit: int) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """Lê o cache apenas após confirmar assinatura única do cartão de atualização."""
    info: dict[str, Any] = {
        "visuals_inspected_for_signature": 0,
        "matching_visual_count": 0,
        "visual_cache_present": False,
        "target_visual_confirmed": False,
        "visual_cache_used": False,
    }
    container, match_count, overflow, inspected_count = find_target_visual(metadata)
    info["visuals_inspected_for_signature"] = inspected_count
    info["matching_visual_count"] = match_count
    if overflow:
        info["visual_cache_status"] = "limite_de_visuais_inspecionados"
        return None, info
    if container is None:
        info["visual_cache_status"] = "visual_alvo_ambiguo" if match_count > 1 else "visual_alvo_nao_encontrado"
        return None, info
    info["target_visual_confirmed"] = True
    encoded = container.get("dataBinaryBase64Encoded")
    if not isinstance(encoded, str):
        info["visual_cache_status"] = "cartao_sem_cache_incorporado"
        return None, info
    info["visual_cache_present"] = True
    cached = decode_visual_cache(encoded, limit)
    diagnosis = inspect_single_value(cached)
    info["visual_cache_used"] = diagnosis["response_state"] == "valor_encontrado"
    info["visual_cache_status"] = diagnosis["response_state"]
    return diagnosis if info["visual_cache_used"] else None, info


async def run(target: dict[str, Any]) -> dict[str, Any]:
    target = validate_target(target)
    limit = min(target["max_response_bytes"], MAX_BYTES)
    headers = {
        "User-Agent": "SINE-MG-Public-Date-ReadOnly-Diagnostic/1.4",
        "Accept": "application/json",
        "Content-Type": "application/json;charset=UTF-8",
        "X-PowerBI-ResourceKey": target["resource_key"],
        "Origin": "https://app.powerbi.com",
        "Referer": "https://app.powerbi.com/",
    }
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(30, connect=15), follow_redirects=False, headers=headers
    ) as client:
        models_url = target["models_endpoint"] + "?preferReadOnlySession=true"
        async with client.stream("GET", models_url) as response:
            if not allowed_url(str(response.request.url), "GET"):
                raise ValueError("GET bloqueado pela allowlist.")
            if response.status_code != 200:
                raise RuntimeError(f"modelsAndExploration HTTP {response.status_code}.")
            metadata_raw = await bounded_body(response, limit)

        metadata = json.loads(metadata_raw.decode("utf-8-sig"))
        if not isinstance(metadata, dict):
            raise ValueError("Metadados públicos inválidos.")
        cache_diagnosis, cache_info = inspect_visual_cache(metadata, limit)
        if cache_diagnosis is not None:
            diagnosis = cache_diagnosis
            post_count = 0
            source = "cache_do_cartao_confirmado"
        else:
            models = metadata.get("models")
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
            command = payload["queries"][0]["Query"]["Commands"][0]["SemanticQueryDataShapeCommand"]
            query = command["Query"]
            select = query["Select"][0]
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
                or command["Binding"]["DataReduction"]["Primary"]["Window"]["Count"] != 1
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
            post_count = 1
            source = "consulta_querydata_restrita"

    return {
        "status": "success" if diagnosis["response_state"] != "estrutura_inesperada" else "inconclusive",
        "entity_queried": ENTITY,
        "field_queried": PROPERTY,
        "aggregation_used": "Min",
        "query_name": QUERY_NAME,
        "maximum_data_rows_requested": 1,
        "source_used": source,
        **cache_info,
        **diagnosis,
        "requests": {"GET modelsAndExploration": 1, "POST querydata": post_count},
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
            "maximum_data_rows_requested": 1,
            "database_access": False,
            "neon_access": False,
            "writes_performed": False,
            "publishing_enabled": False,
        }, ensure_ascii=False, indent=2))
        return 1


if __name__ == "__main__":
    sys.exit(main())
