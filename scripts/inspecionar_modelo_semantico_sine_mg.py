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
MAX_NODES = 20_000
MAX_TABLES = 100
MAX_COLUMNS_PER_TABLE = 300
MAX_RELATIONSHIPS = 200
MAX_QUERY_SHAPES = 100
MAX_FIELDS = 500

TABLE_COLLECTION_KEYS = {
    "tables", "entities", "modeltables", "semanticmodeltables",
    "entitydefinitions", "tabledefinitions",
}
RELATIONSHIP_COLLECTION_KEYS = {
    "relationships", "modelrelationships", "relations",
    "relationshipdefinitions",
}
COLUMN_COLLECTION_KEYS = {"columns", "modelcolumns", "columndefinitions"}
MEASURE_COLLECTION_KEYS = {"measures", "modelmeasures", "measuredefinitions"}
FILTER_COLLECTION_KEYS = {
    "filter", "filters", "filterconfig", "filterconfiguration",
    "filterdefinitions", "filterconditions", "slicers", "pagefilters",
    "reportfilters", "visualfilters",
}
# These branches may contain records, expressions, or literal values. They are
# deliberately excluded from structural traversal and are never emitted.
SENSITIVE_BRANCH_KEYS = {
    "rows", "data", "dataview", "datavalue", "datavalues", "datatransforms",
    "querydata", "cacheddata", "records", "samples", "sampledata", "values",
    "literal", "expression", "dax", "sql", "mexpression",
    "datasourcecredentials", "credential", "token", "authorization",
}


def _norm(value: Any) -> str:
    return "".join(ch.lower() for ch in str(value) if ch.isalnum())


def _lookup(mapping: dict[str, Any], *names: str) -> Any:
    wanted = {_norm(name) for name in names}
    for key, value in mapping.items():
        if _norm(key) in wanted:
            return value
    return None


def _safe_text(value: Any, limit: int = 180) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()[:limit]
    return None


def allowed_url(url: str, target: dict[str, Any]) -> bool:
    """Allow only the exact public Power BI metadata endpoint in the manifest."""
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
    if isinstance(value, str):
        candidate = value.strip()
        if candidate.startswith(("{", "[")):
            try:
                return json.loads(candidate)
            except json.JSONDecodeError:
                return value
    return value


def walk_safe(value: Any, *, max_nodes: int = MAX_NODES) -> Iterator[tuple[str, Any]]:
    """Bounded structural walk that never descends into data/literal branches."""
    stack: list[tuple[Any, str]] = [(value, "$")]
    visited = 0
    while stack and visited < max_nodes:
        current, path = stack.pop()
        current = decode_json_string(current)
        visited += 1
        yield path, current
        if isinstance(current, dict):
            for key, child in reversed(list(current.items())):
                if _norm(key) in SENSITIVE_BRANCH_KEYS:
                    continue
                stack.append((child, f"{path}.{str(key)[:100]}"))
        elif isinstance(current, list):
            for index in range(len(current) - 1, -1, -1):
                stack.append((current[index], f"{path}[{index}]"))


def _collection_items(value: Any) -> list[tuple[str | None, dict[str, Any]]]:
    value = decode_json_string(value)
    found: list[tuple[str | None, dict[str, Any]]] = []
    if isinstance(value, list):
        for item in value[:MAX_TABLES * 4]:
            item = decode_json_string(item)
            if isinstance(item, dict):
                found.append((None, item))
    elif isinstance(value, dict):
        for key, item in list(value.items())[:MAX_TABLES * 4]:
            item = decode_json_string(item)
            if isinstance(item, dict):
                found.append((_safe_text(key), item))
    return found


def _named_items(value: Any, *, limit: int) -> list[tuple[str | None, dict[str, Any]]]:
    value = decode_json_string(value)
    output: list[tuple[str | None, dict[str, Any]]] = []
    if isinstance(value, list):
        for item in value[:limit]:
            item = decode_json_string(item)
            if isinstance(item, dict):
                output.append((None, item))
    elif isinstance(value, dict):
        for key, item in list(value.items())[:limit]:
            item = decode_json_string(item)
            if isinstance(item, dict):
                output.append((_safe_text(key), item))
    return output


