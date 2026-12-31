from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "data" / "sine_mg_schema_targets.json"

MAX_RESPONSE_BYTES = 1_048_576
MAX_VISUALS = 30
MAX_NODES = 12_000
MAX_DEPTH = 18
MAX_ITEMS_PER_LIST = 500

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

FIELD_BY_NORMALIZED = {}
ENTITY_BY_NORMALIZED = {}
ALIAS_BY_NORMALIZED = {}


def normalize(value: Any) -> str:
    raw = unicodedata.normalize("NFKD", str(value))
    raw = "".join(char for char in raw if not unicodedata.combining(char))
    return "".join(char.lower() for char in raw if char.isalnum())


FIELD_BY_NORMALIZED = {normalize(item): item for item in KNOWN_FIELDS}
ENTITY_BY_NORMALIZED = {normalize(item): item for item in KNOWN_ENTITIES}
ALIAS_BY_NORMALIZED = {normalize(item): item for item in KNOWN_ALIASES}

SENSITIVE_KEYS = {
    "literal",
    "values",
    "selectedvalues",
    "filtervalue",
    "filtervalues",
    "rows",
    "row",
    "data",
    "dataview",
    "datavalue",
    "datavalues",
    "datatransforms",
    "querydata",
    "queryresult",
    "queryresults",
    "cacheddata",
    "records",
    "record",
    "samples",
    "sampledata",
    "rawdata",
    "resultset",
    "credential",
    "datasourcecredentials",
    "token",
    "authorization",
    "headers",
    "cookie",
}
FILTER_KEYS = {"filter", "filters", "visualfilters", "filterconfig", "filterconfiguration"}


def decode_json(value: Any) -> Any:
    """Decode only embedded JSON objects/lists; never emit their scalar contents."""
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


def allowed_url(url: str, target: dict[str, Any]) -> bool:
    """Accept only the exact public metadata endpoint and read-only query."""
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


def _bounded_nodes(value: Any, *, max_nodes: int = MAX_NODES):
    stack = [(value, 0)]
    visited = 0
    while stack and visited < max_nodes:
        current, depth = stack.pop()
        current = decode_json(current)
        visited += 1
        yield current, depth
        if depth >= MAX_DEPTH:
            continue
        if isinstance(current, dict):
            for key, child in reversed(list(current.items())):
                if normalize(key) in SENSITIVE_KEYS:
                    continue
                if isinstance(child, (dict, list, str)):
                    stack.append((child, depth + 1))
        elif isinstance(current, list):
            for child in reversed(current[:MAX_ITEMS_PER_LIST]):
                if isinstance(child, (dict, list, str)):
                    stack.append((child, depth + 1))


def _find_source_ref(node: Any) -> tuple[str | None, str | None]:
    """Return only allowlisted Entity/Source values from a local expression."""
    for current, _ in _bounded_nodes(node, max_nodes=250):
        if not isinstance(current, dict):
            continue
        source = next(
            (value for key, value in current.items() if normalize(key) == "sourceref"),
            None,
        )
        if isinstance(source, dict):
            entity_raw = next(
                (value for key, value in source.items() if normalize(key) == "entity"),
                None,
            )
            alias_raw = next(
                (value for key, value in source.items() if normalize(key) in {"source", "alias"}),
                None,
            )
            entity = ENTITY_BY_NORMALIZED.get(normalize(entity_raw)) if isinstance(entity_raw, str) else None
            alias = ALIAS_BY_NORMALIZED.get(normalize(alias_raw)) if isinstance(alias_raw, str) else None
            return entity, alias
    return None, None


def _alias_map_from_prototype(prototype: Any) -> dict[str, str]:
    prototype = decode_json(prototype)
    if not isinstance(prototype, dict):
        return {}
    from_items = prototype.get("From", prototype.get("from"))
    mapping: dict[str, str] = {}
    if isinstance(from_items, list):
        for item in from_items[:100]:
            item = decode_json(item)
            if not isinstance(item, dict):
                continue
            alias_raw = item.get("Name")
            entity_raw = item.get("Entity")
            alias = ALIAS_BY_NORMALIZED.get(normalize(alias_raw)) if isinstance(alias_raw, str) else None
            entity = ENTITY_BY_NORMALIZED.get(normalize(entity_raw)) if isinstance(entity_raw, str) else None
            if alias and entity:
                mapping[alias] = entity
    return mapping


