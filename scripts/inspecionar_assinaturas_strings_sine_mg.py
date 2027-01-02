from __future__ import annotations
import argparse, asyncio, json, os, re, sys
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
import httpx

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "data" / "sine_mg_schema_targets.json"
MAX_BYTES, MAX_VISUALS, MAX_NODES, MAX_DEPTH = 1_048_576, 30, 2000, 12
MAX_ITEMS, MAX_STRINGS, MAX_STRING_CHARS = 200, 64, 1_048_576

STRUCTURAL = {
    "content", "config", "explorationcontent", "explorationdocument",
    "query", "querystate", "prototypequery", "singlevisual", "visual",
    "sections", "pages", "visualcontainers", "models", "report",
    "model", "layout", "layouts", "exploration",
}
PATH_KEYS = {"exploration", "explorationcontent", "explorationdocument", "pages", "visualcontainers", "sections"}
SENSITIVE = {
    "data", "rows", "row", "records", "record", "dataview", "datavalue",
    "datavalues", "datatransforms", "querydata", "queryresult", "queryresults",
    "resultset", "cacheddata", "sampledata", "rawdata", "literal", "literals",
    "values", "value", "selectedvalues", "filtervalue", "filtervalues",
    "filter", "filters", "visualfilters", "where", "condition", "token",
    "authorization", "headers", "cookie", "credentials", "datasourcecredentials",
    "queryparameters",
}
ROLES = {
    "content": "content", "config": "configuration",
    "explorationcontent": "page_structure", "explorationdocument": "page_structure",
    "query": "query_structure", "querystate": "query_structure",
    "prototypequery": "query_structure", "singlevisual": "visual_structure",
    "visual": "visual_structure", "sections": "page_structure", "pages": "page_structure",
    "visualcontainers": "visual_structure", "models": "model_structure",
    "report": "model_structure", "model": "model_structure",
    "layout": "configuration", "layouts": "configuration", "exploration": "page_structure",
}
SIGS = (
    "json_object_prefix", "json_array_prefix", "json_string_prefix", "escaped_json_prefix",
    "base64_standard_candidate", "base64_url_candidate", "hex_candidate",
    "percent_encoded_candidate", "gzip_signature", "zlib_signature", "utf16_like",
    "url_like", "xml_or_html_like", "mostly_printable_text", "empty_or_whitespace",
)
BUCKETS = ("0", "1-32", "33-256", "257-4096", "4097-65536", "65537+")

def norm(x: Any) -> str:
    return "".join(c.lower() for c in str(x) if c.isalnum())

def is_sensitive(k: Any) -> bool:
    k = norm(k)
    return k in SENSITIVE or any(p in k for p in (
        "filter", "literal", "record", "querydata", "dataview",
        "datatransform", "selectedvalue", "credential", "authorization"
    ))

def decode_outer(v: Any, key: str) -> Any:
    if not isinstance(v, str) or norm(key) not in PATH_KEYS:
        return v
    s = v.strip()
    if len(s) > MAX_BYTES or not s.startswith(("{", "[")):
        return v
    try:
        parsed = json.loads(s)
        return parsed if isinstance(parsed, (dict, list)) else v
    except (json.JSONDecodeError, RecursionError):
        return v

def locate(payload: Any) -> list[list[Any]]:
    if not isinstance(payload, dict):
        return []
    exp = decode_outer(payload.get("exploration"), "exploration")
    if not isinstance(exp, dict):
        return []
    content = decode_outer(exp.get("explorationContent"), "explorationContent")
    if isinstance(content, dict):
        doc = decode_outer(content.get("explorationDocument"), "explorationDocument")
        if isinstance(doc, dict):
            pages = decode_outer(doc.get("pages"), "pages")
            if isinstance(pages, list):
                out = []
                for page in pages[:20]:
                    if isinstance(page, dict):
                        vs = decode_outer(page.get("visualContainers"), "visualContainers")
                        if isinstance(vs, list):
                            out.append(vs[:MAX_VISUALS])
                if out:
                    return out
    sections = decode_outer(exp.get("sections"), "sections")
    if isinstance(sections, list):
        out = []
        for sec in sections[:20]:
            if isinstance(sec, dict):
                vs = decode_outer(sec.get("visualContainers"), "visualContainers")
                if isinstance(vs, list):
                    out.append(vs[:MAX_VISUALS])
        return out
    return []

def bucket(n: int) -> str:
    if n == 0: return "0"
    if n <= 32: return "1-32"
    if n <= 256: return "33-256"
    if n <= 4096: return "257-4096"
    if n <= 65536: return "4097-65536"
    return "65537+"