def _read_columns(table: dict[str, Any]) -> list[dict[str, Any]]:
    raw = _lookup(table, "columns", "modelColumns", "columnDefinitions")
    columns: list[dict[str, Any]] = []
    seen: set[str] = set()
    for fallback_name, column in _named_items(raw, limit=MAX_COLUMNS_PER_TABLE):
        name = _safe_text(_lookup(column, "name", "columnName", "displayName")) or fallback_name
        if not name or _norm(name) in seen:
            continue
        seen.add(_norm(name))
        item: dict[str, Any] = {"column_name": name}
        data_type = _safe_text(_lookup(column, "dataType", "type", "columnType"), 80)
        if data_type:
            item["data_type"] = data_type
        hidden = _lookup(column, "isHidden", "hidden")
        if isinstance(hidden, bool):
            item["is_hidden"] = hidden
        columns.append(item)
    return columns


def _read_measures(table: dict[str, Any]) -> list[str]:
    raw = _lookup(table, "measures", "modelMeasures", "measureDefinitions")
    names: list[str] = []
    seen: set[str] = set()
    for fallback_name, measure in _named_items(raw, limit=MAX_COLUMNS_PER_TABLE):
        name = _safe_text(_lookup(measure, "name", "measureName", "displayName")) or fallback_name
        if name and _norm(name) not in seen:
            seen.add(_norm(name))
            names.append(name)
    return names


def summarize_tables(payload: Any) -> dict[str, Any]:
    tables: list[dict[str, Any]] = []
    seen: set[str] = set()
    collection_keys: set[str] = set()

    for path, node in walk_safe(payload):
        if not isinstance(node, dict):
            continue
        for key, value in node.items():
            if _norm(key) not in TABLE_COLLECTION_KEYS:
                continue
            collection_keys.add(str(key)[:80])
            for fallback_name, table in _collection_items(value):
                name = _safe_text(_lookup(table, "name", "tableName", "entityName", "displayName")) or fallback_name
                if not name:
                    continue
                key_norm = _norm(name)
                if key_norm in seen:
                    continue
                columns = _read_columns(table)
                measures = _read_measures(table)
                # A candidate must look like a model table, not just an arbitrary
                # object that happens to contain a property called "name".
                if not columns and not measures and not any(
                    _norm(k) in {"isHidden", "storageMode", "partitions", "sourceLineageTag"}
                    for k in table
                ):
                    continue
                seen.add(key_norm)
                tables.append({
                    "table_name": name,
                    "column_count": len(columns),
                    "columns": columns[:MAX_COLUMNS_PER_TABLE],
                    "measure_count": len(measures),
                    "measure_names": measures[:MAX_COLUMNS_PER_TABLE],
                    "metadata_path": path[:220],
                })
                if len(tables) >= MAX_TABLES:
                    break
        if len(tables) >= MAX_TABLES:
            break

    return {
        "schema_collection_keys_found": sorted(collection_keys),
        "semantic_table_count": len(tables),
        "tables": tables,
    }


def _endpoint_from_relationship_side(value: Any) -> tuple[str | None, str | None]:
    value = decode_json_string(value)
    if not isinstance(value, dict):
        return None, None
    table = _safe_text(_lookup(value, "table", "tableName", "entity", "entityName", "name"))
    column = _safe_text(_lookup(value, "column", "columnName", "property"))
    return table, column


def _relationship_summary(item: dict[str, Any]) -> dict[str, Any] | None:
    from_table = _safe_text(_lookup(item, "fromTable", "fromTableName", "sourceTable", "sourceEntity"))
    from_column = _safe_text(_lookup(item, "fromColumn", "fromColumnName", "sourceColumn"))
    to_table = _safe_text(_lookup(item, "toTable", "toTableName", "targetTable", "targetEntity"))
    to_column = _safe_text(_lookup(item, "toColumn", "toColumnName", "targetColumn"))

    nested_from = _lookup(item, "from", "source")
    nested_to = _lookup(item, "to", "target")
    nested_from_table, nested_from_column = _endpoint_from_relationship_side(nested_from)
    nested_to_table, nested_to_column = _endpoint_from_relationship_side(nested_to)
    from_table = from_table or nested_from_table
    from_column = from_column or nested_from_column
    to_table = to_table or nested_to_table
    to_column = to_column or nested_to_column

    if not any((from_table, from_column, to_table, to_column)):
        return None
    result: dict[str, Any] = {
        "from_table": from_table,
        "from_column": from_column,
        "to_table": to_table,
        "to_column": to_column,
    }
    for output_key, aliases in (
        ("cardinality", ("cardinality", "relationshipCardinality")),
        ("cross_filtering", ("crossFilteringBehavior", "crossFilterDirection", "filterDirection")),
    ):
        value = _safe_text(_lookup(item, *aliases), 80)
        if value:
            result[output_key] = value
    active = _lookup(item, "isActive", "active")
    if isinstance(active, bool):
        result["is_active"] = active
    return result


