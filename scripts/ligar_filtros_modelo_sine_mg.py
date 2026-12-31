from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import urlsplit

import httpx

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "data" / "sine_mg_schema_targets.json"
MAX_RESPONSE_BYTES = 1_048_576
MAX_NODES = 20_000
MAX_DEPTH = 24
MAX_LIST_ITEMS = 2_000
MAX_REFERENCES = 200

# Only these known field/entity labels may be emitted. Unknown identifiers and
# arbitrary dictionary keys are deliberately suppressed.
KNOWN_FIELDS = (
    "Município",
    "Mesorregião",
    "Ocupação",
    "PCD",
    "Unidade SINE",
    "Total de Vagas",
    "Vagas para PCD",
    "Vagas para não PCD",
    "CBO",
)
KNOWN_ENTITIES = (
    "municipios_mg",
    "vagas_posto",
    "codigos_posto",
    "CBO",
)
KNOWN_ALIASES = ("v",)
KNOWN_OPERATORS = (
    "In", "Not", "Comparison", "And", "Or", "Equal", "NotEqual",
    "GreaterThan", "GreaterThanOrEqual", "LessThan", "LessThanOrEqual",
    "Between", "Contains", "StartsWith", "EndsWith", "IsBlank", "IsNotBlank",
)

FILTER_CONTAINER_KEYS = {
    "filter", "filters", "where", "filterconfig", "filterconfiguration",
    "filterdefinitions", "filterconditions", "slicers", "pagefilters",
    "reportfilters", "visualfilters",
}
SENSITIVE_KEYS = {
    "rows", "row", "data", "dataview", "datavalue", "datavalues",
    "datatransforms", "querydata", "queryresult", "queryresults",
    "cacheddata", "records", "record", "samples", "sampledata",
    "values", "literal", "selectedvalues", "filtervalue", "filtervalues",
    "rawdata", "resultset", "dataresult", "datasourcecredentials",
    "credential", "token", "authorization", "headers", "cookie",
}


def norm(value: Any) -> str:
    text = unicodedata.normalize("NFKD", str(value))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return "".join(ch.lower() for ch in text if ch.isalnum())


FIELD_BY_NORM = {norm(name): name for name in KNOWN_FIELDS}
ENTITY_BY_NORM = {norm(name): name for name in KNOWN_ENTITIES}
ALIAS_BY_NORM = {norm(name): name for name in KNOWN_ALIASES}
OPERATOR_BY_NORM = {norm(name): name for name in KNOWN_OPERATORS}


def allowed_url(url: str, target: dict[str, Any]) -> bool:
    """Allow only the exact public Power BI metadata endpoint from the manifest."""
    try:
        parsed = urlsplit(url)
        return (
            parsed.scheme == "https"
            and parsed.hostname == target["allowed_host"]
            and parsed.port in (None, 443)
            and parsed.path == target["models_path"]
            and parsed.query == "preferReadOnlySession=true"
            and parsed.username is None
            and parsed.password is None
            and not parsed.fragment
        )
    except (KeyError, TypeError, ValueError):
        return False


def decode_json_string(value: Any) -> Any:
    """Decode embedded JSON objects/lists only; never return string contents."""
    if isinstance(value, str):
        candidate = value.strip()
        if candidate.startswith(("{", "[")) and len(candidate) <= MAX_RESPONSE_BYTES:
            try:
                parsed = json.loads(candidate)
                if isinstance(parsed, (dict, list)):
                    return parsed
            except (json.JSONDecodeError, RecursionError):
                pass
    return value


def walk(value: Any, *, max_nodes: int = MAX_NODES) -> Iterator[tuple[tuple[str, ...], Any]]:
    """Bounded traversal; sensitive value branches are never visited."""
    stack: list[tuple[Any, tuple[str, ...], int]] = [(value, (), 0)]
    visited = 0
    while stack and visited < max_nodes:
        current, ancestors, depth = stack.pop()
        current = decode_json_string(current)
        visited += 1
        yield ancestors, current
        if depth >= MAX_DEPTH:
            continue
        if isinstance(current, dict):
            children = list(current.items())
            for key, child in reversed(children):
                key_norm = norm(key)
                if key_norm in SENSITIVE_KEYS:
                    continue
                stack.append((child, ancestors + (key_norm,), depth + 1))
        elif isinstance(current, list):
            for child in reversed(current[:MAX_LIST_ITEMS]):
                stack.append((child, ancestors + ("[]",), depth + 1))