def classify(s: str):
    sig, chars, modulo = Counter(), Counter(), Counter()
    x = s[:MAX_STRING_CHARS]
    t = x.strip()
    if not t:
        sig["empty_or_whitespace"] += 1
        chars["whitespace"] += len(x)
    else:
        if t.startswith("{"): sig["json_object_prefix"] += 1
        if t.startswith("["): sig["json_array_prefix"] += 1
        if t.startswith('"'): sig["json_string_prefix"] += 1
        if t.startswith(('{\\', '[\\', '\\"{', '\\"[')): sig["escaped_json_prefix"] += 1
        if len(t) >= 16 and len(t) % 4 == 0 and re.fullmatch(r"[A-Za-z0-9+/]+={0,2}", t):
            sig["base64_standard_candidate"] += 1
        if len(t) >= 16 and len(t) % 4 == 0 and re.fullmatch(r"[A-Za-z0-9_-]+={0,2}", t):
            sig["base64_url_candidate"] += 1
        if len(t) >= 32 and len(t) % 2 == 0 and re.fullmatch(r"[0-9A-Fa-f]+", t):
            sig["hex_candidate"] += 1
        pct = len(re.findall(r"%[0-9A-Fa-f]{2}", t))
        if pct >= 2 and pct / max(len(t), 1) >= .05:
            sig["percent_encoded_candidate"] += 1
        raw = x.encode("utf-8", errors="ignore")
        if raw[:2] == b"\\x1f\\x8b": sig["gzip_signature"] += 1
        if len(raw) >= 2 and raw[0] == 0x78 and raw[1] in (1, 0x5e, 0x9c, 0xda):
            sig["zlib_signature"] += 1
        if x and x.count("\\x00") / len(x) >= .15: sig["utf16_like"] += 1
        if re.match(r"(?i)^https?://", t): sig["url_like"] += 1
        if re.match(r"(?is)^(<\\?xml\\b|<!doctype\\s+html\\b|<[a-z][a-z0-9:_-]*(?:\\s|>))", t):
            sig["xml_or_html_like"] += 1
        printable = 0
        for c in x:
            code = ord(c)
            if c.isalpha(): chars["letters"] += 1
            elif c.isdigit(): chars["digits"] += 1
            elif c.isspace(): chars["whitespace"] += 1
            elif code < 32 or code == 127: chars["control"] += 1
            elif code > 126: chars["non_ascii"] += 1
            else: chars["punctuation_or_symbol"] += 1
            printable += int(c.isprintable() or c.isspace())
        if x and printable / len(x) >= .95: sig["mostly_printable_text"] += 1
    modulo[str(len(x) % 4)] += 1
    return sig, chars, modulo

def inspect(container: Any, idx: int) -> dict[str, Any]:
    stack, visited, depth_max = [(container, 0, None)], 0, 0
    strings, skipped, node_cap, string_cap = 0, 0, False, False
    roles, lengths, sigs, chars, mods = Counter(), Counter(), Counter(), Counter(), Counter()
    while stack:
        if visited >= MAX_NODES:
            node_cap = True
            break
        node, depth, parent = stack.pop()
        visited += 1
        depth_max = max(depth_max, depth)
        if isinstance(node, dict):
            if depth >= MAX_DEPTH: continue
            for raw_key, val in node.items():
                k = norm(raw_key)
                if is_sensitive(k):
                    skipped += 1
                    continue
                if isinstance(val, (dict, list)):
                    stack.append((val, depth + 1, k))
                elif isinstance(val, str) and k in STRUCTURAL:
                    if strings >= MAX_STRINGS:
                        string_cap = True
                        continue
                    strings += 1
                    roles[ROLES.get(k, "other_structural")] += 1
                    lengths[bucket(len(val))] += 1
                    a, b, c = classify(val)
                    sigs.update(a); chars.update(b); mods.update(c)
        elif isinstance(node, list) and depth < MAX_DEPTH:
            for val in reversed(node[:MAX_ITEMS]):
                if isinstance(val, (dict, list)):
                    stack.append((val, depth + 1, parent))
                elif isinstance(val, str) and parent in STRUCTURAL:
                    if strings >= MAX_STRINGS:
                        string_cap = True
                        continue
                    strings += 1
                    roles[ROLES.get(parent, "other_structural")] += 1
                    lengths[bucket(len(val))] += 1
                    a, b, c = classify(val)
                    sigs.update(a); chars.update(b); mods.update(c)
    return {
        "visual_index": idx, "nodes_inspected": visited,
        "maximum_depth_reached": depth_max, "node_limit_reached": node_cap,
        "structural_strings_inspected": strings, "string_limit_reached": string_cap,
        "structural_string_role_counts": dict(sorted(roles.items())),
        "string_length_buckets": {k: lengths[k] for k in BUCKETS if lengths[k]},
        "format_signature_counts": {k: sigs[k] for k in SIGS if sigs[k]},
        "character_class_counts": {k: chars[k] for k in (
            "letters", "digits", "whitespace", "punctuation_or_symbol", "non_ascii", "control"
        ) if chars[k]},
        "length_modulo_4_counts": {k: mods[k] for k in ("0", "1", "2", "3") if mods[k]},
        "sensitive_branches_skipped": skipped,
    }

