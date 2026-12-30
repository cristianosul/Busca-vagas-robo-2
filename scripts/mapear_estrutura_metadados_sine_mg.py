from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import urlsplit

import httpx

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "data" / "sine_mg_schema_targets.json"
MAX_RESPONSE_BYTES = 1_048_576
MAX_NODES = 8_000
MAX_PROFILE_ENTRIES = 180
MAX_ARRAY_ITEMS = 12
MAX_KEYS_PER_OBJECT = 80

# Only these standard Power BI / model property names may be printed.
# All other dictionary keys are represented as <dynamic-key> so that a map
# keyed by a private value, ID, or user-supplied text cannot leak through paths.
SAFE_KEYS = {
    "model", "models", "semanticmodel", "datamodel", "modelmetadata",
    "modeldefinition", "metadata", "schema", "exploration", "sections",
    "section", "visualcontainers", "visualcontainer", "content", "visual",
    "config", "query", "querystate", "querydefinition", "queryref",
    "nativequeryref", "from", "select", "where", "groupby", "orderby",
    "expressions", "expression", "source", "sourceref", "entity", "name",
    "alias", "property", "column", "columns", "modelcolumns",
    "columndefinitions", "table", "tables", "modeltables",
    "semanticmodeltables", "entities", "entitydefinitions", "tabledefinitions",
    "relationships", "modelrelationships", "relations", "relationshipdefinitions",
    "measures", "modelmeasures", "measuredefinitions", "partitions",
    "partition", "isactive", "ishidden", "hidden", "datatype", "columntype",
    "storagemode", "sourcelineagetag", "displayname", "tablename",
    "entityname", "columnname", "measurename", "fromtable", "fromcolumn",
    "totable", "tocolumn", "sourcetable", "sourcecolumn", "targettable",
    "targetcolumn", "cardinality", "relationshipcardinality",
    "crossfilteringbehavior", "crossfilterdirection", "filterdirection",
    "filterconfig", "filterconfiguration", "filterdefinitions",
    "filterconditions", "filter", "filters", "slicers", "pagefilters",
    "reportfilters", "visualfilters", "conditions", "condition", "operator",
    "operatorname", "conditiontype", "in", "not", "and", "or", "columnref",
    "measure", "measures", "roles", "role", "kind", "type", "version",
    "id", "key", "path", "sourcealias", "sourceentity", "attributes",
    "properties", "objects", "sections", "pages", "page", "report",
    "resources", "resource", "target", "source", "data", "datamodel",
    "dataset", "datasets", "binding", "bindings", "field", "fields",
    "format", "formatstring", "sort", "sortby", "sortdirection",
    "isparameter", "isnullable", "iscalculated", "description", "formatting",
}

# These branches may contain individual records, literal filter choices,
# formulas, query results, credentials, or other non-structural content.
SENSITIVE_BRANCH_KEYS = {
    "rows", "data", "dataview", "datavalue", "datavalues", "datatransforms",
    "querydata", "cacheddata", "records", "samples", "sampledata", "values",
    "literal", "dax", "sql", "mexpression", "datasourcecredentials",
    "credential", "token", "authorization", "headers", "cookie",
}

COLLECTION_MARKERS = {
    "tables", "modeltables", "semanticmodeltables", "entities",
    "entitydefinitions", "tabledefinitions", "columns", "modelcolumns",
    "columndefinitions", "relationships", "modelrelationships", "relations",
    "relationshipdefinitions", "measures", "modelmeasures", "measuredefinitions",
    "partitions", "filters", "filterconfig", "filterconfiguration",
    "filterdefinitions", "filterconditions", "slicers", "pagefilters",
    "reportfilters", "visualfilters",
}

SCHEMA_HINT_KEYS = {
    "name", "tablename", "entityname", "displayname", "columns",
    "modelcolumns", "columndefinitions", "measures", "modelmeasures",
    "partitions", "ishidden", "storagemode", "sourcelineagetag",
    "fromTable", "toTable", "fromColumn", "toColumn",
}


def _norm(value: Any) -> str:
    return "".join(ch.lower() for ch in str(value) if ch.isalnum())


def _safe_key(key: Any) -> str | None:
    text = str(key)
    normal = _norm(text)
    if normal in SAFE_KEYS and len(text) <= 60:
        return text
    return None


def _child_type(value: Any) -> str:
    if isinstance(value, dict):
        return "object"
    if isinstance(value, list):
        return "array"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if value is None:
        return "null"
    if isinstance(value, str):
        candidate = value.strip()
        if candidate.startswith("{"):
            return "json_object_string"
        if candidate.startswith("["):
            return "json_array_string"
        return "string"
    return "other"