def _field_reference(node: Any, alias_map: dict[str, str] | None = None) -> dict[str, str] | None:
    """Extract one known semantic field and its known table, if structurally present."""
    alias_map = alias_map or {}
    for current, _ in _bounded_nodes(node, max_nodes=500):
        if not isinstance(current, dict):
            continue
        property_raw = next(
            (value for key, value in current.items() if normalize(key) == "property"),
            None,
        )
        if not isinstance(property_raw, str):
            continue
        field = FIELD_BY_NORMALIZED.get(normalize(property_raw))
        if not field:
            continue
        # SourceRef and Property are commonly sibling members of the same
        # Column/Measure expression, so inspect the whole supplied field node.
        entity, alias = _find_source_ref(node)
        if not entity and alias:
            entity = alias_map.get(alias)
        if not entity and not alias:
            continue
        result = {"field": field}
        if entity:
            result["entity"] = entity
        return result
    return None


def _known_query_ref(value: Any) -> dict[str, str] | None:
    """Recognize exact allowlisted queryRef spellings without echoing raw identifiers."""
    if not isinstance(value, str):
        return None
    candidate = normalize(value)
    for entity in KNOWN_ENTITIES:
        for field in KNOWN_FIELDS:
            if candidate == normalize(f"{entity}.{field}"):
                return {"field": field, "entity": entity}
    for field in KNOWN_FIELDS:
        if candidate == normalize(field):
            return {"field": field}
    return None


def _unique_refs(refs: list[dict[str, str]]) -> list[dict[str, str]]:
    # If a field appears both as a plain queryRef and with a known Entity,
    # retain the entity-qualified reference and discard the weaker duplicate.
    materialized = [ref for ref in refs if ref.get("field")]
    fields_with_entity = {
        ref["field"] for ref in materialized if ref.get("entity")
    }
    unique = {}
    for ref in materialized:
        if not ref.get("entity") and ref["field"] in fields_with_entity:
            continue
        key = (ref["field"], ref.get("entity", ""))
        unique[key] = ref
    return [unique[key] for key in sorted(unique)][:100]


def _refs_from_projection(projection: Any, alias_map: dict[str, str]) -> list[dict[str, str]]:
    projection = decode_json(projection)
    if not isinstance(projection, dict):
        return []
    refs: list[dict[str, str]] = []
    field_node = projection.get("field", projection)
    found = _field_reference(field_node, alias_map)
    if found:
        refs.append(found)
    for key in ("queryRef", "nativeQueryRef"):
        candidate = _known_query_ref(projection.get(key))
        if candidate:
            refs.append(candidate)
    return refs


def _prototype_summary(prototype: Any) -> tuple[list[dict[str, str]], dict[str, str]]:
    prototype = decode_json(prototype)
    if not isinstance(prototype, dict):
        return [], {}
    aliases = _alias_map_from_prototype(prototype)
    selects = prototype.get("Select", prototype.get("select"))
    refs: list[dict[str, str]] = []
    if isinstance(selects, list):
        for item in selects[:200]:
            refs.extend(_refs_from_projection(item, aliases))
    return _unique_refs(refs), aliases


def _query_state_summary(query: Any) -> list[dict[str, str]]:
    query = decode_json(query)
    if not isinstance(query, dict):
        return []
    state = decode_json(query.get("queryState"))
    refs: list[dict[str, str]] = []
    if isinstance(state, dict):
        for role_data in list(state.values())[:80]:
            role_data = decode_json(role_data)
            projections = role_data.get("projections") if isinstance(role_data, dict) else None
            if isinstance(projections, list):
                for projection in projections[:200]:
                    refs.extend(_refs_from_projection(projection, {}))
    return _unique_refs(refs)


def _single_visual_projection_summary(single_visual: Any) -> list[dict[str, str]]:
    single_visual = decode_json(single_visual)
    if not isinstance(single_visual, dict):
        return []
    projections = decode_json(single_visual.get("projections"))
    refs: list[dict[str, str]] = []
    if isinstance(projections, dict):
        for role_data in list(projections.values())[:80]:
            role_data = decode_json(role_data)
            if isinstance(role_data, list):
                for projection in role_data[:200]:
                    refs.extend(_refs_from_projection(projection, {}))
    return _unique_refs(refs)


