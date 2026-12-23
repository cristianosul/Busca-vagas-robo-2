"""Inspeciona a estrutura de entidades do conceptualschema do Power BI.
Somente metadados; não chama querydata nem lê linhas de dados.
"""
from __future__ import annotations
import argparse, asyncio, json, sys, uuid
from pathlib import Path
from urllib.parse import urlsplit
import httpx

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "data/sine_mg_schema_targets.json"
SAFE_SCALAR_KEYS = {
    "name", "displayname", "caption", "description", "datatype", "type",
    "kind", "objecttype", "isnullable", "ishidden", "formatstring",
    "queryref", "expressiontype", "mode", "cardinality", "sourcecolumn",
    "lineageTag".lower(), "ordinal", "position"
}
CONTAINER_KEYS = {
    "entities", "attributes", "columns", "fields", "properties",
    "measures", "hierarchies", "levels", "relationships"
}

def allowed_url(url, target, method):
    try:
        p = urlsplit(url)
        common = (p.scheme == "https" and p.hostname == target["allowed_host"]
                  and p.port in (None, 443) and p.username is None
                  and p.password is None and not p.fragment)
        if method == "GET":
            return common and p.path == target["models_path"] and p.query == "preferReadOnlySession=true"
        if method == "POST":
            return common and p.path == target["schema_path"] and not p.query
        return False
    except (ValueError, TypeError, KeyError):
        return False

def safe_value(value):
    if isinstance(value, (str, int, float, bool)) or value is None:
        return str(value)[:180] if value is not None else None
    return None

def inspect_entities(payload):
    entities = []
    structural = []
    visited = 0

    def walk(node, path="$", depth=0):
        nonlocal visited
        if visited > 10000 or depth > 35:
            return
        visited += 1
        if isinstance(node, dict):
            for key, value in node.items():
                lk = str(key).lower()
                p = f"{path}.{key}"
                if lk in CONTAINER_KEYS and isinstance(value, (list, dict)):
                    structural.append({"path": p[:260], "kind": type(value).__name__,
                                       "count": len(value)})
                    if lk == "entities":
                        for idx, entity in enumerate(list(value.values()) if isinstance(value, dict) else value):
                            if isinstance(entity, dict):
                                info = {"path": f"{p}[{idx}]", "keys": list(entity.keys())[:100],
                                        "metadata": {}, "nested": []}
                                for ek, ev in entity.items():
                                    elk = str(ek).lower()
                                    if elk in SAFE_SCALAR_KEYS:
                                        sv = safe_value(ev)
                                        if sv is not None:
                                            info["metadata"][str(ek)] = sv
                                    if isinstance(ev, (dict, list)):
                                        info["nested"].append({
                                            "key": str(ek)[:100],
                                            "kind": type(ev).__name__,
                                            "count": len(ev),
                                            "child_keys": list(ev.keys())[:100] if isinstance(ev, dict) else
                                                (list(ev[0].keys())[:100] if ev and isinstance(ev[0], dict) else [])
                                        })
                                entities.append(info)
                if isinstance(value, (dict, list)):
                    walk(value, p, depth+1)
        elif isinstance(node, list):
            for i, value in enumerate(node[:2000]):
                if isinstance(value, (dict, list)):
                    walk(value, f"{path}[{i}]", depth+1)

    walk(payload)
    # Deduplicate same entity path/key shape
    seen = set()
    output = []
    for e in entities:
        sig = (e["path"], tuple(e["keys"]))
        if sig not in seen:
            seen.add(sig)
            output.append(e)
    return {
        "root_keys": list(payload.keys())[:80] if isinstance(payload, dict) else [],
        "entity_count": len(output),
        "entities": output[:100],
        "structural_blocks": structural[:300],
        "schema_only": True,
        "row_values_included": False
    }

async def read_limited(response, limit):
    data = bytearray()
    async for chunk in response.aiter_bytes():
        if len(data) + len(chunk) > limit:
            raise ValueError(f"Resposta excedeu {limit} bytes.")
        data.extend(chunk)
    return bytes(data)

async def run(target):
    out = {
        "request_limit": 2, "querydata_called": False, "table_rows_read": False,
        "records_read": 0, "database_access": False, "neon_access": False,
        "writes_performed": False, "candidates_created": False, "publishing_enabled": False
    }
    headers = {
        "User-Agent": "SINE-MG-Public-Schema-Inspector/1.1",
        "Accept": "application/json",
        "X-PowerBI-ResourceKey": target["resource_key"],
        "Referer": "https://app.powerbi.com/",
        "ActivityId": str(uuid.uuid4()), "RequestId": str(uuid.uuid4())
    }
    async with httpx.AsyncClient(timeout=httpx.Timeout(30, connect=15),
                                 follow_redirects=False, headers=headers) as client:
        url = target["models_endpoint"] + "?preferReadOnlySession=true"
        async with client.stream("GET", url) as r:
            out["models_http_status"] = r.status_code
            if not allowed_url(str(r.request.url), target, "GET"):
                raise ValueError("GET fora da allowlist")
            if r.status_code != 200:
                raise RuntimeError(f"modelsAndExploration HTTP {r.status_code}")
            raw = await read_limited(r, target["max_response_bytes"])
        models = json.loads(raw.decode("utf-8-sig"))
        model_list = models.get("models") if isinstance(models, dict) else None
        if not model_list or not isinstance(model_list[0], dict):
            raise ValueError("models[0] ausente")
        model_id = model_list[0].get("id")
        if not isinstance(model_id, (str, int)) or isinstance(model_id, bool):
            raise ValueError("model id inválido")
        async with client.stream("POST", target["schema_endpoint"],
                                 json={"modelIds": [model_id]}) as r:
            out["schema_http_status"] = r.status_code
            if not allowed_url(str(r.request.url), target, "POST"):
                raise ValueError("POST fora da allowlist")
            if r.status_code != 200:
                raise RuntimeError(f"conceptualschema HTTP {r.status_code}")
            schema_raw = await read_limited(r, target["max_response_bytes"])
        schema = json.loads(schema_raw.decode("utf-8-sig"))
    out["models_body_bytes"] = len(raw)
    out["schema_body_bytes"] = len(schema_raw)
    out["inspection"] = inspect_entities(schema)
    out["interpretation"] = "Inspeção de metadados de entidades e propriedades. Nenhuma linha de vaga foi consultada."
    return out

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", required=True)
    args = ap.parse_args()
    data = json.loads(MANIFEST.read_text(encoding="utf-8"))
    target = data["targets"].get(args.target)
    if not target or target.get("max_requests") != 2:
        print(json.dumps({"error": "Alvo não autorizado"})); return 2
    if not allowed_url(target["models_endpoint"]+"?preferReadOnlySession=true", target, "GET"):
        print(json.dumps({"error": "GET não autorizado"})); return 2
    if not allowed_url(target["schema_endpoint"], target, "POST"):
        print(json.dumps({"error": "POST não autorizado"})); return 2
    try:
        result = asyncio.run(run(target))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:
        print(json.dumps({"error": f"{type(exc).__name__}: {str(exc)[:500]}",
                          "querydata_called": False, "records_read": 0,
                          "database_access": False, "neon_access": False,
                          "writes_performed": False, "publishing_enabled": False},
                         ensure_ascii=False, indent=2))
        return 1
if __name__ == "__main__":
    sys.exit(main())
