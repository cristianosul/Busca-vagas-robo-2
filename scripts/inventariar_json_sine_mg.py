"""Inventário estrutural seguro do JSON modelsAndExploration do SINE-MG."""
from __future__ import annotations
import argparse, asyncio, json, sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
import httpx

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "data" / "sine_mg_structure_targets.json"
MAX_BODY = 256 * 1024
MAX_PATHS = 1200
SAFE_VALUE_KEYS = {"name", "displayname", "caption", "description", "datatype",
                   "objecttype", "type", "kind", "formatstring", "queryref",
                   "expressiontype", "mode", "cardinality", "sourcecolumn"}

def is_allowed(url: str, target: dict) -> bool:
    try:
        p = urlsplit(url)
        return (p.scheme == "https" and p.hostname == target["allowed_host"]
                and p.port in (None, 443) and p.path == target["allowed_path"]
                and p.username is None and p.password is None and not p.fragment
                and parse_qs(p.query, keep_blank_values=True) == {"preferReadOnlySession": ["true"]})
    except (ValueError, TypeError, KeyError):
        return False

def inventory(payload):
    paths, key_counts, scalar_samples, arrays = [], {}, [], []
    def walk(obj, path="$", depth=0):
        if len(paths) >= MAX_PATHS or depth > 30:
            return
        if isinstance(obj, dict):
            paths.append({"path": path[:300], "kind": "object", "key_count": len(obj),
                          "keys": [str(k)[:100] for k in list(obj.keys())[:100]]})
            for k, v in obj.items():
                ks = str(k)
                key_counts[ks] = key_counts.get(ks, 0) + 1
                child = f"{path}.{ks[:100]}"
                lk = ks.lower()
                if isinstance(v, (str, int, float, bool)) or v is None:
                    if lk in SAFE_VALUE_KEYS and v is not None and len(scalar_samples) < 500:
                        scalar_samples.append({"path": child[:300], "value": str(v)[:180]})
                    paths.append({"path": child[:300], "kind": type(v).__name__})
                else:
                    walk(v, child, depth + 1)
        elif isinstance(obj, list):
            arrays.append({"path": path[:300], "length": len(obj),
                           "item_kinds": sorted({type(x).__name__ for x in obj[:30]})})
            paths.append({"path": path[:300], "kind": "array", "length": len(obj)})
            for i, v in enumerate(obj[:1000]):
                walk(v, f"{path}[{i}]", depth + 1)
        else:
            paths.append({"path": path[:300], "kind": type(obj).__name__})
    walk(payload)
    return {
        "root_type": type(payload).__name__,
        "root_keys": list(payload.keys())[:150] if isinstance(payload, dict) else [],
        "structural_paths": paths[:MAX_PATHS],
        "repeated_key_names": sorted(key_counts.items(), key=lambda x: (-x[1], x[0]))[:250],
        "arrays": arrays[:250],
        "safe_metadata_values": scalar_samples[:500],
        "truncated": len(paths) >= MAX_PATHS
    }

async def run(target):
    url = target["endpoint"] + "?preferReadOnlySession=true"
    headers = {"User-Agent": "SINE-MG-Public-JSON-Structure-Audit/1.0",
               "Accept": "application/json",
               "X-PowerBI-ResourceKey": target["resource_key"],
               "Referer": "https://app.powerbi.com/"}
    result = {"target_id": "sine_mg_public_powerbi", "method": "GET",
              "request_limit": 1, "max_body_bytes": MAX_BODY,
              "querydata_called": False, "table_rows_read": False,
              "database_access": False, "neon_access": False,
              "writes_performed": False, "candidates_created": False,
              "publishing_enabled": False, "individual_vacancies_confirmed": False}
    try:
        async with httpx.AsyncClient(timeout=25, follow_redirects=False, headers=headers) as client:
            async with client.stream("GET", url) as response:
                result["http_status"] = response.status_code
                result["content_type"] = response.headers.get("content-type", "")[:120]
                if not is_allowed(str(response.request.url), target):
                    raise ValueError("URL efetiva fora da allowlist exata.")
                if not 200 <= response.status_code < 300:
                    raise RuntimeError(f"HTTP {response.status_code}.")
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(body) + len(chunk) > MAX_BODY:
                        raise ValueError("Corpo excedeu 256 KiB; leitura interrompida.")
                    body.extend(chunk)
                payload = json.loads(body.decode("utf-8-sig"))
                result["body_bytes_processed"] = len(body)
                result["json_parsed"] = True
                result["inventory"] = inventory(payload)
                result["interpretation"] = "Inventário de estrutura e rótulos de metadados; nenhum registro de vaga foi consultado."
    except Exception as exc:
        result["json_parsed"] = False
        result["error"] = f"{type(exc).__name__}: {str(exc)[:300]}"
    return result

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", required=True)
    args = ap.parse_args()
    data = json.loads(MANIFEST.read_text(encoding="utf-8"))
    target = data.get("targets", {}).get(args.target)
    if not isinstance(target, dict) or target.get("max_requests") != 1 or target.get("query") != {"preferReadOnlySession": "true"}:
        print(json.dumps({"error": "Alvo não autorizado."}, ensure_ascii=False)); return 2
    if not is_allowed(target["endpoint"] + "?preferReadOnlySession=true", target):
        print(json.dumps({"error": "Endpoint fora da allowlist."}, ensure_ascii=False)); return 2
    result = asyncio.run(run(target))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("json_parsed") else 1

if __name__ == "__main__":
    sys.exit(main())
