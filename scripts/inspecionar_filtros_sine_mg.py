from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import urlsplit

import httpx

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "data" / "sine_mg_schema_targets.json"
MAX_RESPONSE_BYTES = 1_048_576
MAX_NODES = 12_000
MAX_FILTERS = 100
MAX_NODES_PER_FILTER = 1_500

FILTER_KEYS = {
    "filter",
    "filters",
    "where",
    "filterconfig",
    "filterconfiguration",
    "filterdefinitions",
    "filterconditions",
    "slicers",
    "pagefilters",
    "reportfilters",
    "visualfilters",
}

OPERATOR_MARKERS = {
    "comparison",
    "comparisonkind",
    "in",
    "notin",
    "and",
    "or",
    "not",
    "contains",
    "startswith",
    "endswith",
    "greaterthan",
    "greaterthanorequal",
    "lessthan",
    "lessthanorequal",
    "equal",
    "equals",
    "notequal",
    "between",
    "isblank",
    "isnotblank",
    "exists",
    "operator",
    "operatorname",
    "conditiontype",
}


def _normalise_key(value: Any) -> str:
    return "".join(char.lower() for char in str(value) if char.isalnum())


def allowed_url(url: str, target: dict[str, Any]) -> bool:
    """Accept only the exact public Power BI metadata endpoint in the manifest."""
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
    """Decode nested JSON strings used in Power BI metadata documents."""
    if isinstance(value, str):
        candidate = value.strip()
        if candidate.startswith(("{", "[")):
            try:
                return json.loads(candidate)
            except json.JSONDecodeError:
                return value
    return value


def walk_with_path(
    value: Any, *, max_nodes: int = MAX_NODES
) -> Iterator[tuple[str, Any]]:
    """Bounded traversal; paths contain structural keys, not scalar values."""
    stack: list[tuple[Any, str]] = [(value, "$" )]
    visited = 0
    while stack and visited < max_nodes:
        current, path = stack.pop()
        current = decode_json_string(current)
        visited += 1
        yield path, current
        if isinstance(current, dict):
            for key, child in reversed(list(current.items())):
                key_text = str(key)[:100]
                stack.append((child, f"{path}.{key_text}"))
        elif isinstance(current, list):
            for index in range(len(current) - 1, -1, -1):
                stack.append((current[index], f"{path}[{index}]"))


def _scope_from_path(path: str) -> str:
    normalised = _normalise_key(path)
    if "reportfilters" in normalised or ".report." in path.lower():
        return "report"
    if "visualcontainers" in normalised or ".visual." in path.lower() or "visualfilters" in normalised:
        return "visual"
    if "pagefilters" in normalised or ".page." in path.lower() or "pages[" in path.lower() or "sections[" in path.lower():
        return "page"
    if ".query" in path.lower() or "querystate" in normalised or ".where" in path.lower():
        return "query"
    if "slicers" in normalised:
        return "slicer"
    return "unknown"


def _filter_summary(path: str, container_key: str, node: Any) -> dict[str, Any]:
    fields: set[str] = set()
    source_entities: set[str] = set()
    source_aliases: set[str] = set()
    query_refs: set[str] = set()
    operator_markers: set[str] = set()
    literal_types: dict[str, int] = {}
    literal_nodes = 0
    operator_value_present = False
    visited = 0

    for _, current in walk_with_path(node, max_nodes=MAX_NODES_PER_FILTER):
        visited += 1
        if not isinstance(current, dict):
            continue

        property_name = current.get("Property")
        if isinstance(property_name, str) and property_name:
            fields.add(property_name[:160])

        source_ref = current.get("SourceRef")
        if isinstance(source_ref, dict):
            entity = source_ref.get("Entity")
            alias = source_ref.get("Source")
            if isinstance(entity, str) and entity:
                source_entities.add(entity[:160])
            if isinstance(alias, str) and alias:
                source_aliases.add(alias[:120])

        for ref_key in ("queryRef", "nativeQueryRef"):
            ref_value = current.get(ref_key)
            if isinstance(ref_value, str) and ref_value:
                query_refs.add(ref_value[:180])

        for key in current.keys():
            normalised = _normalise_key(key)
            if normalised in OPERATOR_MARKERS:
                # Emit only the metadata key name, never its associated value.
                operator_markers.add(str(key)[:80])
                if normalised in {"operator", "operatorname", "conditiontype"}:
                    operator_value_present = True

        if "Literal" in current:
            literal_nodes += 1
            literal = current.get("Literal")
            literal = decode_json_string(literal)
            literal_value = literal.get("Value") if isinstance(literal, dict) else None
            if literal_value is None:
                type_name = "null_or_absent"
            elif isinstance(literal_value, bool):
                type_name = "boolean"
            elif isinstance(literal_value, (int, float)):
                type_name = "number"
            elif isinstance(literal_value, str):
                type_name = "string"
            elif isinstance(literal_value, list):
                type_name = "array"
            elif isinstance(literal_value, dict):
                type_name = "object"
            else:
                type_name = "other"
            literal_types[type_name] = literal_types.get(type_name, 0) + 1

    return {
        "path": path[:240],
        "scope": _scope_from_path(path),
        "container_key": container_key[:80],
        "node_type": type(decode_json_string(node)).__name__,
        "fields": sorted(fields)[:80],
        "source_entities": sorted(source_entities)[:40],
        "source_aliases": sorted(source_aliases)[:40],
        "query_refs": sorted(query_refs)[:40],
        "operator_markers": sorted(operator_markers)[:40],
        "operator_value_present_but_omitted": operator_value_present,
        "literal_node_count": literal_nodes,
        "literal_value_types_only": literal_types,
        "nodes_examined": visited,
    }