def _find_source_ref(node: Any) -> tuple[str | None, str | None]:
    """Find only allowlisted SourceRef identifiers in a bounded local subtree."""
    pending: list[tuple[Any, int]] = [(node, 0)]
    checked = 0
    while pending and checked < 250:
        current, depth = pending.pop()
        current = decode_json_string(current)
        checked += 1
        if depth > 8:
            continue
        if isinstance(current, dict):
            for key, value in current.items():
                if norm(key) == "sourceref" and isinstance(value, dict):
                    entity_raw = next((v for k, v in value.items() if norm(k) == "entity"), None)
                    alias_raw = next((v for k, v in value.items() if norm(k) in {"source", "alias"}), None)
                    entity = ENTITY_BY_NORM.get(norm(entity_raw)) if isinstance(entity_raw, str) else None
                    alias = ALIAS_BY_NORM.get(norm(alias_raw)) if isinstance(alias_raw, str) else None
                    return entity, alias
            for key, child in current.items():
                if norm(key) in SENSITIVE_KEYS:
                    continue
                if isinstance(child, (dict, list, str)):
                    pending.append((child, depth + 1))
        elif isinstance(current, list):
            pending.extend((child, depth + 1) for child in current[:100])
    return None, None


def _scope(ancestors: tuple[str, ...]) -> str:
    keys = set(ancestors)
    if "reportfilters" in keys or "report" in keys and "filters" in keys:
        return "report"
    if "visualfilters" in keys or "visualcontainers" in keys:
        return "visual"
    if "pagefilters" in keys or "sections" in keys or "pages" in keys:
        return "page"
    if "slicers" in keys:
        return "slicer"
    return "other_or_unspecified"


def _is_filter_context(ancestors: tuple[str, ...]) -> bool:
    return any(part in FILTER_CONTAINER_KEYS for part in ancestors)


def _is_model_context(ancestors: tuple[str, ...]) -> bool:
    if "models" in ancestors:
        return True
    for index in range(len(ancestors) - 2):
        if ancestors[index:index + 3] == ("exploration", "report", "model"):
            return True
    return False


def _reference_from_node(node: dict[str, Any]) -> dict[str, str] | None:
    property_raw = next((v for k, v in node.items() if norm(k) == "property"), None)
    if not isinstance(property_raw, str):
        return None
    field = FIELD_BY_NORM.get(norm(property_raw))
    if not field:
        return None
    entity, alias = _find_source_ref(node)
    result = {"field": field}
    if entity:
        result["entity"] = entity
    if alias:
        result["alias"] = alias
    return result


