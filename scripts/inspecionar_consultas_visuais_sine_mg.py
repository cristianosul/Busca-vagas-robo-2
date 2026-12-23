"""Inspeciona definições de consultas dos visuais do painel público SINE-MG.

Faz somente 1 GET em modelsAndExploration. Extrai metadados de consulta
(entidades/tabelas, propriedades/campos, tipo e título do visual), sem chamar
querydata, sem ler linhas e sem acessar banco de dados.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "data" / "sine_mg_schema_targets.json"
MAX_VISUALS = 40
MAX_NODES = 12000
MAX_TEXT = 120
SKIP_KEYS = {
    "filter", "filters", "where", "orderby", "orderbys", "sort", "sortby",
    "datatransforms", "dataview", "rows", "records", "recordset", "dataframe",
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


def parse_json_value(value: Any) -> Any:
    """Converte strings JSON de config/query; não tenta interpretar texto comum."""
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith("{") or stripped.startswith("["):
            try:
                return json.loads(stripped)
            except json.JSONDecodeError:
                return None
    return value if isinstance(value, (dict, list)) else None


def _short(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()[:MAX_TEXT]
    return None


def _visual_type(config: Any) -> str | None:
    found: list[str] = []
    visited = 0

    def walk(node: Any) -> None:
        nonlocal visited
        if visited >= 2500:
            return
        visited += 1
        if isinstance(node, dict):
            for key, value in node.items():
                if str(key).lower() == "visualtype":
                    item = _short(value)
                    if item:
                        found.append(item)
                elif isinstance(value, (dict, list)):
                    walk(value)
        elif isinstance(node, list):
            for value in node[:500]:
                if isinstance(value, (dict, list)):
                    walk(value)

    walk(config)
    return found[0] if found else None


def _visual_title(config: Any) -> str | None:
    found: list[str] = []
    visited = 0

    def walk(node: Any, in_title: bool = False) -> None:
        nonlocal visited
        if visited >= 2500:
            return
        visited += 1
        if isinstance(node, dict):
            for key, value in node.items():
                title_context = in_title or str(key).lower() == "title"
                if title_context:
                    if isinstance(value, str):
                        candidate = _short(value.strip().strip("'\""))
                        if candidate and not candidate.startswith(("{", "[")):
                            found.append(candidate)
                    elif isinstance(value, dict):
                        # Power BI pode guardar o texto em expr.Literal.Value.
                        literal = value.get("expr") or value.get("Expr")
                        if isinstance(literal, dict):
                            lit = literal.get("Literal") or literal.get("literal")
                            if isinstance(lit, dict):
                                candidate = _short(lit.get("Value") or lit.get("value"))
                                if candidate:
                                    found.append(candidate.strip("'\""))
                if isinstance(value, (dict, list)):
                    walk(value, title_context)
        elif isinstance(node, list):
            for value in node[:500]:
                if isinstance(value, (dict, list)):
                    walk(value, in_title)

    walk(config)
    return found[0] if found else None


def _query_references(query: Any) -> dict[str, list[str]]:
    entities: set[str] = set()
    fields: set[str] = set()
    aliases: set[str] = set()
    nodes = 0

    def walk(node: Any, depth: int = 0) -> None:
        nonlocal nodes
        if nodes >= MAX_NODES or depth > 35:
            return
        nodes += 1
        if isinstance(node, dict):
            for key, value in node.items():
                key_lower = str(key).lower()
                if key_lower in SKIP_KEYS:
                    continue
                if isinstance(value, str):
                    if key_lower == "entity":
                        item = _short(value)
                        if item:
                            entities.add(item)
                    elif key_lower == "property":
                        item = _short(value)
                        if item:
                            fields.add(item)
                    elif key_lower in {"nativereferencename", "queryref"}:
                        item = _short(value)
                        if item:
                            aliases.add(item)
                    elif key_lower in {"config", "query"}:
                        parsed = parse_json_value(value)
                        if parsed is not None:
                            walk(parsed, depth + 1)
                elif isinstance(value, (dict, list)):
                    walk(value, depth + 1)
        elif isinstance(node, list):
            for value in node[:1500]:
                if isinstance(value, (dict, list)):
                    walk(value, depth + 1)

    walk(query)
    return {
        "tables": sorted(entities)[:40],
        "fields": sorted(fields)[:100],
        "projection_labels": sorted(aliases)[:100],
    }


def _find_visual_containers(payload: Any) -> tuple[list[Any], list[dict[str, Any]]]:
    visuals: list[Any] = []
    sections_out: list[dict[str, Any]] = []
    visited = 0

    def walk(node: Any) -> None:
        nonlocal visited
        if visited >= MAX_NODES:
            return
        visited += 1
        if isinstance(node, dict):
            for key, value in node.items():
                if str(key).lower() == "visualcontainers" and isinstance(value, list):
                    visuals.extend(value[:MAX_VISUALS])
                elif isinstance(value, (dict, list)):
                    walk(value)
        elif isinstance(node, list):
            for value in node[:1000]:
                if isinstance(value, (dict, list)):
                    walk(value)

    exploration = payload.get("exploration") if isinstance(payload, dict) else None
    sections = exploration.get("sections") if isinstance(exploration, dict) else None
    if isinstance(sections, list):
        for index, section in enumerate(sections[:50]):
            if not isinstance(section, dict):
                continue
            name = _short(section.get("displayName") or section.get("name") or section.get("displayName"))
            containers = section.get("visualContainers")
            if not isinstance(containers, list):
                containers = []
            sections_out.append({"index": index, "name": name, "visual_count": len(containers)})
            visuals.extend(containers[:MAX_VISUALS - len(visuals)])
    if not visuals:
        walk(payload)
    return visuals[:MAX_VISUALS], sections_out


def summarize_visuals(payload: Any) -> dict[str, Any]:
    visuals, sections = _find_visual_containers(payload)
    output: list[dict[str, Any]] = []
    for index, visual in enumerate(visuals):
        if not isinstance(visual, dict):
            continue
        config = parse_json_value(visual.get("config"))
        query = parse_json_value(visual.get("query"))
        refs = _query_references(query)
        # Algumas versões embutem o comando da consulta no próprio config.
        config_refs = _query_references(config)
        tables = sorted(set(refs["tables"]) | set(config_refs["tables"]))
        fields = sorted(set(refs["fields"]) | set(config_refs["fields"]))
        labels = sorted(set(refs["projection_labels"]) | set(config_refs["projection_labels"]))
        output.append({
            "visual_index": index,
            "visual_type": _visual_type(config),
            "title": _visual_title(config),
            "tables": tables,
            "fields": fields,
            "projection_labels": labels,
            "query_definition_present": bool(query),
        })
    return {
        "section_count": len(sections),
        "sections": sections,
        "visual_count_inspected": len(output),
        "visuals": output,
        "metadata_only": True,
        "querydata_called": False,
        "table_rows_read": False,
    }


async def run(target: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {
        "request_limit": 1,
        "requests_expected": ["GET modelsAndExploration"],
        "querydata_called": False,
        "table_rows_read": False,
        "records_read": 0,
        "database_access": False,
        "neon_access": False,
        "writes_performed": False,
        "candidates_created": False,
        "publishing_enabled": False,
    }
    headers = {
        "User-Agent": "SINE-MG-Visual-Query-Metadata-Audit/1.0",
        "Accept": "application/json",
        "X-PowerBI-ResourceKey": target["resource_key"],
        "Referer": "https://app.powerbi.com/",
    }
    url = target["models_endpoint"] + "?preferReadOnlySession=true"
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(30, connect=15),
        follow_redirects=False,
        headers=headers,
    ) as client:
        async with client.stream("GET", url) as response:
            result["http_status"] = response.status_code
            if not allowed_url(str(response.request.url), target):
                raise ValueError("URL efetiva fora da allowlist exata.")
            if response.status_code != 200:
                raise RuntimeError(f"modelsAndExploration HTTP {response.status_code}.")
            body = bytearray()
            async for chunk in response.aiter_bytes():
                if len(body) + len(chunk) > target["max_response_bytes"]:
                    raise ValueError("Resposta excedeu limite de bytes; leitura interrompida.")
                body.extend(chunk)
    payload = json.loads(bytes(body).decode("utf-8-sig"))
    summary = summarize_visuals(payload)
    result["body_bytes_processed"] = len(body)
    result["json_parsed"] = True
    result["summary"] = summary
    result["interpretation"] = (
        "Somente definições dos visuais e referências a tabelas/campos foram inspecionadas. "
        "Nenhum querydata foi chamado e nenhuma linha foi lida."
    )
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", required=True)
    args = parser.parse_args()
    try:
        if os.getenv("DATABASE_URL", "").strip() or os.getenv("NEON_DATABASE_URL", "").strip():
            raise ValueError("A auditoria deve rodar sem qualquer conexão de banco.")
        manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
        target = manifest.get("targets", {}).get(args.target)
        if not isinstance(target, dict) or not isinstance(target.get("max_requests"), int) or target.get("max_requests") < 1:
            # Reusa-se o manifesto já aprovado, mas a rotina faz apenas 1 GET.
            raise ValueError("Alvo ausente ou não autorizado no manifesto.")
        if not allowed_url(target["models_endpoint"] + "?preferReadOnlySession=true", target):
            raise ValueError("Endpoint fora da allowlist.")
        output = asyncio.run(run(target))
        print(json.dumps(output, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:
        print(json.dumps({
            "error": f"{type(exc).__name__}: {str(exc)[:300]}",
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