def _decode_embedded_json(value: Any) -> Any:
    if isinstance(value, str):
        candidate = value.strip()
        if len(candidate) <= MAX_RESPONSE_BYTES and candidate.startswith(("{", "[")):
            try:
                decoded = json.loads(candidate)
                if isinstance(decoded, (dict, list)):
                    return decoded
            except (json.JSONDecodeError, RecursionError):
                pass
    return value


def _looks_like_schema_object(value: Any) -> bool:
    value = _decode_embedded_json(value)
    if not isinstance(value, dict):
        return False
    keys = {_norm(key) for key in value.keys()}
    return len(keys.intersection({_norm(k) for k in SCHEMA_HINT_KEYS})) >= 2


def _safe_path(path: str, key: Any) -> str:
    safe = _safe_key(key)
    return f"{path}.{safe if safe is not None else '<dynamic-key>'}"


def _iter_structural(value: Any, *, max_nodes: int = MAX_NODES) -> Iterator[tuple[str, Any]]:
    """Walk only structural branches; never descend into data/literal/formula branches."""
    stack: list[tuple[Any, str]] = [(value, "$")]
    visited = 0
    while stack and visited < max_nodes:
        current, path = stack.pop()
        current = _decode_embedded_json(current)
        visited += 1
        yield path, current

        if isinstance(current, dict):
            children: list[tuple[Any, str]] = []
            for key, child in current.items():
                normal = _norm(key)
                if normal in SENSITIVE_BRANCH_KEYS:
                    continue
                # Normal named properties are safe structural branches. An
                # unrecognized key is followed only if its object looks like
                # a table/column/relationship definition.
                if _safe_key(key) is None and not _looks_like_schema_object(child):
                    continue
                children.append((child, _safe_path(path, key)))
            stack.extend(reversed(children))
        elif isinstance(current, list):
            for index, child in reversed(list(enumerate(current[:MAX_ARRAY_ITEMS]))):
                stack.append((child, f"{path}[{index}]"))


def _collection_size(value: Any) -> tuple[str, int | None]:
    value = _decode_embedded_json(value)
    if isinstance(value, list):
        return "array", len(value)
    if isinstance(value, dict):
        return "object", len(value)
    return _child_type(value), None


def _object_key_shape(value: Any) -> dict[str, Any]:
    value = _decode_embedded_json(value)
    if not isinstance(value, dict):
        return {"value_type": _child_type(value)}
    safe_keys: list[str] = []
    dynamic = 0
    child_types: Counter[str] = Counter()
    for key, child in list(value.items())[:MAX_KEYS_PER_OBJECT]:
        safe = _safe_key(key)
        if safe is None:
            dynamic += 1
        else:
            safe_keys.append(safe)
        if _norm(key) not in SENSITIVE_BRANCH_KEYS:
            child_types[_child_type(child)] += 1
    return {
        "value_type": "object",
        "known_keys": sorted(set(safe_keys))[:MAX_KEYS_PER_OBJECT],
        "dynamic_key_count_at_least": dynamic,
        "child_value_types": dict(sorted(child_types.items())),
    }


