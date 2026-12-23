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
MANIFEST = ROOT / "data" / "sine_mg_schema_targets.json"
MAX_VISUALS = 30
MAX_NODES = 8000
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


def _add_visual_list(lists: list[list[Any]], fingerprints: set[str], value: Any) -> None:
    if not isinstance(value, list):
        return
    fingerprint = hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
    ).hexdigest()
    if fingerprint not in fingerprints:
        fingerprints.add(fingerprint)
        lists.append(value)


def collect_visual_lists(payload: Any) -> list[list[Any]]:
    """Read both the short exploration index and the full PBIR page definitions."""
    if not isinstance(payload, dict):
        return []
    exploration = decode_json_string(payload.get("exploration"))
    if not isinstance(exploration, dict):
        return []

    lists: list[list[Any]] = []
    fingerprints: set[str] = set()
    exploration_content = decode_json_string(exploration.get("explorationContent"))

    # Full visual definitions are stored under explorationDocument.pages.
    if isinstance(exploration_content, dict):
        document = decode_json_string(exploration_content.get("explorationDocument"))
        if isinstance(document, dict):
            pages = decode_json_string(document.get("pages"))
            if isinstance(pages, list):
                for page in pages[:20]:
                    page = decode_json_string(page)
                    if isinstance(page, dict):
                        _add_visual_list(lists, fingerprints, decode_json_string(page.get("visualContainers")))

        # Search nested JSON-encoded definitions, but only collect named visual arrays.
        for node in walk(exploration_content):
            if isinstance(node, dict):
                _add_visual_list(lists, fingerprints, node.get("visualContainers"))

    # Keep the compact exploration section list as a fallback/secondary source.
    sections = decode_json_string(exploration.get("sections"))
    if isinstance(sections, list):
        for section in sections[:20]:
            section = decode_json_string(section)
            if isinstance(section, dict):
                _add_visual_list(lists, fingerprints, decode_json_string(section.get("visualContainers")))

    return lists


def _find_field(item: Any) -> dict[str, str] | None:
    for node in walk(item, max_nodes=300):
        if not isinstance(node, dict):
            continue
        prop = node.get("Property")
        if isinstance(prop, str) and prop:
            result = {"field": prop[:160]}
            for key in ("Column", "Measure", "Aggregation", "Hierarchy"):
                if key in node:
                    result["kind"] = key.lower()
                    break
            return result
    return None


def _source_entities(query: Any) -> list[str]:
    found: list[str] = []
    for node in walk(query, max_nodes=1000):
        if not isinstance(node, dict):
            continue
        sources = node.get("From", node.get("from"))
        if isinstance(sources, list):
            for source in sources[:30]:
                if isinstance(source, dict) and isinstance(source.get("Entity"), str):
                    name = source["Entity"][:160]
                    if name not in found:
                        found.append(name)
        source_ref = node.get("SourceRef")
        if isinstance(source_ref, dict) and isinstance(source_ref.get("Entity"), str):
            name = source_ref["Entity"][:160]
            if name not in found:
                found.append(name)
    return found[:30]


def _query_state_summary(query: Any) -> dict[str, Any]:
    query = decode_json_string(query)
    if not isinstance(query, dict):
        return {"query_keys": [], "roles": [], "selected_fields": [], "source_entities": [], "legacy_query_shapes": []}

    state = decode_json_string(query.get("queryState"))
    roles: list[dict[str, Any]] = []
    fields: list[dict[str, str]] = []
    if isinstance(state, dict):
        for role, role_data in list(state.items())[:40]:
            role_data = decode_json_string(role_data)
            projections = role_data.get("projections") if isinstance(role_data, dict) else None
            role_fields = []
            if isinstance(projections, list):
                for projection in projections[:60]:
                    if not isinstance(projection, dict):
                        continue
                    field = _find_field(projection.get("field", projection))
                    item: dict[str, str] = {}
                    if field:
                        item.update(field)
                    for prop in ("queryRef", "nativeQueryRef"):
                        value = projection.get(prop)
                        if isinstance(value, str) and value:
                            item[prop] = value[:180]
                    if item:
                        role_fields.append(item)
                        if item not in fields:
                            fields.append(item)
            roles.append({"role": str(role)[:100], "projection_count": len(projections) if isinstance(projections, list) else 0, "fields": role_fields[:60]})

    # Some report versions expose the legacy DAX query shape (From/Select).
    legacy_queries = []
    for node in walk(query, max_nodes=1500):
        if isinstance(node, dict):
            source = node.get("From", node.get("from"))
            select = node.get("Select", node.get("select"))
            if isinstance(source, list) and isinstance(select, list):
                legacy_fields = []
                for item in select[:100]:
                    field = _find_field(item)
                    if field and field not in legacy_fields:
                        legacy_fields.append(field)
                legacy_queries.append({"from_count": len(source), "select_count": len(select), "selected_fields": legacy_fields[:100]})
                if len(legacy_queries) >= 5:
                    break

    return {
        "query_keys": sorted(str(key) for key in query.keys())[:60],
        "roles": roles,
        "selected_fields": fields[:150],
        "source_entities": _source_entities(query),
        "legacy_query_shapes": legacy_queries,
    }


def summarize_visual(index: int, visual_container: Any) -> dict[str, Any]:
    if not isinstance(visual_container, dict):
        return {"visual_index": index, "visual_type": [], "query_present": False}

    content = decode_json_string(visual_container.get("content"))
    visual = decode_json_string(content.get("visual")) if isinstance(content, dict) else None
    if not isinstance(visual, dict):
        visual = decode_json_string(visual_container.get("visual"))
    if not isinstance(visual, dict):
        visual = {}

    visual_types: list[str] = []
    visual_type = visual.get("visualType")
    if isinstance(visual_type, str):
        visual_types.append(visual_type[:120])

    query = decode_json_string(visual.get("query"))
    if query is None:
        query = decode_json_string(visual_container.get("query"))
    query_summary = _query_state_summary(query)

    # Fallback for older config/prototypeQuery layouts.
    config = decode_json_string(visual_container.get("config"))
    if config is not None:
        for node in walk(config, max_nodes=MAX_NODES):
            if isinstance(node, dict):
                single = node.get("singleVisual")
                if isinstance(single, dict):
                    kind = single.get("visualType")
                    if isinstance(kind, str) and kind not in visual_types:
                        visual_types.append(kind[:120])

    has_query = bool(query_summary["query_keys"] or query_summary["roles"] or query_summary["legacy_query_shapes"])
    return {
        "visual_index": index,
        "visual_type": visual_types,
        "query_present": has_query,
        "query_structure": query_summary,
        "metadata_only": True,
    }


def summarize(payload: Any) -> dict[str, Any]:
    lists = collect_visual_lists(payload)
    summaries: list[dict[str, Any]] = []
    seen: set[str] = set()
    for visual_list in lists:
        for visual in visual_list:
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
        "visuals_with_query_definitions": sum(1 for item in summaries if item["query_present"]),
        "visuals": summaries,
        "metadata_only": True,
        "scalar_values_emitted": False,
        "filter_literal_values_emitted": False,
    }


async def run(target: dict[str, Any]) -> dict[str, Any]:
    url = target["models_endpoint"] + "?preferReadOnlySession=true"
    headers = {
        "User-Agent": "SINE-MG-Visual-Config-Metadata-Audit/1.0",
        "Accept": "application/json",
        "X-PowerBI-ResourceKey": target["resource_key"],
        "Referer": "https://app.powerbi.com/",
    }
    async with httpx.AsyncClient(timeout=httpx.Timeout(30, connect=15), follow_redirects=False, headers=headers) as client:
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