def _collect_filter_branches(node: Any, *, limit: int = 40) -> list[Any]:
    """Find only explicitly named filter branches; sensitive child branches are skipped."""
    found: list[Any] = []
    stack = [(node, 0)]
    visited = 0
    while stack and visited < 2500 and len(found) < limit:
        current, depth = stack.pop()
        current = decode_json(current)
        visited += 1
        if depth > 12:
            continue
        if isinstance(current, dict):
            for key, child in current.items():
                key_norm = normalize(key)
                if key_norm in FILTER_KEYS:
                    found.append(decode_json(child))
                    if len(found) >= limit:
                        break
                if key_norm in SENSITIVE_KEYS:
                    continue
                if isinstance(child, (dict, list, str)):
                    stack.append((child, depth + 1))
        elif isinstance(current, list):
            for child in current[:200]:
                if isinstance(child, (dict, list, str)):
                    stack.append((child, depth + 1))
    return found


def _filter_references(filter_branch: Any, alias_map: dict[str, str]) -> list[dict[str, str]]:
    refs: list[dict[str, str]] = []
    for current, _ in _bounded_nodes(filter_branch, max_nodes=2000):
        if isinstance(current, dict):
            found = _field_reference(current, alias_map)
            if found:
                refs.append(found)
    return _unique_refs(refs)


def _extract_visual_parts(container: Any) -> tuple[list[Any], list[Any], list[Any]]:
    """Return visual definitions, prototype queries, and filter branches only."""
    container = decode_json(container)
    if not isinstance(container, dict):
        return [], [], []
    content = decode_json(container.get("content"))
    config = decode_json(container.get("config"))
    visual = decode_json(content.get("visual")) if isinstance(content, dict) else None
    if not isinstance(visual, dict):
        visual = decode_json(container.get("visual"))
    if not isinstance(visual, dict):
        visual = {}
    single_visual = decode_json(config.get("singleVisual")) if isinstance(config, dict) else None
    if not isinstance(single_visual, dict):
        single_visual = decode_json(visual.get("singleVisual"))
    if not isinstance(single_visual, dict):
        single_visual = {}

    queries = []
    if "query" in visual:
        queries.append(decode_json(visual.get("query")))
    if "query" in container:
        queries.append(decode_json(container.get("query")))
    prototypes = []
    if "prototypeQuery" in single_visual:
        prototypes.append(decode_json(single_visual.get("prototypeQuery")))
    if "prototypeQuery" in visual:
        prototypes.append(decode_json(visual.get("prototypeQuery")))

    # Some metadata variants keep prototypeQuery beneath visual config.
    if isinstance(config, dict) and "prototypeQuery" in config:
        prototypes.append(decode_json(config.get("prototypeQuery")))

    filter_branches = []
    for root in (container, content, config, visual, single_visual):
        if root is not None:
            filter_branches.extend(_collect_filter_branches(root))
    return queries, prototypes, filter_branches


def _visual_lists(payload: Any) -> list[list[Any]]:
    payload = decode_json(payload)
    if not isinstance(payload, dict):
        return []
    exploration = decode_json(payload.get("exploration"))
    if not isinstance(exploration, dict):
        return []

    # Prefer the report document path when present.
    content = decode_json(exploration.get("explorationContent"))
    if isinstance(content, dict):
        document = decode_json(content.get("explorationDocument"))
        if isinstance(document, dict):
            pages = decode_json(document.get("pages"))
            if isinstance(pages, list):
                lists = []
                for page in pages[:20]:
                    page = decode_json(page)
                    if isinstance(page, dict):
                        visuals = decode_json(page.get("visualContainers"))
                        if isinstance(visuals, list):
                            lists.append(visuals[:MAX_VISUALS])
                if lists:
                    return lists

    sections = decode_json(exploration.get("sections"))
    if isinstance(sections, list):
        lists = []
        for section in sections[:20]:
            section = decode_json(section)
            if isinstance(section, dict):
                visuals = decode_json(section.get("visualContainers"))
                if isinstance(visuals, list):
                    lists.append(visuals[:MAX_VISUALS])
        return lists
    return []


def _model_references(payload: Any) -> list[dict[str, str]]:
    payload = decode_json(payload)
    if not isinstance(payload, dict):
        return []
    roots = [payload.get("models")]
    exploration = decode_json(payload.get("exploration"))
    if isinstance(exploration, dict):
        report = decode_json(exploration.get("report"))
        if isinstance(report, dict):
            roots.append(report.get("model"))
    refs: list[dict[str, str]] = []
    for root in roots:
        root = decode_json(root)
        if root is None:
            continue
        for current, _ in _bounded_nodes(root, max_nodes=3000):
            if isinstance(current, dict):
                found = _field_reference(current, {})
                if found:
                    refs.append(found)
    return _unique_refs(refs)


