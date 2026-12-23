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
MAX_VISUALS = 30
MAX_NODES = 6000
MAX_RESPONSE_BYTES = 1_048_576
MAX_PROJECTIONS_PER_ROLE = 50


def allowed_url(url: str, target: dict[str, Any]) -> bool:
    """Accept only the one public Power BI metadata endpoint in the manifest."""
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
    except Exception:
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


def walk(value: Any, *, max_nodes: int = MAX_NODES) -> Iterator[Any]:
    stack = [value]
    visited = 0
    while stack and visited < max_nodes:
        current = decode_json_string(stack.pop())
        visited += 1
        yield current
        if isinstance(current, dict):
            stack.extend(reversed(list(current.values())))
        elif isinstance(current, list):
            stack.extend(reversed(current))


def shape_only(value: Any, *, depth: int = 0, max_depth: int = 4) -> dict[str, Any]:
    """Describe JSON structure without returning any scalar values."""
    value = decode_json_string(value)
    if isinstance(value, dict):
        keys = sorted(str(key) for key in value.keys())[:40]
        result: dict[str, Any] = {"type": "object", "keys": keys}
        if depth < max_depth:
            children = {}
            for key in keys[:20]:
                if key in value:
                    children[key] = shape_only(value[key], depth=depth + 1, max_depth=max_depth)
            if children:
                result["children"] = children
        return result
    if isinstance(value, list):
        result = {"type": "array", "length": len(value)}
        if depth < max_depth and value:
            result["item_shapes"] = [
                shape_only(item, depth=depth + 1, max_depth=max_depth)
                for item in value[:3]
            ]
        return result
    if value is None:
        return {"type": "null"}
    if isinstance(value, bool):
        return {"type": "boolean"}
    if isinstance(value, (int, float)):
        return {"type": "number"}
    return {"type": "string"}


def _field_metadata(field_value: Any) -> dict[str, str] | None:
    """Extract only semantic field identifiers, never filter or row values."""
    stack: list[tuple[Any, str | None]] = [(decode_json_string(field_value), None)]
    visited = 0
    found: dict[str, str] = {}
    while stack and visited < 250:
        node, kind = stack.pop()
        visited += 1
        node = decode_json_string(node)
        if isinstance(node, dict):
            for candidate in ("Column", "Measure", "Aggregation", "Hierarchy", "Calculation"):
                child = node.get(candidate)
                if isinstance(child, (dict, list)):
                    stack.append((child, candidate.lower()))
            prop = node.get("Property")
            if isinstance(prop, str) and prop and "field" not in found:
                found["field"] = prop[:160]
                if kind:
                    found["kind"] = kind
            source_ref = node.get("SourceRef")
            if isinstance(source_ref, dict):
                entity = source_ref.get("Entity")
                source = source_ref.get("Source")
                if isinstance(entity, str) and entity:
                    found["source_entity"] = entity[:160]
                if isinstance(source, str) and source:
                    found["source_alias"] = source[:120]
            for key, child in node.items():
                if key not in {"Column", "Measure", "Aggregation", "Hierarchy", "Calculation"}:
                    if isinstance(child, (dict, list)):
                        stack.append((child, kind))
        elif isinstance(node, list):
            stack.extend((child, kind) for child in node[:30])
    return found or None


def _query_state_summary(query: Any) -> dict[str, Any]:
    query = decode_json_string(query)
    if not isinstance(query, dict):
        return {
            "query_keys": [],
            "query_shape": shape_only(query),
            "query_state_found": False,
            "roles": [],
            "source_entities": [],
        }

    state = decode_json_string(query.get("queryState"))
    roles: list[dict[str, Any]] = []
    source_entities: list[str] = []
    if isinstance(state, dict):
        for role, role_data in list(state.items())[:40]:
            role_data = decode_json_string(role_data)
            projections = role_data.get("projections") if isinstance(role_data, dict) else None
            projection_summaries = []
            if isinstance(projections, list):
                for projection in projections[:MAX_PROJECTIONS_PER_ROLE]:
                    if not isinstance(projection, dict):
                        continue
                    item: dict[str, Any] = {
                        "projection_keys": sorted(str(key) for key in projection.keys())[:30],
                    }
                    field_value = projection.get("field", projection)
                    field_info = _field_metadata(field_value)
                    if field_info:
                        item["field"] = field_info
                        entity = field_info.get("source_entity")
                        if entity and entity not in source_entities:
                            source_entities.append(entity)
                    for key in ("queryRef", "nativeQueryRef"):
                        value = projection.get(key)
                        if isinstance(value, str) and value:
                            item[key] = value[:180]
                    item["field_shape"] = shape_only(field_value, max_depth=3)
                    projection_summaries.append(item)
            roles.append({
                "role": str(role)[:100],
                "role_keys": sorted(str(key) for key in role_data.keys())[:40]
                if isinstance(role_data, dict) else [],
                "projection_count": len(projections) if isinstance(projections, list) else 0,
                "projections": projection_summaries,
            })

    # Entity names are metadata. Other scalar values, including filter values,
    # are deliberately omitted.
    for node in walk(query, max_nodes=1500):
        if isinstance(node, dict):
            source_ref = node.get("SourceRef")
            if isinstance(source_ref, dict):
                entity = source_ref.get("Entity")
                if isinstance(entity, str) and entity and entity not in source_entities:
                    source_entities.append(entity[:160])

    return {
        "query_keys": sorted(str(key) for key in query.keys())[:60],
        "query_shape": shape_only(query, max_depth=4),
        "query_state_found": isinstance(state, dict),
        "query_state_keys": sorted(str(key) for key in state.keys())[:50]
        if isinstance(state, dict) else [],
        "roles": roles,
        "source_entities": source_entities[:30],
    }


