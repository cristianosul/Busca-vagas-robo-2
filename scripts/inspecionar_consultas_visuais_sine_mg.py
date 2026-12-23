from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import urlsplit

import httpx

ROOT = Path(__file__).resolve().parents[1]
# The repository workflow runs from the project root; this script is copied there.
MANIFEST = ROOT / "data" / "sine_mg_schema_targets.json"
MAX_VISUALS = 30
MAX_NODES = 5000
MAX_RESPONSE_BYTES = 1_048_576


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
    except Exception:
        return False


def decode_json_string(value: Any) -> Any:
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith(("{", "[")):
            try:
                return json.loads(stripped)
            except json.JSONDecodeError:
                return value
    return value


def walk(value: Any, *, max_nodes: int = MAX_NODES) -> Iterator[Any]:
    """Walk JSON nodes without returning scalar data."""
    stack = [value]
    seen = 0
    while stack and seen < max_nodes:
        current = stack.pop()
        seen += 1
        current = decode_json_string(current)
        yield current
        if isinstance(current, dict):
            stack.extend(reversed(list(current.values())))
        elif isinstance(current, list):
            stack.extend(reversed(current))


def extract_query_objects(value: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    fingerprints: set[str] = set()
    for node in walk(value):
        if not isinstance(node, dict):
            continue
        from_items = node.get("From", node.get("from"))
        select_items = node.get("Select", node.get("select"))
        if not isinstance(from_items, list) or not isinstance(select_items, list):
            continue
        # Require at least one recognizable projection to avoid mistaking unrelated objects.
        if not any(isinstance(item, dict) for item in select_items):
            continue
        fingerprint = hashlib.sha256(
            json.dumps(node, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
        ).hexdigest()
        if fingerprint not in fingerprints:
            fingerprints.add(fingerprint)
            found.append(node)
    return found[:10]


def query_sources(query: dict[str, Any]) -> list[dict[str, Any]]:
    raw = query.get("From", query.get("from", []))
    output = []
    if isinstance(raw, list):
        for item in raw[:30]:
            if not isinstance(item, dict):
                continue
            entry: dict[str, Any] = {}
            if isinstance(item.get("Name"), str):
                entry["alias"] = item["Name"][:120]
            if isinstance(item.get("Entity"), str):
                entry["entity"] = item["Entity"][:160]
            if entry:
                output.append(entry)
    return output


def _projection_field(item: dict[str, Any]) -> dict[str, str] | None:
    """Return only field identifiers from a semantic projection, never constants."""
    stack: list[tuple[Any, str | None]] = [(item, None)]
    visited = 0
    while stack and visited < 100:
        node, kind = stack.pop()
        visited += 1
        if isinstance(node, dict):
            recognized = {"Column", "Measure", "Aggregation", "Hierarchy", "Calculation"}
            for candidate in recognized:
                if candidate in node and isinstance(node[candidate], (dict, list)):
                    stack.append((node[candidate], candidate.lower()))
            prop = node.get("Property")
            if isinstance(prop, str) and prop:
                result = {"field": prop[:160]}
                if kind:
                    result["kind"] = kind
                alias = item.get("Name")
                if isinstance(alias, str) and alias:
                    result["alias"] = alias[:180]
                return result
            for key, child in node.items():
                if key not in recognized and isinstance(child, (dict, list)):
                    stack.append((child, kind))
        elif isinstance(node, list):
            stack.extend((child, kind) for child in node[:30])
    return None


def query_selects(query: dict[str, Any]) -> list[dict[str, str]]:
    raw = query.get("Select", query.get("select", []))
    result = []
    if isinstance(raw, list):
        for item in raw[:100]:
            if isinstance(item, dict):
                field = _projection_field(item)
                if field and field not in result:
                    result.append(field)
    return result


def query_filters(query: dict[str, Any]) -> dict[str, Any]:
    """Summarize predicate structure; deliberately discard all filter constants."""
    raw = query.get("Where", query.get("where", []))
    if not isinstance(raw, list):
        return {"count": 0, "fields": [], "operators": []}
    fields: list[str] = []
    operators: list[str] = []
    operation_keys = {
        "Comparison", "In", "Between", "And", "Or", "Not", "Contains",
        "StartsWith", "EndsWith", "DateSpan", "Condition", "Filter",
    }
    for predicate in raw[:100]:
        for node in walk(predicate, max_nodes=500):
            if isinstance(node, dict):
                prop = node.get("Property")
                if isinstance(prop, str) and prop and prop not in fields:
                    fields.append(prop[:160])
                for key in node.keys():
                    if key in operation_keys and key not in operators:
                        operators.append(key)
    return {"count": len(raw), "fields": fields[:100], "operators": operators[:30]}


def projection_roles(single_visual: Any) -> list[dict[str, Any]]:
    if not isinstance(single_visual, dict):
        return []
    projections = single_visual.get("projections")
    result = []
    if isinstance(projections, dict):
        for role, entries in list(projections.items())[:40]:
            refs = []
            if isinstance(entries, list):
                for entry in entries[:50]:
                    if isinstance(entry, dict) and isinstance(entry.get("queryRef"), str):
                        refs.append(entry["queryRef"][:180])
            result.append({"role": str(role)[:100], "query_refs": refs})
    return result


def collect_visual_lists(payload: Any) -> list[list[Any]]:
    exploration = payload.get("exploration") if isinstance(payload, dict) else None
    if not isinstance(exploration, dict):
        return []
    lists: list[list[Any]] = []
    sections = exploration.get("sections")
    if isinstance(sections, list):
        for section in sections:
            if isinstance(section, dict) and isinstance(section.get("visualContainers"), list):
                lists.append(section["visualContainers"])
    if lists:
        return lists
    # Fallback for report formats that put the pages only under explorationContent.
    content = decode_json_string(exploration.get("explorationContent"))
    for node in walk(content):
        if isinstance(node, dict) and isinstance(node.get("visualContainers"), list):
            lists.append(node["visualContainers"])
            if len(lists) >= 10:
                break
    return lists


def summarize_visual(index: int, visual: Any) -> dict[str, Any]:
    if not isinstance(visual, dict):
        return {"visual_index": index, "visual_type": None, "query_definitions": []}
    config = decode_json_string(visual.get("config"))
    query_value = decode_json_string(visual.get("query"))
    config_nodes = list(walk(config, max_nodes=MAX_NODES)) if config is not None else []
    single_visuals = [
        node.get("singleVisual") for node in config_nodes
        if isinstance(node, dict) and isinstance(node.get("singleVisual"), dict)
    ]
    visual_types = []
    projections = []
    for single in single_visuals:
        visual_type = single.get("visualType")
        if isinstance(visual_type, str) and visual_type not in visual_types:
            visual_types.append(visual_type[:120])
        roles = projection_roles(single)
        if roles:
            projections.extend(roles)
    all_query_roots = []
    for source in (config, query_value):
        if source is not None:
            all_query_roots.extend(extract_query_objects(source))
    # Remove duplicates across config.query / prototypeQuery.
    unique = []
    seen = set()
    for q in all_query_roots:
        fp = hashlib.sha256(json.dumps(q, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()
        if fp not in seen:
            seen.add(fp)
            unique.append(q)
    definitions = []
    for q in unique[:8]:
        definitions.append({
            "sources": query_sources(q),
            "selected_fields": query_selects(q),
            "filters": query_filters(q),
            "query_keys": sorted(str(k) for k in q.keys())[:50],
        })
    return {
        "visual_index": index,
        "visual_type": visual_types,
        "projection_roles": projections[:80],
        "query_definition_count": len(definitions),
        "query_definitions": definitions,
    }


def summarize(payload: Any) -> dict[str, Any]:
    lists = collect_visual_lists(payload)
    visual_summaries = []
    seen_visuals: set[str] = set()
    for visual_list in lists:
        for visual in visual_list:
            fingerprint = hashlib.sha256(
                json.dumps(visual, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
            ).hexdigest()
            if fingerprint in seen_visuals:
                continue
            seen_visuals.add(fingerprint)
            visual_summaries.append(summarize_visual(len(visual_summaries), visual))
            if len(visual_summaries) >= MAX_VISUALS:
                break
        if len(visual_summaries) >= MAX_VISUALS:
            break
    return {
        "visual_count_inspected": len(visual_summaries),
        "visuals_with_query_definitions": sum(1 for item in visual_summaries if item["query_definition_count"]),
        "visuals": visual_summaries,
        "metadata_only": True,
        "scalar_values_emitted": False,
        "filter_literal_values_emitted": False,
    }


async def run(target: dict[str, Any]) -> dict[str, Any]:
    url = target["models_endpoint"] + "?preferReadOnlySession=true"
    headers = {
        "User-Agent": "SINE-MG-Visual-Query-Structure-Audit/1.0",
        "Accept": "application/json",
        "X-PowerBI-ResourceKey": target["resource_key"],
        "Referer": "https://app.powerbi.com/",
    }
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(30, connect=15), follow_redirects=False, headers=headers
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
