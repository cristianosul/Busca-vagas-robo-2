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
MAX_NODES = 8_000
MAX_RESPONSE_BYTES = 1_048_576


def allowed_url(url: str, target: dict[str, Any]) -> bool:
    """Allow only the exact public Power BI metadata endpoint."""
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
    """Decode JSON embedded as strings in Power BI's nested report structure."""
    if isinstance(value, str):
        candidate = value.strip()
        if candidate.startswith(("{", "[")):
            try:
                return json.loads(candidate)
            except json.JSONDecodeError:
                return value
    return value


def walk(value: Any, *, max_nodes: int = MAX_NODES) -> Iterator[Any]:
    """Walk bounded JSON structure; callers emit identifiers, never scalar values."""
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


def _fingerprint(value: Any) -> str:
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _add_visual_list(
    output: list[list[Any]], fingerprints: set[str], value: Any
) -> None:
    value = decode_json_string(value)
    if not isinstance(value, list):
        return
    fingerprint = _fingerprint(value)
    if fingerprint not in fingerprints:
        fingerprints.add(fingerprint)
        output.append(value)


def collect_visual_lists(payload: Any) -> list[list[Any]]:
    """Read PBIR page definitions and the compact exploration section fallback.

    Power BI can encode explorationContent, explorationDocument, pages, visual
    content, and visual query as JSON strings at multiple nesting levels.
    """
    if not isinstance(payload, dict):
        return []
    exploration = decode_json_string(payload.get("exploration"))
    if not isinstance(exploration, dict):
        return []

    output: list[list[Any]] = []
    fingerprints: set[str] = set()
    content = decode_json_string(exploration.get("explorationContent"))

    if isinstance(content, dict):
        document = decode_json_string(content.get("explorationDocument"))
        if isinstance(document, dict):
            pages = decode_json_string(document.get("pages"))
            if isinstance(pages, list):
                for page in pages[:20]:
                    page = decode_json_string(page)
                    if isinstance(page, dict):
                        _add_visual_list(output, fingerprints, page.get("visualContainers"))

        # Some report versions place the page/document one or more levels deeper.
        for node in walk(content):
            if isinstance(node, dict) and "visualContainers" in node:
                _add_visual_list(output, fingerprints, node.get("visualContainers"))

    sections = decode_json_string(exploration.get("sections"))
    if isinstance(sections, list):
        for section in sections[:20]:
            section = decode_json_string(section)
            if isinstance(section, dict):
                _add_visual_list(output, fingerprints, section.get("visualContainers"))

    return output


def _find_field(value: Any) -> dict[str, str] | None:
    """Extract only a semantic field identifier from a projection."""
    for node in walk(value, max_nodes=500):
        if not isinstance(node, dict):
            continue
        prop = node.get("Property")
        if isinstance(prop, str) and prop:
            result = {"field": prop[:160]}
            for key in ("Column", "Measure", "Aggregation", "Hierarchy", "Calculation"):
                if key in node:
                    result["kind"] = key.lower()
                    break
            return result
    return None


def _source_entities(query: Any) -> list[str]:
    entities: list[str] = []
    for node in walk(query, max_nodes=1_500):
        if not isinstance(node, dict):
            continue
        sources = node.get("From", node.get("from"))
        if isinstance(sources, list):
            for source in sources[:30]:
                if isinstance(source, dict) and isinstance(source.get("Entity"), str):
                    name = source["Entity"][:160]
                    if name not in entities:
                        entities.append(name)
        source_ref = node.get("SourceRef")
        if isinstance(source_ref, dict) and isinstance(source_ref.get("Entity"), str):
            name = source_ref["Entity"][:160]
            if name not in entities:
                entities.append(name)
    return entities[:30]


def _legacy_query_shapes(query: Any) -> list[dict[str, Any]]:
    """Summarize legacy From/Select definitions without emitting filter values."""
    results: list[dict[str, Any]] = []
    seen: set[str] = set()
    for node in walk(query, max_nodes=1_500):
        if not isinstance(node, dict):
            continue
        from_items = node.get("From", node.get("from"))
        select_items = node.get("Select", node.get("select"))
        if not isinstance(from_items, list) or not isinstance(select_items, list):
            continue
        sources = []
        for source in from_items[:30]:
            if not isinstance(source, dict):
                continue
            entry: dict[str, str] = {}
            if isinstance(source.get("Name"), str):
                entry["alias"] = source["Name"][:100]
            if isinstance(source.get("Entity"), str):
                entry["entity"] = source["Entity"][:160]
            if entry:
                sources.append(entry)
        fields = []
        for projection in select_items[:100]:
            field = _find_field(projection)
            if field and field not in fields:
                fields.append(field)
        summary = {
            "source_count": len(from_items),
            "sources": sources,
            "select_count": len(select_items),
            "selected_fields": fields[:100],
        }
        key = _fingerprint(summary)
        if key not in seen:
            seen.add(key)
            results.append(summary)
        if len(results) >= 5:
            break
    return results


