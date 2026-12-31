from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "data" / "sine_mg_schema_targets.json"
MAX_RESPONSE_BYTES = 1_048_576
MAX_VISUALS = 30
MAX_NODES_PER_VISUAL = 10_000
MAX_DEPTH = 14
MAX_LIST_ITEMS = 200
MAX_EMBEDDED_JSON_CHARS = 1_048_576

# These keys identify branches that may contain row-level or literal content.
# Their children are not traversed, even though the output never prints values.
SENSITIVE_KEYS = {
    "data", "rows", "row", "records", "record", "dataview", "datavalue",
    "datavalues", "datatransforms", "querydata", "queryresult", "queryresults",
    "resultset", "cacheddata", "sampledata", "rawdata", "literal", "values",
    "value", "selectedvalues", "filtervalue", "filtervalues", "filter",
    "filters", "visualfilters", "where", "condition", "token", "authorization",
    "headers", "cookie", "credentials", "datasourcecredentials", "queryparameters",
}

# Only these keys are parsed when their values are JSON-encoded strings.
# Any other string is treated as an opaque scalar and is never parsed or emitted.
ENCODED_STRUCTURAL_KEYS = {
    "content", "config", "explorationcontent", "explorationdocument", "query",
    "querystate", "prototypequery", "singlevisual", "visual", "sections",
    "pages", "visualcontainers", "models", "report", "model", "layout", "layouts", "exploration",
}

KEY_FAMILIES = {
    "visual": {"visual", "visualtype", "singlevisual", "prototypequery", "query", "querystate", "projections", "from", "select"},
    "page_and_container": {"pages", "sections", "visualcontainers", "explorationcontent", "explorationdocument"},
    "model": {"models", "model", "relationships", "tables", "columns", "measures", "entities", "schema", "fields"},
    "configuration": {"content", "config", "layouts", "objects", "position", "displayname", "name", "id"},
    "other_known_structure": {"exploration", "report", "layout", "queryref", "nativequeryref", "expression", "column", "measure", "sourceref", "property"},
}


def normalize_key(value: Any) -> str:
    return "".join(ch.lower() for ch in str(value) if ch.isalnum())


def is_sensitive_key(key: Any) -> bool:
    normalized = normalize_key(key)
    if normalized in SENSITIVE_KEYS:
        return True
    # Catch common variations without broadly excluding harmless "metadata" keys.
    return (
        normalized.startswith("querydata")
        or normalized.endswith("dataview")
        or normalized.endswith("datatransforms")
        or normalized.endswith("records")
        or normalized.endswith("record")
        or normalized.endswith("literals")
        or normalized.endswith("filtervalues")
    )


def decode_structural_string(value: Any, parent_key: str | None) -> tuple[Any, bool, bool]:
    """Decode only JSON objects/lists under allowlisted structural property names."""
    if not isinstance(value, str) or parent_key not in ENCODED_STRUCTURAL_KEYS:
        return value, False, False
    candidate = value.strip()
    if len(candidate) > MAX_EMBEDDED_JSON_CHARS or not candidate.startswith(("{", "[")):
        return value, False, False
    try:
        parsed = json.loads(candidate)
    except (json.JSONDecodeError, RecursionError):
        return value, True, False
    if isinstance(parsed, (dict, list)):
        return parsed, True, True
    return value, True, False


def _array_bucket(length: int) -> str:
    if length == 0:
        return "0"
    if length == 1:
        return "1"
    if length <= 5:
        return "2-5"
    if length <= 20:
        return "6-20"
    if length <= 100:
        return "21-100"
    return "101+"