def summarize_relationships(payload: Any) -> dict[str, Any]:
    relationships: list[dict[str, Any]] = []
    seen: set[str] = set()
    collection_keys: set[str] = set()
    for path, node in walk_safe(payload):
        if not isinstance(node, dict):
            continue
        for key, value in node.items():
            if _norm(key) not in RELATIONSHIP_COLLECTION_KEYS:
                continue
            collection_keys.add(str(key)[:80])
            for _, item in _named_items(value, limit=MAX_RELATIONSHIPS):
                summary = _relationship_summary(item)
                if summary is None:
                    continue
                fingerprint = json.dumps(summary, sort_keys=True, ensure_ascii=False)
                if fingerprint not in seen:
                    seen.add(fingerprint)
                    summary["metadata_path"] = path[:220]
                    relationships.append(summary)
                if len(relationships) >= MAX_RELATIONSHIPS:
                    break
        if len(relationships) >= MAX_RELATIONSHIPS:
            break
    return {
        "relationship_collection_keys_found": sorted(collection_keys),
        "relationship_count": len(relationships),
        "relationships": relationships,
    }


def _source_ref(node: Any) -> tuple[str | None, str | None]:
    node = decode_json_string(node)
    if not isinstance(node, dict):
        return None, None
    source_ref = _lookup(node, "sourceRef")
    source_ref = decode_json_string(source_ref)
    # Query projections keep SourceRef inside Expression. Read only that
    # structural pointer; never descend into or emit formula text.
    if not isinstance(source_ref, dict):
        expression = decode_json_string(_lookup(node, "expression"))
        if isinstance(expression, dict):
            source_ref = decode_json_string(_lookup(expression, "sourceRef"))
    if not isinstance(source_ref, dict):
        return None, None
    return (
        _safe_text(_lookup(source_ref, "entity")),
        _safe_text(_lookup(source_ref, "source", "alias"), 100),
    )