def collect_visual_lists(payload: Any) -> list[list[Any]]:
    if not isinstance(payload, dict):
        return []
    exploration = decode_json_string(payload.get("exploration"))
    if not isinstance(exploration, dict):
        return []

    lists: list[list[Any]] = []
    sections = decode_json_string(exploration.get("sections"))
    if isinstance(sections, list):
        for section in sections[:20]:
            section = decode_json_string(section)
            if isinstance(section, dict):
                visuals = decode_json_string(section.get("visualContainers"))
                if isinstance(visuals, list):
                    lists.append(visuals)
    if lists:
        return lists

    content = decode_json_string(exploration.get("explorationContent"))
    for node in walk(content):
        if isinstance(node, dict):
            visuals = node.get("visualContainers")
            if isinstance(visuals, list):
                lists.append(visuals)
                if len(lists) >= 10:
                    break
    return lists


def summarize_visual(index: int, visual_container: Any) -> dict[str, Any]:
    if not isinstance(visual_container, dict):
        return {"visual_index": index, "query_state_found": False}

    content = decode_json_string(visual_container.get("content"))
    visual = decode_json_string(content.get("visual")) if isinstance(content, dict) else None
    if not isinstance(visual, dict):
        visual = decode_json_string(visual_container.get("visual"))
    if not isinstance(visual, dict):
        visual = {}

    visual_type = visual.get("visualType")
    query = decode_json_string(visual.get("query"))
    if query is None:
        query = decode_json_string(visual_container.get("query"))

    summary = _query_state_summary(query)
    return {
        "visual_index": index,
        "visual_type": visual_type[:120] if isinstance(visual_type, str) else None,
        **summary,
        "metadata_only": True,
    }


def summarize(payload: Any) -> dict[str, Any]:
    summaries: list[dict[str, Any]] = []
    seen: set[str] = set()
    for visual_list in collect_visual_lists(payload):
        for visual in visual_list:
            # Fingerprint is used only for deduplication, never emitted.
            import hashlib
            fingerprint = hashlib.sha256(
                json.dumps(visual, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
            ).hexdigest()
            if fingerprint in seen:
                continue
            seen.add(fingerprint)
            summaries.append(summarize_visual(len(summaries), visual))
            if len(summaries) >= MAX_VISUALS:
                break
        if len(summaries) >= MAX_VISUALS:
            break

    return {
        "visual_count_inspected": len(summaries),
        "visuals_with_query_state": sum(1 for item in summaries if item.get("query_state_found")),
        "visuals": summaries,
        "querydata_called": False,
        "records_read": 0,
        "scalar_values_emitted": False,
        "filter_literal_values_emitted": False,
    }


async def run(target: dict[str, Any]) -> dict[str, Any]:
    url = target["models_endpoint"] + "?preferReadOnlySession=true"
    headers = {
        "User-Agent": "SINE-MG-QueryState-Shape-Audit/1.0",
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
                raise RuntimeError(f"modelsAndExploration HTTP {status}")
            body = bytearray()
            limit = min(int(target.get("max_response_bytes", MAX_RESPONSE_BYTES)), MAX_RESPONSE_BYTES)
            async for chunk in response.aiter_bytes():
                if len(body) + len(chunk) > limit:
                    raise ValueError("Resposta excedeu limite de bytes")
                body.extend(chunk)

    payload = json.loads(bytes(body).decode("utf-8-sig"))
    return {
        "request_limit": 1,
        "http_status": status,
        "body_bytes_processed": len(body),
        "querydata_called": False,
        "records_read": 0,
        "database_access": False,
        "neon_access": False,
        "writes_performed": False,
        "candidates_created": False,
        "publishing_enabled": False,
        "structure": summarize(payload),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", required=True)
    args = parser.parse_args()
    try:
        if os.getenv("DATABASE_URL", "").strip() or os.getenv("NEON_DATABASE_URL", "").strip():
            raise ValueError("Banco deve permanecer desconectado")
        manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
        target = manifest["targets"].get(args.target)
        if not isinstance(target, dict):
            raise ValueError("Alvo não autorizado")
        if not allowed_url(target["models_endpoint"] + "?preferReadOnlySession=true", target):
            raise ValueError("Endpoint fora da allowlist")
        print(json.dumps(asyncio.run(run(target)), ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:
        print(json.dumps({
            "error": f"{type(exc).__name__}: {str(exc)[:200]}",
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