def summarize(payload: Any) -> dict[str, Any]:
    filter_refs: set[tuple[str, str, str]] = set()
    model_refs: set[tuple[str, str, str]] = set()
    filter_scopes: set[str] = set()
    operators: set[str] = set()
    filter_container_count = 0
    nodes_examined = 0

    for ancestors, node in walk(payload):
        nodes_examined += 1
        if isinstance(node, dict):
            for key in node.keys():
                key_norm = norm(key)
                if key_norm in FILTER_CONTAINER_KEYS:
                    filter_container_count += 1
                op = OPERATOR_BY_NORM.get(key_norm)
                if op and _is_filter_context(ancestors):
                    operators.add(op)
            reference = _reference_from_node(node)
            if reference:
                field = reference["field"]
                entity = reference.get("entity", "")
                alias = reference.get("alias", "")
                if _is_filter_context(ancestors):
                    filter_refs.add((field, entity, alias))
                    filter_scopes.add(_scope(ancestors))
                if _is_model_context(ancestors):
                    model_refs.add((field, entity, alias))

    model_pairs = {(field, entity) for field, entity, _ in model_refs}
    model_fields = {field for field, _, _ in model_refs}
    model_entities = {entity for _, entity, _ in model_refs if entity}

    crosswalk = []
    for field, entity, alias in sorted(filter_refs):
        if entity and (field, entity) in model_pairs:
            status = "exact_entity_and_field_match"
        elif field in model_fields:
            status = "field_name_match_entity_not_confirmed"
        elif entity and entity in model_entities:
            status = "entity_match_field_not_confirmed"
        else:
            status = "not_found_in_exposed_model_metadata"
        item: dict[str, str] = {"field": field, "match_status": status}
        if entity:
            item["entity"] = entity
        if alias:
            item["alias"] = alias
        crosswalk.append(item)

    return {
        "filter_model_link_inspection": True,
        "filter_container_count": filter_container_count,
        "filter_reference_count": len(filter_refs),
        "filter_scopes": sorted(filter_scopes),
        "known_operators_found": sorted(operators),
        "model_reference_count": len(model_refs),
        "model_reference_fields": sorted({field for field, _, _ in model_refs}),
        "model_reference_entities": sorted(model_entities),
        "filter_to_model_crosswalk": crosswalk[:MAX_REFERENCES],
        "crosswalk_match_policy": (
            "exact name comparison only; a missing metadata match does not prove absence from the data model"
        ),
        "nodes_examined": nodes_examined,
        "arbitrary_dictionary_keys_emitted": False,
        "unknown_identifiers_emitted": False,
        "literal_or_filter_values_emitted": False,
        "arbitrary_scalar_values_emitted": False,
        "formula_values_emitted": False,
        "querydata_called": False,
        "records_read": 0,
        "row_data_read": False,
        "database_access": False,
        "neon_access": False,
        "writes_performed": False,
        "candidates_created": False,
        "publishing_enabled": False,
    }


async def run(target: dict[str, Any]) -> dict[str, Any]:
    url = target["models_endpoint"] + "?preferReadOnlySession=true"
    if not allowed_url(url, target):
        raise ValueError("endpoint fora da allowlist exata")
    headers = {
        "User-Agent": "SINE-MG-Filter-Model-Link-Audit/1.0",
        "Accept": "application/json",
        "X-PowerBI-ResourceKey": target["resource_key"],
        "Referer": "https://app.powerbi.com/",
    }
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(30, connect=15),
        follow_redirects=False,
        headers=headers,
    ) as client:
        async with client.stream("GET", url) as response:
            if not allowed_url(str(response.request.url), target) or response.status_code != 200:
                raise RuntimeError("endpoint público de metadados não retornou resposta autorizada")
            body = bytearray()
            limit = min(int(target.get("max_response_bytes", MAX_RESPONSE_BYTES)), MAX_RESPONSE_BYTES)
            async for chunk in response.aiter_bytes():
                if len(body) + len(chunk) > limit:
                    raise ValueError("resposta excedeu o limite de bytes")
                body.extend(chunk)
    payload = json.loads(bytes(body).decode("utf-8-sig"))
    return {
        "request_limit": 1,
        "request_method": "GET",
        "http_status": 200,
        "body_bytes_processed": len(body),
        **summarize(payload),
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Relaciona referências de filtros a metadados conhecidos do SINE-MG, sem ler registros."
    )
    parser.add_argument("--target", required=True)
    args = parser.parse_args()
    try:
        if os.getenv("DATABASE_URL", "").strip() or os.getenv("NEON_DATABASE_URL", "").strip():
            raise ValueError("variáveis de banco devem permanecer vazias")
        if os.getenv("PUBLISHING_ENABLED", "false").strip().lower() != "false":
            raise ValueError("publicação deve permanecer desativada")
        manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
        target = manifest.get("targets", {}).get(args.target)
        if not isinstance(target, dict):
            raise ValueError("alvo não autorizado")
        print(json.dumps(asyncio.run(run(target)), ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:
        # Do not print exception details, remote payload snippets, or URL data.
        print(json.dumps({
            "error_type": type(exc).__name__,
            "error": "inspeção interrompida; nenhum dado de vaga foi consultado",
            "querydata_called": False,
            "records_read": 0,
            "row_data_read": False,
            "database_access": False,
            "neon_access": False,
            "writes_performed": False,
            "publishing_enabled": False,
        }, ensure_ascii=False, indent=2))
        return 1


if __name__ == "__main__":
    sys.exit(main())