def _field_references(node: Any, *, limit: int = 200) -> list[dict[str, str]]:
    output: list[dict[str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    for _, child in walk_safe(node, max_nodes=2_000):
        if not isinstance(child, dict):
            continue
        prop = _safe_text(_lookup(child, "property", "columnName"))
        if not prop:
            continue
        entity, alias = _source_ref(child)
        # Some Power BI projections put SourceRef one level below Column.
        if not entity and not alias:
            column_node = _lookup(child, "column", "measure")
            if isinstance(column_node, dict):
                entity, alias = _source_ref(column_node)
                if not prop:
                    prop = _safe_text(_lookup(column_node, "property"))
        key = (entity or "", alias or "", prop)
        if key in seen:
            continue
        seen.add(key)
        item = {"field_name": prop}
        if entity:
            item["source_entity"] = entity
        if alias:
            item["source_alias"] = alias
        output.append(item)
        if len(output) >= limit:
            break
    return output


def summarize_query_references(payload: Any) -> dict[str, Any]:
    query_shapes: list[dict[str, Any]] = []
    seen_shapes: set[str] = set()
    for path, node in walk_safe(payload):
        if not isinstance(node, dict):
            continue
        from_items = _lookup(node, "from")
        select_items = _lookup(node, "select")
        if not isinstance(from_items, list) or not isinstance(select_items, list):
            continue
        sources: list[dict[str, str]] = []
        for source in from_items[:80]:
            source = decode_json_string(source)
            if not isinstance(source, dict):
                continue
            entity = _safe_text(_lookup(source, "entity"))
            alias = _safe_text(_lookup(source, "name", "alias"), 100)
            if entity:
                item = {"entity": entity}
                if alias:
                    item["alias"] = alias
                if item not in sources:
                    sources.append(item)
        fields = _field_references(select_items, limit=MAX_FIELDS)
        if not sources and not fields:
            continue
        summary = {"sources": sources, "selected_fields": fields, "metadata_path": path[:220]}
        fingerprint = json.dumps({"sources": sources, "fields": fields}, sort_keys=True, ensure_ascii=False)
        if fingerprint not in seen_shapes:
            seen_shapes.add(fingerprint)
            query_shapes.append(summary)
        if len(query_shapes) >= MAX_QUERY_SHAPES:
            break
    all_sources: list[dict[str, str]] = []
    all_fields: list[dict[str, str]] = []
    for shape in query_shapes:
        for source in shape["sources"]:
            if source not in all_sources:
                all_sources.append(source)
        for field in shape["selected_fields"]:
            if field not in all_fields:
                all_fields.append(field)
    return {
        "query_shape_count": len(query_shapes),
        "query_sources": all_sources[:MAX_FIELDS],
        "query_selected_fields": all_fields[:MAX_FIELDS],
    }


def summarize_filter_references(payload: Any) -> dict[str, Any]:
    fields: list[dict[str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    containers = 0
    for _, node in walk_safe(payload):
        if not isinstance(node, dict):
            continue
        for key, value in node.items():
            if _norm(key) not in FILTER_COLLECTION_KEYS:
                continue
            containers += 1
            for field in _field_references(value, limit=MAX_FIELDS):
                key_tuple = (
                    field.get("source_entity", ""),
                    field.get("source_alias", ""),
                    field["field_name"],
                )
                if key_tuple not in seen:
                    seen.add(key_tuple)
                    fields.append(field)
                if len(fields) >= MAX_FIELDS:
                    break
    return {"filter_container_count": containers, "filter_fields": fields[:MAX_FIELDS]}


def _crosswalk(
    tables: list[dict[str, Any]],
    query_summary: dict[str, Any],
    filter_summary: dict[str, Any],
) -> dict[str, Any]:
    table_by_norm = {_norm(item["table_name"]): item for item in tables}
    alias_to_entity: dict[str, str] = {}
    for source in query_summary["query_sources"]:
        if source.get("alias") and source.get("entity"):
            alias_to_entity[_norm(source["alias"])] = source["entity"]

    source_matches: list[dict[str, str]] = []
    for source in query_summary["query_sources"]:
        entity = source.get("entity", "")
        match = "exact_table_name_match" if _norm(entity) in table_by_norm else "not_confirmed_in_exposed_schema"
        item = {"query_entity": entity, "schema_match": match}
        if source.get("alias"):
            item["query_alias"] = source["alias"]
        if item not in source_matches:
            source_matches.append(item)

    def field_matches(fields: list[dict[str, str]]) -> list[dict[str, str]]:
        output: list[dict[str, str]] = []
        seen: set[tuple[str, str, str]] = set()
        for field in fields:
            entity = field.get("source_entity")
            if not entity and field.get("source_alias"):
                entity = alias_to_entity.get(_norm(field["source_alias"]))
            table = table_by_norm.get(_norm(entity or ""))
            column_names = {_norm(col["column_name"]) for col in table["columns"]} if table else set()
            column_status = (
                "exact_column_name_match" if table and _norm(field["field_name"]) in column_names
                else "table_not_confirmed" if not table
                else "column_not_found_in_exposed_schema"
            )
            item = {
                "field_name": field["field_name"],
                "schema_table_match": "exact_table_name_match" if table else "not_confirmed_in_exposed_schema",
                "schema_column_match": column_status,
            }
            if entity:
                item["resolved_query_entity"] = entity
            key = (item.get("resolved_query_entity", ""), item["field_name"], column_status)
            if key not in seen:
                seen.add(key)
                output.append(item)
            if len(output) >= MAX_FIELDS:
                break
        return output

    return {
        "query_source_table_matches": source_matches[:MAX_FIELDS],
        "query_field_schema_matches": field_matches(query_summary["query_selected_fields"]),
        "filter_field_schema_matches": field_matches(filter_summary["filter_fields"]),
        "match_policy": "exact name only; absence from exposed metadata is not proof that a field does not exist",
    }


def summarize(payload: Any) -> dict[str, Any]:
    table_summary = summarize_tables(payload)
    relationship_summary = summarize_relationships(payload)
    query_summary = summarize_query_references(payload)
    filter_summary = summarize_filter_references(payload)
    crosswalk = _crosswalk(table_summary["tables"], query_summary, filter_summary)
    return {
        "semantic_model_metadata_inspection": True,
        **table_summary,
        **relationship_summary,
        **query_summary,
        **filter_summary,
        **crosswalk,
        "literal_values_emitted": False,
        "arbitrary_scalar_values_emitted": False,
        "expressions_or_formulas_emitted": False,
        "row_data_read": False,
        "querydata_called": False,
        "records_read": 0,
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
        "User-Agent": "SINE-MG-Semantic-Model-Metadata-Audit/1.0",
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
        "request_limit": 1,
        "http_status": status,
        "body_bytes_processed": len(body),
        "request_method": "GET",
        **summarize(payload),
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Inspeciona apenas metadados estruturais do modelo semântico público SINE-MG."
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
        # Suppress exception text because it can contain remote payload or URL data.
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
            "literal_values_emitted": False,
        }, ensure_ascii=False, indent=2))
        return 1


if __name__ == "__main__":
    sys.exit(main())
