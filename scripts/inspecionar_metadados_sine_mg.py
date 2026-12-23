"""Lê somente o JSON público de metadados do relatório SINE-MG.

Uma única requisição GET ao endpoint modelsAndExploration previamente autorizado.
Limite de corpo de 256 KiB; não acessa querydata, linhas de tabelas, banco ou Neon.
"""
from __future__ import annotations
import argparse, asyncio, json, sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
import httpx

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "data" / "sine_mg_metadata_targets.json"
MAX_BODY = 256 * 1024


def allowed(url: str, target: dict) -> bool:
    try:
        p = urlsplit(url)
        return (p.scheme == "https" and p.hostname == target["allowed_host"]
                and p.port in (None, 443) and p.path == target["allowed_path"]
                and p.username is None and p.password is None and not p.fragment
                and parse_qs(p.query, keep_blank_values=True) == {"preferReadOnlySession": ["true"]})
    except (ValueError, KeyError, TypeError):
        return False


def _walk(obj, path="$", found=None):
    if found is None: found = {"tables": [], "columns": [], "measures": [], "relationships": [], "models": []}
    if isinstance(obj, dict):
        # Registra apenas nomes e tipos estruturais, nunca valores de linhas.
        typ = str(obj.get("type", obj.get("objectType", ""))).lower()
        name = obj.get("name") or obj.get("displayName")
        keys = {str(k).lower() for k in obj}
        if name and ("table" in typ or ("columns" in keys and "measures" in keys)):
            found["tables"].append({"name": str(name)[:160], "path": path[:240]})
        if name and ("column" in typ or ("datatype" in keys and ("sourcecolumn" in keys or "summarizeby" in keys))):
            found["columns"].append({"name": str(name)[:160], "data_type": str(obj.get("dataType", ""))[:80], "path": path[:240]})
        if name and "measure" in typ:
            found["measures"].append({"name": str(name)[:160], "path": path[:240]})
        if "relationship" in typ or ("fromtable" in keys and "totable" in keys):
            found["relationships"].append({"from_table": str(obj.get("fromTable", ""))[:160], "to_table": str(obj.get("toTable", ""))[:160], "path": path[:240]})
        if name and "model" in typ:
            found["models"].append({"name": str(name)[:160], "path": path[:240]})
        for k, v in obj.items():
            _walk(v, f"{path}.{str(k)[:80]}", found)
    elif isinstance(obj, list):
        for i, v in enumerate(obj[:10000]): _walk(v, f"{path}[{i}]", found)
    return found


def summarize(payload):
    found = _walk(payload)
    for key in found:
        # remove duplicates deterministically
        seen, unique = set(), []
        for item in found[key]:
            marker = json.dumps(item, sort_keys=True, ensure_ascii=False)
            if marker not in seen:
                seen.add(marker); unique.append(item)
        found[key] = unique[:500]
    return found


async def run(target):
    url = target["endpoint"] + "?preferReadOnlySession=true"
    headers = {"User-Agent": "SINE-MG-Public-Metadata-Schema-Audit/1.0", "Accept": "application/json",
               "X-PowerBI-ResourceKey": target["resource_key"], "Referer": "https://app.powerbi.com/"}
    result = {"target_id": "sine_mg_public_powerbi", "endpoint_host": target["allowed_host"],
              "endpoint_path": target["allowed_path"], "method": "GET", "request_limit": 1,
              "max_body_bytes": MAX_BODY, "querydata_called": False, "table_rows_read": False,
              "database_access": False, "neon_access": False, "writes_performed": False,
              "candidates_created": False, "publishing_enabled": False,
              "individual_vacancies_confirmed": False}
    try:
        async with httpx.AsyncClient(timeout=25, follow_redirects=False, headers=headers) as client:
            async with client.stream("GET", url) as response:
                result["http_status"] = response.status_code
                result["content_type"] = response.headers.get("content-type", "")[:120]
                result["content_length_header"] = response.headers.get("content-length", "")[:30]
                result["redirect_followed"] = False
                if not allowed(str(response.request.url), target):
                    raise ValueError("URL efetiva fora da allowlist exata")
                if not (200 <= response.status_code < 300):
                    raise RuntimeError(f"HTTP {response.status_code}; corpo não processado")
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(body) + len(chunk) > MAX_BODY:
                        remaining = MAX_BODY - len(body)
                        if remaining > 0: body.extend(chunk[:remaining])
                        result["body_truncated_at_limit"] = True
                        break
                    body.extend(chunk)
                result["body_bytes_processed"] = len(body)
                if result.get("body_truncated_at_limit"):
                    raise ValueError("Metadados excederam 256 KiB; interrompido sem ampliar o limite")
                payload = json.loads(body.decode("utf-8-sig"))
                result["schema_summary"] = summarize(payload)
                result["json_parsed"] = True
                result["interpretation"] = "Estrutura pública do modelo identificada; nenhuma linha de vaga foi consultada."
    except Exception as exc:
        result["json_parsed"] = False
        result["error"] = f"{type(exc).__name__}: {str(exc)[:300]}"
    return result


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--target", required=True); args = ap.parse_args()
    data = json.loads(MANIFEST.read_text(encoding="utf-8")); target = data["targets"].get(args.target)
    if not isinstance(target, dict) or not allowed(target["endpoint"] + "?preferReadOnlySession=true", target):
        print(json.dumps({"error": "Alvo não autorizado", "database_access": False, "publishing_enabled": False}, ensure_ascii=False)); return 2
    result = asyncio.run(run(target)); print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("json_parsed") else 1

if __name__ == "__main__": sys.exit(main())
