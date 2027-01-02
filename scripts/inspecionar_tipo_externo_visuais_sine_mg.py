from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Iterable
from itertools import islice
from urllib.parse import urlsplit

import httpx

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "data" / "sine_mg_schema_targets.json"
MAX_RESPONSE_BYTES = 1_048_576
MAX_VISUALS = 30
MAX_OUTER_CHILDREN = 200
MAX_STRUCTURAL_JSON_CHARS = 1_048_576
MAX_STRING_SAMPLE_CHARS = 8_192
LENGTH_BUCKETS = ("0", "1-32", "33-256", "257-4096", "4097-65536", "65537+")

# Only structural envelope fields are parsed to locate the visual container list.
# The visual container itself is never decoded, traversed recursively, or emitted.
STRUCTURAL_PATH_KEYS = {
    "exploration", "explorationcontent", "explorationdocument",
    "pages", "sections", "visualcontainers",
}


def normalize_key(value: Any) -> str:
    return "".join(ch.lower() for ch in str(value) if ch.isalnum())


def type_label(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, dict):
        return "object"
    if isinstance(value, list):
        return "array"
    if isinstance(value, str):
        return "string"
    if isinstance(value, (int, float)):
        return "number"
    return "other"


def _decode_path_value(value: Any, key: str) -> Any:
    """Decode JSON only in the known outer envelope fields needed for navigation."""
    if not isinstance(value, str) or normalize_key(key) not in STRUCTURAL_PATH_KEYS:
        return value
    candidate = value.strip()
    if len(candidate) > MAX_STRUCTURAL_JSON_CHARS or not candidate.startswith(("{", "[")):
        return value
    try:
        parsed = json.loads(candidate)
    except (json.JSONDecodeError, RecursionError):
        return value
    return parsed if isinstance(parsed, (dict, list)) else value


def visual_container_lists(payload: Any) -> list[list[Any]]:
    if not isinstance(payload, dict):
        return []
    exploration = _decode_path_value(payload.get("exploration"), "exploration")
    if not isinstance(exploration, dict):
        return []

    content = _decode_path_value(exploration.get("explorationContent"), "explorationContent")
    if isinstance(content, dict):
        document = _decode_path_value(content.get("explorationDocument"), "explorationDocument")
        if isinstance(document, dict):
            pages = _decode_path_value(document.get("pages"), "pages")
            if isinstance(pages, list):
                found: list[list[Any]] = []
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


def length_bucket(length: int) -> str:
    if length == 0:
        return "0"
    if length <= 32:
        return "1-32"
    if length <= 256:
        return "33-256"
    if length <= 4096:
        return "257-4096"
    if length <= 65536:
        return "4097-65536"
    return "65537+"


def superficial_string_signatures(value: str) -> list[str]:
    """Classify a bounded prefix only. Never parse, decode, decompress, or return it."""
    sample = value[:MAX_STRING_SAMPLE_CHARS]
    stripped = sample.lstrip()
    signatures: list[str] = []
    if not stripped:
        signatures.append("empty_or_whitespace")
    else:
        if stripped.startswith("{"):
            signatures.append("json_object_prefix")
        if stripped.startswith("["):
            signatures.append("json_array_prefix")
        if stripped.startswith('"'):
            signatures.append("quoted_string_prefix")
        if stripped.startswith(("{\\\"", "[\\\"", "\\\"{", "\\\"[")):
            signatures.append("escaped_json_prefix")
        compact = stripped
        if len(compact) >= 16 and len(compact) % 4 == 0 and re.fullmatch(r"[A-Za-z0-9+/]+={0,2}", compact):
            signatures.append("base64_standard_candidate")
        if len(compact) >= 16 and len(compact) % 4 == 0 and re.fullmatch(r"[A-Za-z0-9_-]+={0,2}", compact):
            signatures.append("base64_url_candidate")
        if len(compact) >= 32 and len(compact) % 2 == 0 and re.fullmatch(r"[0-9A-Fa-f]+", compact):
            signatures.append("hex_candidate")
        percent_count = len(re.findall(r"%[0-9A-Fa-f]{2}", compact))
        if percent_count >= 2 and percent_count / max(len(compact), 1) >= 0.05:
            signatures.append("percent_encoded_candidate")
        if re.match(r"(?i)^https?://", stripped):
            signatures.append("url_like")
        if re.match(r"(?is)^(<\?xml\b|<!doctype\s+html\b|<[a-z][a-z0-9:_-]*(?:\s|>))", stripped):
            signatures.append("xml_or_html_like")
        if sample and sample.count("\x00") / len(sample) >= 0.15:
            signatures.append("utf16_like")
        printable = sum(1 for char in sample if char.isprintable() or char.isspace())
        if sample and printable / len(sample) >= 0.95:
            signatures.append("mostly_printable_text")
    return signatures or ["unclassified"]