def summarize_structure(payload: Any) -> dict[str, Any]:
    key_counts: Counter[str] = Counter()
    collection_entries: list[dict[str, Any]] = []
    object_profiles: list[dict[str, Any]] = []
    seen_collection_paths: set[str] = set()
    visited = 0
    truncated = False

    for path, node in _iter_structural(payload):
        visited += 1
        if isinstance(node, dict):
            safe_keys = []
            dynamic_count = 0
            for key, value in node.items():
                if _norm(key) in SENSITIVE_BRANCH_KEYS:
                    continue
                safe = _safe_key(key)
                if safe is None:
                    dynamic_count += 1
                else:
                    safe_keys.append(safe)
                    key_counts[safe] += 1

                if _norm(key) in COLLECTION_MARKERS:
                    collection_path = _safe_path(path, key)
                    if collection_path in seen_collection_paths:
                        continue
                    seen_collection_paths.add(collection_path)
                    kind, count = _collection_size(value)
                    sample_shapes: list[dict[str, Any]] = []
                    decoded = _decode_embedded_json(value)
                    if isinstance(decoded, list):
                        candidates = decoded[:3]
                    elif isinstance(decoded, dict):
                        candidates = list(decoded.values())[:3]
                    else:
                        candidates = []
                    for candidate in candidates:
                        shape = _object_key_shape(candidate)
                        if shape not in sample_shapes:
                            sample_shapes.append(shape)
                    collection_entries.append({
                        "path": collection_path[:240],
                        "property": _safe_key(key) or "<structural-collection>",
                        "container_type": kind,
                        "item_count": count,
                        "sample_item_shapes": sample_shapes[:3],
                    })

            profile_keys = sorted(set(safe_keys))[:MAX_KEYS_PER_OBJECT]
            interesting = bool(set(_norm(k) for k in profile_keys).intersection(
                COLLECTION_MARKERS | {"model", "semanticmodel", "datamodel", "exploration", "query", "visualcontainers", "filterconfig"}
            ))
            if interesting and len(object_profiles) < MAX_PROFILE_ENTRIES:
                object_profiles.append({
                    "path": path[:240],
                    "known_keys": profile_keys,
                    "dynamic_key_count_at_least": dynamic_count,
                    "child_value_types": _object_key_shape(node).get("child_value_types", {}),
                })

        if visited >= MAX_NODES:
            truncated = True
            break

    return {
        "structure_node_count": visited,
        "structure_truncated": truncated,
        "top_level_known_keys": _object_key_shape(payload).get("known_keys", []),
        "known_key_occurrence_counts": dict(sorted(key_counts.items())),
        "semantic_collection_count": len(collection_entries),
        "semantic_collections": collection_entries[:MAX_PROFILE_ENTRIES],
        "interesting_object_profile_count": len(object_profiles),
        "interesting_object_profiles": object_profiles,
        "scalar_values_emitted": False,
        "dynamic_dictionary_keys_emitted": False,
    }


def allowed_url(url: str, target: dict[str, Any]) -> bool:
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


async def run(target: dict[str, Any]) -> dict[str, Any]:
    url = target["models_endpoint"] + "?preferReadOnlySession=true"
    if not allowed_url(url, target):
        raise ValueError("endpoint fora da allowlist exata")
    headers = {
        "User-Agent": "SINE-MG-Structural-Metadata-Audit/1.0",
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
            status = response.status_code
            if not allowed_url(str(response.request.url), target):
                raise ValueError("URL fora da allowlist exata")
            if status != 200:
                raise RuntimeError("endpoint público de metadados não retornou HTTP 200")
            body = bytearray()
            limit = min(int(target.get("max_response_bytes", MAX_RESPONSE_BYTES)), MAX_RESPONSE_BYTES)
            async for chunk in response.aiter_bytes():
                if len(body) + len(chunk) > limit:
                    raise ValueError("resposta excedeu o limite de bytes")
                body.extend(chunk)

    payload = json.loads(bytes(body).decode("utf-8-sig"))
    return {
        "structural_metadata_mapping": True,
        "request_limit": 1,
        "request_method": "GET",
        "http_status": status,
        "body_bytes_processed": len(body),
        **summarize_structure(payload),
        "querydata_called": False,
        "records_read": 0,
        "row_data_read": False,
        "database_access": False,
        "neon_access": False,
        "writes_performed": False,
        "candidates_created": False,
        "publishing_enabled": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Mapeia somente a estrutura dos metadados públicos do relatório SINE-MG."
    )
    parser.add_argument("--target", required=True)
    args = parser.parse_args()
    try:
        if os.getenv("DATABASE_URL", "").strip() or os.getenv("NEON_DATABASE_URL", "").strip():
            raise ValueError("variáveis de banco devem permanecer vazias")
        if os.getenv("PUBLISHING_ENABLED", "false").strip().lower() != "false":
            raise ValueError("publicação deve permanecer desativada")
        manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
        target = manifest["targets"].get(args.target)
        if not isinstance(target, dict):
            raise ValueError("alvo não autorizado")
        exact_url = target["models_endpoint"] + "?preferReadOnlySession=true"
        if not allowed_url(exact_url, target):
            raise ValueError("endpoint fora da allowlist")
        print(json.dumps(asyncio.run(run(target)), ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:
        # Never print exception text; it could contain a remote URL or payload.
        print(json.dumps({
            "error_type": type(exc).__name__,
            "error": "mapeamento interrompido; nenhum dado de vaga foi consultado",
            "querydata_called": False,
            "records_read": 0,
            "row_data_read": False,
            "database_access": False,
            "neon_access": False,
            "writes_performed": False,
            "publishing_enabled": False,
            "scalar_values_emitted": False,
        }, ensure_ascii=False, indent=2))
        return 1


if __name__ == "__main__":
    sys.exit(main())