def summarize(payload: Any) -> dict[str, Any]:
    visuals = []
    for group in locate(payload):
        for c in group:
            if len(visuals) >= MAX_VISUALS: break
            visuals.append(inspect(c, len(visuals)))
        if len(visuals) >= MAX_VISUALS: break
    sigs, roles, lengths = Counter(), Counter(), Counter()
    for v in visuals:
        sigs.update(v["format_signature_counts"])
        roles.update(v["structural_string_role_counts"])
        lengths.update(v["string_length_buckets"])
    return {
        "opaque_string_signature_inspection": True,
        "visual_count_inspected": len(visuals),
        "structural_strings_inspected": sum(v["structural_strings_inspected"] for v in visuals),
        "visuals": visuals,
        "aggregate_structural_string_role_counts": dict(sorted(roles.items())),
        "aggregate_string_length_buckets": {k: lengths[k] for k in BUCKETS if lengths[k]},
        "aggregate_format_signature_counts": {k: sigs[k] for k in SIGS if sigs[k]},
        "inspection_limits": {
            "max_visuals": MAX_VISUALS, "max_nodes_per_visual": MAX_NODES,
            "max_depth": MAX_DEPTH, "max_list_items": MAX_ITEMS,
            "max_strings_per_visual": MAX_STRINGS, "max_string_chars_examined": MAX_STRING_CHARS,
            "max_response_bytes": MAX_BYTES,
        },
        "raw_strings_emitted": False, "raw_property_names_emitted": False,
        "scalar_values_emitted": False, "strings_decoded": False,
        "base64_decoded": False, "compressed_content_decompressed": False,
        "json_content_parsed_inside_visuals": False, "filter_or_literal_values_emitted": False,
        "row_data_read": False, "querydata_called": False, "records_read": 0,
        "database_access": False, "neon_access": False, "writes_performed": False,
        "candidates_created": False, "publishing_enabled": False,
    }

def allowed_url(url: str, target: dict[str, Any]) -> bool:
    try:
        p = urlsplit(url)
        return (
            p.scheme == "https" and p.hostname == target["allowed_host"]
            and p.port in (None, 443) and p.path == target["models_path"]
            and p.query == "preferReadOnlySession=true"
            and p.username is None and p.password is None and not p.fragment
        )
    except (KeyError, TypeError, ValueError):
        return False

async def run(target: dict[str, Any]) -> dict[str, Any]:
    url = target["models_endpoint"] + "?preferReadOnlySession=true"
    if not allowed_url(url, target): raise ValueError("endpoint fora da allowlist exata")
    headers = {
        "User-Agent": "SINE-MG-Opaque-String-Signature-Audit/1.0",
        "Accept": "application/json",
        "X-PowerBI-ResourceKey": target["resource_key"],
        "Referer": "https://app.powerbi.com/",
    }
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(30, connect=15), follow_redirects=False, headers=headers
    ) as client:
        async with client.stream("GET", url) as response:
            if not allowed_url(str(response.request.url), target):
                raise ValueError("URL fora da allowlist exata")
            if response.status_code != 200:
                raise RuntimeError("endpoint público de metadados não retornou HTTP 200")
            body = bytearray()
            limit = min(int(target.get("max_response_bytes", MAX_BYTES)), MAX_BYTES)
            async for chunk in response.aiter_bytes():
                if len(body) + len(chunk) > limit: raise ValueError("resposta excedeu o limite de bytes")
                body.extend(chunk)
    payload = json.loads(bytes(body).decode("utf-8-sig"))
    return {"request_limit": 1, "request_method": "GET", "http_status": 200,
            "body_bytes_processed": len(body), **summarize(payload)}

def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", required=True)
    args = parser.parse_args()
    try:
        if os.getenv("DATABASE_URL", "").strip() or os.getenv("NEON_DATABASE_URL", "").strip():
            raise ValueError("variáveis de banco devem permanecer vazias")
        if os.getenv("PUBLISHING_ENABLED", "false").strip().lower() != "false":
            raise ValueError("publicação deve permanecer desativada")
        manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
        target = manifest.get("targets", {}).get(args.target)
        if not isinstance(target, dict): raise ValueError("alvo não autorizado")
        print(json.dumps(asyncio.run(run(target)), ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:
        print(json.dumps({
            "error_type": type(exc).__name__,
            "error": "inspeção interrompida; conteúdo de strings e dados de vagas não foram exibidos",
            "querydata_called": False, "records_read": 0, "row_data_read": False,
            "database_access": False, "neon_access": False, "writes_performed": False,
            "publishing_enabled": False,
        }, ensure_ascii=False, indent=2))
        return 1

if __name__ == "__main__":
    sys.exit(main())