def _match_status(ref: dict[str, str], model_refs: list[dict[str, str]]) -> str:
    if ref in model_refs:
        return "exact_field_and_entity_match"
    if any(item.get("field") == ref.get("field") for item in model_refs):
        return "field_match_entity_not_confirmed"
    if ref.get("entity") and any(item.get("entity") == ref.get("entity") for item in model_refs):
        return "entity_match_field_not_confirmed"
    return "not_found_in_exposed_model_metadata"


def summarize(payload: Any) -> dict[str, Any]:
    model_refs = _model_references(payload)
    visual_output: list[dict[str, Any]] = []
    for visual_list in _visual_lists(payload):
        for container in visual_list:
            if len(visual_output) >= MAX_VISUALS:
                break
            queries, prototypes, filter_branches = _extract_visual_parts(container)

            projection_refs: list[dict[str, str]] = []
            for query in queries:
                projection_refs.extend(_query_state_summary(query))
            prototype_refs: list[dict[str, str]] = []
            alias_map: dict[str, str] = {}
            for prototype in prototypes:
                refs, aliases = _prototype_summary(prototype)
                prototype_refs.extend(refs)
                alias_map.update(aliases)

            # Re-run filters with aliases discovered in the same visual's old query form.
            filter_refs: list[dict[str, str]] = []
            for branch in filter_branches:
                filter_refs.extend(_filter_references(branch, alias_map))

            projection_refs = _unique_refs(projection_refs + prototype_refs)
            filter_refs = _unique_refs(filter_refs)
            projection_keys = {(item["field"], item.get("entity", "")) for item in projection_refs}
            overlap = [
                item for item in filter_refs
                if (item["field"], item.get("entity", "")) in projection_keys
                or any(projected["field"] == item["field"] for projected in projection_refs)
            ]

            visual_output.append({
                "visual_index": len(visual_output),
                "visual_type_present": bool(_visual_type_present(container)),
                "projection_reference_count": len(projection_refs),
                "projection_references": projection_refs,
                "filter_reference_count": len(filter_refs),
                "filter_references": filter_refs,
                "filter_to_projection_overlap": _unique_refs(overlap),
                "filter_model_matches": [
                    {"field": item["field"], "match_status": _match_status(item, model_refs)}
                    for item in filter_refs
                ],
            })
        if len(visual_output) >= MAX_VISUALS:
            break

    return {
        "visual_reference_inspection": True,
        "visual_count_inspected": len(visual_output),
        "visuals_with_projection_references": sum(
            1 for item in visual_output if item["projection_reference_count"]
        ),
        "visuals_with_filter_references": sum(
            1 for item in visual_output if item["filter_reference_count"]
        ),
        "visuals": visual_output,
        "model_reference_count": len(model_refs),
        "model_reference_fields": sorted({item["field"] for item in model_refs}),
        "model_reference_entities": sorted({item["entity"] for item in model_refs if item.get("entity")}),
        "model_reference_matching_policy": (
            "only allowlisted field/entity names are emitted; missing matches do not prove absence from the model"
        ),
        "unknown_identifiers_emitted": False,
        "arbitrary_dictionary_keys_emitted": False,
        "literal_or_filter_values_emitted": False,
        "arbitrary_scalar_values_emitted": False,
        "row_data_read": False,
        "querydata_called": False,
        "records_read": 0,
        "database_access": False,
        "neon_access": False,
        "writes_performed": False,
        "candidates_created": False,
        "publishing_enabled": False,
    }


def _visual_type_present(container: Any) -> bool:
    container = decode_json(container)
    if not isinstance(container, dict):
        return False
    content = decode_json(container.get("content"))
    visual = decode_json(content.get("visual")) if isinstance(content, dict) else None
    if not isinstance(visual, dict):
        visual = decode_json(container.get("visual"))
    config = decode_json(container.get("config"))
    single = decode_json(config.get("singleVisual")) if isinstance(config, dict) else None
    return (
        isinstance(visual, dict) and isinstance(visual.get("visualType"), str)
    ) or (
        isinstance(single, dict) and isinstance(single.get("visualType"), str)
    )


async def run(target: dict[str, Any]) -> dict[str, Any]:
    url = target["models_endpoint"] + "?preferReadOnlySession=true"
    if not allowed_url(url, target):
        raise ValueError("endpoint fora da allowlist exata")
    headers = {
        "User-Agent": "SINE-MG-Visual-Reference-Audit/1.0",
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
    parser = argparse.ArgumentParser(
        description="Inspeciona referências estruturais dos visuais SINE-MG sem consultar registros."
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
        # Keep errors generic: exception text might contain remote data or a URL.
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
