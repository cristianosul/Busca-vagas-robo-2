from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "data" / "sine_mg_schema_targets.json"
MAX_RESPONSE_BYTES = 1_048_576
MAX_UNKNOWN_PROPERTIES = 30
MAX_MODEL_ITEMS = 3

# Only these structural names may appear in the report. All other dictionary
# keys remain hidden; values are never emitted.
SAFE_STRUCTURAL_KEYS = {
    "model", "models", "exploration", "report", "sections",
    "visualcontainers", "displayname", "id", "name", "type", "kind",
    "version", "ishidden", "hidden", "storagemode", "datatype",
    "columntype", "tablename", "entityname", "columnname",
    "measurename", "fromtable", "fromcolumn", "totable", "tocolumn",
    "source", "target", "entity", "alias", "property", "field",
    "fields", "attributes", "properties", "objects", "items",
    "definitions", "definition", "modelid", "datasetid", "tables",
    "entities", "relationships", "columns", "measures", "partitions",
    "filterconfig", "filters", "slicers", "pages", "page", "visual",
    "content", "config", "binding", "bindings", "roles", "role",
    "isactive", "cardinality", "sectionsid",
}

# Never inspect values below these branches, even for structural summaries.
SENSITIVE_KEYS = {
    "rows", "data", "dataview", "datavalue", "datavalues",
    "datatransforms", "querydata", "cacheddata", "records", "samples",
    "sampledata", "values", "literal", "expression", "dax", "sql",
    "mexpression", "datasourcecredentials", "credential", "token",
    "authorization", "headers", "cookie", "url", "applicationlink",
    "query", "filter", "filtervalue", "filtervalues", "selectedvalues",
    "parameter", "parameters",
}


def norm(value: Any) -> str:
    return "".join(ch.lower() for ch in str(value) if ch.isalnum())


def value_kind(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return "other"


def string_shape(value: str) -> str:
    """Classify only the shape of a string; never return the string itself."""
    candidate = value.strip()
    if not candidate:
        return "empty_text"
    if candidate.startswith("{"):
        return "json_object_text"
    if candidate.startswith("["):
        return "json_array_text"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:[Tt ][0-9:.+Zz-]+)?", candidate):
        return "date_or_datetime_text"
    if re.fullmatch(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[1-5][0-9a-fA-F]{3}-[89abAB][0-9a-fA-F]{3}-[0-9a-fA-F]{12}", candidate):
        return "guid_text"
    if re.fullmatch(r"[-+]?(?:\d+\.?\d*|\.\d+)", candidate):
        return "numeric_text"
    if candidate.lower() in {"true", "false"}:
        return "boolean_text"
    return "plain_text"


def type_counts(values: list[Any]) -> dict[str, int]:
    return dict(sorted(Counter(value_kind(value) for value in values).items()))


def shallow_shape(value: Any) -> dict[str, Any]:
    """Describe one value without emitting values or arbitrary key names."""
    kind = value_kind(value)
    result: dict[str, Any] = {"value_type": kind}
    if isinstance(value, str):
        result["string_shape"] = string_shape(value)
    elif isinstance(value, list):
        result["item_count"] = len(value)
        result["item_types"] = type_counts(value)
    elif isinstance(value, dict):
        allowed_names: list[str] = []
        visible_children: list[Any] = []
        suppressed = 0
        for key, child in value.items():
            key_norm = norm(key)
            if key_norm in SENSITIVE_KEYS:
                suppressed += 1
                continue
            visible_children.append(child)
            if key_norm in SAFE_STRUCTURAL_KEYS:
                allowed_names.append(str(key)[:60])
        result.update({
            "child_property_count": len(visible_children),
            "child_value_types": type_counts(visible_children),
            "allowlisted_child_names": sorted(set(allowed_names))[:40],
            "unrecognized_child_name_count": max(0, len(visible_children) - len(allowed_names)),
            "suppressed_sensitive_child_count": suppressed,
        })
    return result


def profile_object(value: Any) -> dict[str, Any]:
    value = value if isinstance(value, dict) else {}
    safe_names: list[str] = []
    unknown_values: list[Any] = []
    visible_values: list[Any] = []
    suppressed = 0
    for key, child in value.items():
        key_norm = norm(key)
        if key_norm in SENSITIVE_KEYS:
            suppressed += 1
            continue
        visible_values.append(child)
        if key_norm in SAFE_STRUCTURAL_KEYS:
            safe_names.append(str(key)[:60])
        else:
            unknown_values.append(child)

    unknown_profiles = [
        {"unknown_property_index": index + 1, **shallow_shape(child)}
        for index, child in enumerate(unknown_values[:MAX_UNKNOWN_PROPERTIES])
    ]
    return {
        "container_type": "object",
        "property_count_excluding_sensitive_branches": len(visible_values),
        "allowlisted_structural_names": sorted(set(safe_names))[:60],
        "unknown_property_count": len(unknown_values),
        "unknown_property_profiles_truncated": len(unknown_values) > MAX_UNKNOWN_PROPERTIES,
        "unknown_property_profiles": unknown_profiles,
        "all_visible_child_value_types": type_counts(visible_values),
        "suppressed_sensitive_branch_count": suppressed,
    }


def inspect_models(value: Any) -> dict[str, Any]:
    if not isinstance(value, list):
        return {"container_type": value_kind(value), "model_item_count": 0, "model_profiles": []}
    profiles = []
    for index, model in enumerate(value[:MAX_MODEL_ITEMS]):
        if isinstance(model, dict):
            profiles.append({"model_index": index + 1, **profile_object(model)})
        else:
            profiles.append({"model_index": index + 1, **shallow_shape(model)})
    return {
        "container_type": "array",
        "model_item_count": len(value),
        "model_profiles_returned": len(profiles),
        "model_profiles": profiles,
    }


def branch(payload: Any, path: tuple[str, ...]) -> Any:
    current = payload
    for part in path:
        if not isinstance(current, dict):
            return None
        current = current.get(part)
    return current


def summarize(payload: Any) -> dict[str, Any]:
    models = branch(payload, ("models",))
    report = branch(payload, ("exploration", "report"))
    report_model = branch(payload, ("exploration", "report", "model"))
    sections = branch(payload, ("exploration", "sections"))
    sections_summary = {
        "container_type": value_kind(sections),
        "item_count": len(sections) if isinstance(sections, list) else 0,
        "item_types": type_counts(sections) if isinstance(sections, list) else {},
    }
    return {
        "detailed_structural_inspection": True,
        "branches": {
            "models": inspect_models(models),
            "exploration.report": profile_object(report) if isinstance(report, dict) else {"container_type": value_kind(report)},
            "exploration.report.model": profile_object(report_model),
            "exploration.sections": sections_summary,
        },
        "arbitrary_dictionary_keys_emitted": False,
        "allowlisted_structural_names_emitted": True,
        "scalar_values_emitted": False,
        "string_contents_emitted": False,
        "formula_values_emitted": False,
        "record_values_emitted": False,
        "querydata_called": False,
        "records_read": 0,
        "row_data_read": False,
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
        "User-Agent": "SINE-MG-Detailed-Structure-Audit/1.0",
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
    parser = argparse.ArgumentParser(description="Inspeciona somente a estrutura dos metadados públicos do SINE-MG.")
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
        print(json.dumps({
            "error_type": type(exc).__name__,
            "error": "inspeção interrompida sem consultar dados de vagas",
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