def _child_type_profile(values: Iterable[Any]) -> dict[str, int]:
    counts = Counter(type_label(value) for value in islice(values, MAX_OUTER_CHILDREN))
    allowed = ("array", "boolean", "null", "number", "object", "string", "other")
    return {kind: counts[kind] for kind in allowed if counts[kind]}


def inspect_root(container: Any, visual_index: int) -> dict[str, Any]:
    root_type = type_label(container)
    result: dict[str, Any] = {
        "visual_index": visual_index,
        "root_type": root_type,
        "child_count_bucket": "not_applicable",
        "child_type_counts_capped": {},
        "child_profile_truncated": False,
        "string_length_bucket": "not_applicable",
        "string_sample_truncated": False,
        "superficial_signatures": [],
    }

    if isinstance(container, str):
        result["string_length_bucket"] = length_bucket(len(container))
        result["string_sample_truncated"] = len(container) > MAX_STRING_SAMPLE_CHARS
        result["superficial_signatures"] = superficial_string_signatures(container)
    elif isinstance(container, dict):
        result["child_count_bucket"] = length_bucket(len(container))
        result["child_type_counts_capped"] = _child_type_profile(container.values())
        result["child_profile_truncated"] = len(container) > MAX_OUTER_CHILDREN
    elif isinstance(container, list):
        result["child_count_bucket"] = length_bucket(len(container))
        result["child_type_counts_capped"] = _child_type_profile(iter(container))
        result["child_profile_truncated"] = len(container) > MAX_OUTER_CHILDREN
    return result


def summarize(payload: Any) -> dict[str, Any]:
    visuals: list[dict[str, Any]] = []
    for group in visual_container_lists(payload):
        for container in group:
            if len(visuals) >= MAX_VISUALS:
                break
            visuals.append(inspect_root(container, len(visuals)))
        if len(visuals) >= MAX_VISUALS:
            break

    root_types = Counter(item["root_type"] for item in visuals)
    signatures = Counter()
    for item in visuals:
        signatures.update(item["superficial_signatures"])

    return {
        "outer_type_inspection": True,
        "visual_count_inspected": len(visuals),
        "root_type_counts": {key: root_types[key] for key in ("array", "boolean", "null", "number", "object", "string", "other") if root_types[key]},
        "superficial_signature_totals": dict(sorted(signatures.items())),
        "visuals": visuals,
        "inspection_limits": {
            "max_visuals": MAX_VISUALS,
            "max_outer_children_profiled": MAX_OUTER_CHILDREN,
            "max_string_sample_chars": MAX_STRING_SAMPLE_CHARS,
            "max_response_bytes": MAX_RESPONSE_BYTES,
        },
        "raw_strings_emitted": False,
        "raw_property_names_emitted": False,
        "scalar_values_emitted": False,
        "container_contents_decoded": False,
        "recursive_container_traversal": False,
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
        "User-Agent": "SINE-MG-Outer-Type-Audit/1.0",
        "Accept": "application/json",
        "Accept-Encoding": "identity",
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
            async for chunk in response.aiter_raw():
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
    parser = argparse.ArgumentParser(description="Inspeciona somente tipo e assinatura superficial dos contêineres visuais públicos SINE-MG.")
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
        # Do not emit exception text, URLs, headers, remote payloads, or property names.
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