def _query_state_summary(query: Any) -> dict[str, Any]:
    query = decode_json_string(query)
    if not isinstance(query, dict):
        return {
            "query_keys": [], "roles": [], "selected_fields": [],
            "source_entities": [], "legacy_query_shapes": [],
        }

    state = decode_json_string(query.get("queryState"))
    roles: list[dict[str, Any]] = []
    all_fields: list[dict[str, str]] = []
    if isinstance(state, dict):
        for role, role_data in list(state.items())[:40]:
            role_data = decode_json_string(role_data)
            projections = role_data.get("projections") if isinstance(role_data, dict) else None
            role_fields: list[dict[str, str]] = []
            if isinstance(projections, list):
                for projection in projections[:60]:
                    if not isinstance(projection, dict):
                        continue
                    field = _find_field(projection.get("field", projection))
                    entry: dict[str, str] = {}
                    if field:
                        entry.update(field)
                    for prop in ("queryRef", "nativeQueryRef"):
                        value = projection.get(prop)
                        if isinstance(value, str) and value:
                            entry[prop] = value[:180]
                    if entry:
                        role_fields.append(entry)
                        if entry not in all_fields:
                            all_fields.append(entry)
            roles.append({
                "role": str(role)[:100],
                "projection_count": len(projections) if isinstance(projections, list) else 0,
                "fields": role_fields[:60],
            })

    return {
        "query_keys": sorted(str(key) for key in query.keys())[:60],
        "roles": roles,
        "selected_fields": all_fields[:150],
        "source_entities": _source_entities(query),
        "legacy_query_shapes": _legacy_query_shapes(query),
    }


def summarize_visual(index: int, visual_container: Any) -> dict[str, Any]:
    if not isinstance(visual_container, dict):
        return {"visual_index": index, "visual_type": [], "query_present": False, "query_definitions": []}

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
    summary = _query_state_summary(query)

    # Older versions expose the semantic query in config.prototypeQuery.
    config = decode_json_string(visual_container.get("config"))
    legacy_config_queries: list[dict[str, Any]] = []
    if config is not None:
        for node in walk(config):
            if isinstance(node, dict):
                single = node.get("singleVisual")
                if isinstance(single, dict):
                    kind = single.get("visualType")
                    if isinstance(kind, str) and kind not in visual_types:
                        visual_types.append(kind[:120])
                legacy_config_queries.extend(_legacy_query_shapes(node))
                if len(legacy_config_queries) >= 5:
                    break

    legacy = summary["legacy_query_shapes"]
    for item in legacy_config_queries:
        if item not in legacy:
            legacy.append(item)
    has_query = bool(
        summary["roles"] or summary["selected_fields"] or summary["source_entities"]
        or summary["legacy_query_shapes"]
    )
    definitions = []
    if has_query:
        definitions.append({
            "source_entities": summary["source_entities"],
            "roles": summary["roles"],
            "selected_fields": summary["selected_fields"],
            "legacy_query_shapes": summary["legacy_query_shapes"][:5],
            "query_keys": summary["query_keys"],
        })

    return {
        "visual_index": index,
        "visual_type": visual_types,
        "query_present": has_query,
        "query_definition_count": len(definitions),
        "query_definitions": definitions,
        "metadata_only": True,
    }


def summarize(payload: Any) -> dict[str, Any]:
    visual_lists = collect_visual_lists(payload)
    output: list[dict[str, Any]] = []
    seen: set[str] = set()
    for visual_list in visual_lists:
        for visual in visual_list:
            fingerprint = _fingerprint(visual)
            if fingerprint in seen:
                continue
            seen.add(fingerprint)
            output.append(summarize_visual(len(output), visual))
            if len(output) >= MAX_VISUALS:
                break
        if len(output) >= MAX_VISUALS:
            break

    return {
        "visual_count_inspected": len(output),
        "visuals_with_query_definitions": sum(1 for item in output if item["query_definition_count"]),
        "visuals": output,
        "metadata_only": True,
        "scalar_values_emitted": False,
        "filter_literal_values_emitted": False,
    }


async def run(target: dict[str, Any]) -> dict[str, Any]:
    url = target["models_endpoint"] + "?preferReadOnlySession=true"
    if not allowed_url(url, target):
        raise ValueError("Endpoint fora da allowlist exata")
    headers = {
        "User-Agent": "SINE-MG-Visual-Query-Structure-Audit/2.0",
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