def summarize_filters(payload: Any) -> dict[str, Any]:
    summaries: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    truncated = False

    for path, node in walk_with_path(payload):
        if not isinstance(node, dict):
            continue
        for key, child in node.items():
            if _normalise_key(key) not in FILTER_KEYS:
                continue
            child_path = f"{path}.{str(key)[:100]}"
            if child_path in seen_paths:
                continue
            seen_paths.add(child_path)
            if len(summaries) >= MAX_FILTERS:
                truncated = True
                break
            summaries.append(_filter_summary(child_path, str(key), child))
        if len(summaries) >= MAX_FILTERS:
            truncated = True
            break

    scopes = sorted({item["scope"] for item in summaries})
    fields = sorted({field for item in summaries for field in item["fields"]})
    operators = sorted({marker for item in summaries for marker in item["operator_markers"]})
    return {
        "filter_container_count": len(summaries),
        "filter_scopes_found": scopes,
        "distinct_field_identifiers": fields[:120],
        "operator_markers_found": operators[:80],
        "filters_truncated": truncated,
        "filters": summaries,
        "literal_values_emitted": False,
        "arbitrary_scalar_values_emitted": False,
    }


def summarize(payload: Any) -> dict[str, Any]:
    return {
        "metadata_filter_inspection": True,
        **summarize_filters(payload),
        "querydata_called": False,
        "records_read": 0,
        "sample_rows_read": 0,
        "database_access": False,
        "neon_access": False,
        "writes_performed": False,
        "candidates_created": False,
        "publishing_enabled": False,
    }


async def run(target: dict[str, Any]) -> dict[str, Any]:
    url = target["models_endpoint"] + "?preferReadOnlySession=true"
    headers = {
        "User-Agent": "SINE-MG-Filter-Metadata-Audit/1.0",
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
                raise ValueError("endpoint fora da allowlist exata")
            if status != 200:
                raise RuntimeError("endpoint de metadados não retornou HTTP 200")
            body = bytearray()
            limit = min(
                int(target.get("max_response_bytes", MAX_RESPONSE_BYTES)),
                MAX_RESPONSE_BYTES,
            )
            async for chunk in response.aiter_bytes():
                if len(body) + len(chunk) > limit:
                    raise ValueError("resposta excedeu o limite de bytes")
                body.extend(chunk)

    payload = json.loads(bytes(body).decode("utf-8-sig"))
    return {
        "request_limit": 1,
        "http_status": status,
        "body_bytes_processed": len(body),
        "request_method": "GET",
        **summarize(payload),
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Inspeciona somente metadados de filtros do relatório público SINE-MG."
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
        # Do not print exception text: it could contain URLs or remote payload data.
        print(json.dumps({
            "error_type": type(exc).__name__,
            "error": "inspeção interrompida; nenhum dado de vaga foi consultado",
            "querydata_called": False,
            "records_read": 0,
            "database_access": False,
            "neon_access": False,
            "writes_performed": False,
            "publishing_enabled": False,
            "literal_values_emitted": False,
        }, ensure_ascii=False, indent=2))
        return 1


if __name__ == "__main__":
    sys.exit(main())