def inspect_container(container: Any, visual_index: int) -> dict[str, Any]:
    stack: list[tuple[Any, int, str | None]] = [(container, 0, "visualcontainers")]
    counts: Counter[str] = Counter()
    family_counts: Counter[str] = Counter()
    key_frequency: Counter[str] = Counter()
    array_buckets: Counter[str] = Counter()
    skipped_types: Counter[str] = Counter()
    visited = 0
    maximum_depth = 0
    truncated = False

    while stack:
        if visited >= MAX_NODES_PER_VISUAL:
            truncated = True
            break
        current, depth, parent_key = stack.pop()
        current, was_json_candidate, parsed_json = decode_structural_string(current, parent_key)
        if was_json_candidate:
            counts["json_string_candidates"] += 1
            counts["json_strings_parsed"] += int(parsed_json)
            counts["json_strings_unparsed"] += int(not parsed_json)
        visited += 1
        maximum_depth = max(maximum_depth, depth)

        if isinstance(current, dict):
            counts["objects"] += 1
            counts["object_properties_total"] += len(current)
            if depth >= MAX_DEPTH:
                continue
            for raw_key, child in current.items():
                key = normalize_key(raw_key)
                if is_sensitive_key(key):
                    counts["sensitive_branches_skipped"] += 1
                    skipped_types[type(child).__name__] += 1
                    continue
                family_matched = False
                for family, names in KEY_FAMILIES.items():
                    if key in names:
                        family_counts[family] += 1
                        family_matched = True
                if not family_matched:
                    counts["unrecognized_properties_count"] += 1
                # Do not output raw keys. Frequency is accumulated only for safe, fixed families.
                if key in {item for names in KEY_FAMILIES.values() for item in names}:
                    key_frequency[key] += 1
                if isinstance(child, (dict, list, str)):
                    stack.append((child, depth + 1, key))
                elif child is None:
                    counts["nulls"] += 1
                elif isinstance(child, bool):
                    counts["booleans"] += 1
                elif isinstance(child, (int, float)):
                    counts["numbers"] += 1
        elif isinstance(current, list):
            counts["arrays"] += 1
            if depth >= MAX_DEPTH:
                continue
            counts["array_items_total_capped"] += min(len(current), MAX_LIST_ITEMS)
            array_buckets[_array_bucket(len(current))] += 1
            if len(current) > MAX_LIST_ITEMS:
                counts["arrays_capped"] += 1
            for child in reversed(current[:MAX_LIST_ITEMS]):
                if isinstance(child, (dict, list, str)):
                    stack.append((child, depth + 1, parent_key))
                elif child is None:
                    counts["nulls"] += 1
                elif isinstance(child, bool):
                    counts["booleans"] += 1
                elif isinstance(child, (int, float)):
                    counts["numbers"] += 1
        elif isinstance(current, str):
            counts["opaque_strings"] += 1
        elif current is None:
            counts["nulls"] += 1
        elif isinstance(current, bool):
            counts["booleans"] += 1
        elif isinstance(current, (int, float)):
            counts["numbers"] += 1

    # Expose only stable, predefined structural categories, never source property names.
    safe_family_counts = {key: family_counts[key] for key in sorted(KEY_FAMILIES) if family_counts[key]}
    return {
        "visual_index": visual_index,
        "container_root_type": type(container).__name__,
        "nodes_inspected": visited,
        "maximum_depth_reached": maximum_depth,
        "node_limit_reached": truncated,
        "object_count": counts["objects"],
        "array_count": counts["arrays"],
        "opaque_string_count": counts["opaque_strings"],
        "json_string_candidate_count": counts["json_string_candidates"],
        "json_strings_parsed_count": counts["json_strings_parsed"],
        "json_strings_unparsed_count": counts["json_strings_unparsed"],
        "number_count": counts["numbers"],
        "boolean_count": counts["booleans"],
        "null_count": counts["nulls"],
        "unrecognized_properties_count": counts["unrecognized_properties_count"],
        "safe_structural_family_counts": safe_family_counts,
        "array_length_buckets": {key: array_buckets[key] for key in ("0", "1", "2-5", "6-20", "21-100", "101+") if array_buckets[key]},
        "sensitive_branches_skipped": counts["sensitive_branches_skipped"],
        "sensitive_child_type_counts": {key: skipped_types[key] for key in sorted(skipped_types)},
        "array_items_total_capped": counts["array_items_total_capped"],
        "arrays_capped": counts["arrays_capped"],
    }


def _decode_path_value(value: Any, key: str) -> Any:
    decoded, _, _ = decode_structural_string(value, normalize_key(key))
    return decoded


def visual_container_lists(payload: Any) -> list[list[Any]]:
    """Locate supported page/section containers without exposing their contents."""
    if not isinstance(payload, dict):
        return []
    exploration = payload.get("exploration")
    exploration = _decode_path_value(exploration, "exploration")
    if not isinstance(exploration, dict):
        return []

    content = _decode_path_value(exploration.get("explorationContent"), "explorationContent")
    if isinstance(content, dict):
        document = _decode_path_value(content.get("explorationDocument"), "explorationDocument")
        if isinstance(document, dict):
            pages = _decode_path_value(document.get("pages"), "pages")
            if isinstance(pages, list):
                found = []
                for page in pages[:20]:
                    if isinstance(page, dict):
                        visuals = _decode_path_value(page.get("visualContainers"), "visualContainers")
                        if isinstance(visuals, list):
                            found.append(visuals[:MAX_VISUALS])
                if found:
                    return found

    sections = _decode_path_value(exploration.get("sections"), "sections")
    if isinstance(sections, list):
        found = []
        for section in sections[:20]:
            if isinstance(section, dict):
                visuals = _decode_path_value(section.get("visualContainers"), "visualContainers")
                if isinstance(visuals, list):
                    found.append(visuals[:MAX_VISUALS])
        return found
    return []


def summarize(payload: Any) -> dict[str, Any]:
    visual_output: list[dict[str, Any]] = []
    for visual_list in visual_container_lists(payload):
        for container in visual_list:
            if len(visual_output) >= MAX_VISUALS:
                break
            visual_output.append(inspect_container(container, len(visual_output)))
        if len(visual_output) >= MAX_VISUALS:
            break
    total_keys = Counter()
    for item in visual_output:
        total_keys.update(item["safe_structural_family_counts"])
    return {
        "hierarchy_inspection": True,
        "visual_count_inspected": len(visual_output),
        "visuals": visual_output,
        "safe_structural_family_totals": {key: total_keys[key] for key in sorted(total_keys)},
        "inspection_limits": {
            "max_visuals": MAX_VISUALS,
            "max_nodes_per_visual": MAX_NODES_PER_VISUAL,
            "max_depth": MAX_DEPTH,
            "max_list_items": MAX_LIST_ITEMS,
            "max_response_bytes": MAX_RESPONSE_BYTES,
        },
        "raw_property_names_emitted": False,
        "unknown_identifiers_emitted": False,
        "scalar_values_emitted": False,
        "filter_or_literal_values_emitted": False,
        "row_data_read": False,
        "querydata_called": False,
        "records_read": 0,
        "database_access": False,
        "neon_access": False,
        "writes_performed": False,
        "candidates_created": False,
        "publishing_enabled": False,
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
        "User-Agent": "SINE-MG-Hierarchy-Audit/1.0",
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
            if not allowed_url(str(response.request.url), target):
                raise ValueError("URL fora da allowlist exata")
            if response.status_code != 200:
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
        "request_method": "GET",
        "http_status": 200,
        "body_bytes_processed": len(body),
        **summarize(payload),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspeciona somente a hierarquia de metadados dos visuais públicos SINE-MG.")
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
        # Never print remote exception text, URLs, headers, or response fragments.
        print(json.dumps({
            "error_type": type(exc).__name__,
            "error": "inspeção interrompida; nenhum conteúdo de vaga foi consultado",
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
