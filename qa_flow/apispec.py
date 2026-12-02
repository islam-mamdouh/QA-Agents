"""Read API definitions (OpenAPI 3, Swagger 2, Postman collection v2.x) into a short endpoint list.

Plain Python, no LLM: the endpoints, parameters, request fields with their rules, response codes
and security come straight from the definition, so the agents test the real API instead of guessing.
The result is written to knowledge/api_endpoints.md, which every agent reads.
"""
import json
import re
import urllib.request
from pathlib import Path

import yaml

METHODS = ("get", "post", "put", "patch", "delete", "head", "options")


class ApiSpecError(Exception):
    pass


def load(source: str) -> dict:
    """A file path or an http(s) URL; JSON or YAML."""
    try:
        if re.match(r"^https?://", source):
            with urllib.request.urlopen(urllib.request.Request(source, headers={"Accept": "application/json, */*"}),
                                        timeout=60) as response:
                text = response.read().decode("utf-8")
        else:
            text = Path(source).expanduser().read_text(encoding="utf-8")
    except (OSError, ValueError) as error:
        raise ApiSpecError(f"Could not read API definition {source}: {error}") from None
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        try:
            data = yaml.safe_load(text)
        except yaml.YAMLError as error:
            raise ApiSpecError(f"{source} is neither JSON nor YAML: {error}") from None
    if not isinstance(data, dict):
        raise ApiSpecError(f"{source} is not an API definition")
    return data


# ---- OpenAPI / Swagger -------------------------------------------------------------
def _resolve(spec: dict, node, depth: int = 0):
    """Follow local $ref pointers (#/components/schemas/X, #/definitions/X)."""
    while isinstance(node, dict) and "$ref" in node and depth < 20:
        ref = node["$ref"]
        if not ref.startswith("#/"):
            return {"description": f"external reference {ref}"}
        target = spec
        for part in ref[2:].split("/"):
            target = (target or {}).get(part.replace("~1", "/").replace("~0", "~"), {})
        node, depth = target, depth + 1
    return node or {}


def _rules(schema: dict) -> str:
    """Validation rules a tester needs: type, format, enum, limits, pattern."""
    parts = [schema.get("type", "")]
    if schema.get("format"):
        parts.append(schema["format"])
    if schema.get("enum"):
        parts.append("one of " + "|".join(map(str, schema["enum"][:12])))
    for key, label in (("minimum", "min"), ("maximum", "max"), ("minLength", "min length"),
                       ("maxLength", "max length"), ("minItems", "min items"), ("maxItems", "max items")):
        if key in schema:
            parts.append(f"{label} {schema[key]}")
    if schema.get("pattern"):
        parts.append(f"pattern {schema['pattern']}")
    if schema.get("nullable"):
        parts.append("nullable")
    if schema.get("readOnly"):
        parts.append("read only")
    return ", ".join(p for p in parts if p)


def _fields(spec: dict, schema, prefix: str = "", depth: int = 0) -> list:
    """Flatten a request / response schema into 'name (required, rules)' lines, two levels deep."""
    schema = _resolve(spec, schema)
    for combo in ("allOf",):
        if combo in schema:
            merged = {"properties": {}, "required": []}
            for part in schema[combo]:
                part = _resolve(spec, part)
                merged["properties"].update(part.get("properties") or {})
                merged["required"] += part.get("required") or []
            schema = merged
    if schema.get("type") == "array" and "items" in schema:
        return _fields(spec, schema["items"], prefix + "[]", depth)
    out = []
    required = set(schema.get("required") or [])
    for name, prop in (schema.get("properties") or {}).items():
        prop = _resolve(spec, prop)
        flag = "required" if name in required else "optional"
        out.append(f"{prefix}{name} ({flag}, {_rules(prop) or 'object'})")
        if depth < 1 and (prop.get("properties") or (prop.get("items") or {}).get("$ref") or prop.get("allOf")):
            out += _fields(spec, prop, f"{prefix}{name}.", depth + 1)
    return out


def from_openapi(spec: dict) -> dict:
    v2 = str(spec.get("swagger", "")).startswith("2")
    info = spec.get("info") or {}
    if v2:
        base = f"{(spec.get('schemes') or ['https'])[0]}://{spec.get('host', '')}{spec.get('basePath', '')}"
        schemes = spec.get("securityDefinitions") or {}
    else:
        base = ((spec.get("servers") or [{}])[0]).get("url", "")
        schemes = (spec.get("components") or {}).get("securitySchemes") or {}
    global_security = spec.get("security")
    endpoints = []
    for path, item in (spec.get("paths") or {}).items():
        item = _resolve(spec, item)
        shared = item.get("parameters") or []
        for method in METHODS:
            op = item.get(method)
            if not isinstance(op, dict):
                continue
            params, body = [], []
            for p in shared + (op.get("parameters") or []):
                p = _resolve(spec, p)
                if p.get("in") == "body":   # Swagger 2 body parameter
                    body += _fields(spec, p.get("schema") or {})
                    continue
                schema = p.get("schema") or p
                flag = "required" if p.get("required") else "optional"
                params.append(f"{p.get('name')} in {p.get('in')} ({flag}, {_rules(schema) or 'string'})")
            content = (_resolve(spec, op.get("requestBody") or {}).get("content") or {})
            media = content.get("application/json") or next(iter(content.values()), {})
            if media:
                body += _fields(spec, media.get("schema") or {})
            security = op.get("security", global_security)
            auth = ", ".join(sorted({name for req in security or [] for name in req})) if security else "none"
            responses = []
            for code, resp in (op.get("responses") or {}).items():
                resp = _resolve(spec, resp)
                responses.append(f"{code} {(resp.get('description') or '').strip()}".strip())
            endpoints.append({"method": method.upper(), "path": path, "summary": op.get("summary") or op.get("operationId", ""),
                              "group": (op.get("tags") or ["General"])[0], "auth": auth, "params": params,
                              "body": body, "responses": responses, "deprecated": bool(op.get("deprecated"))})
    auth_notes = [f"{name}: {s.get('type', '')} {s.get('scheme', '') or s.get('in', '')} {s.get('name', '')}".strip()
                  for name, s in schemes.items()]
    return {"title": info.get("title", "API"), "version": info.get("version", ""), "base_url": base,
            "auth": auth_notes, "endpoints": endpoints}


# ---- Postman -------------------------------------------------------------------------
def from_postman(collection: dict) -> dict:
    endpoints = []

    def walk(items, group):
        for item in items or []:
            if "item" in item:
                walk(item["item"], item.get("name", group))
                continue
            req = item.get("request") or {}
            url = req.get("url") or {}
            raw = url if isinstance(url, str) else url.get("raw", "")
            path = re.sub(r"^\{\{[^}]+\}\}|^https?://[^/]+", "", raw) or raw
            body = []
            payload = (req.get("body") or {}).get("raw", "")
            if payload:
                try:
                    sample = json.loads(re.sub(r"\{\{[^}]+\}\}", "0", payload))
                    body = [f"{k} (example: {json.dumps(v)[:40]})" for k, v in sample.items()] if isinstance(sample, dict) else []
                except json.JSONDecodeError:
                    body = ["raw body (see collection)"]
            params = [f"{q.get('key')} in query" for q in (url.get("query") or [] if isinstance(url, dict) else [])]
            auth = (req.get("auth") or {}).get("type", "inherited")
            endpoints.append({"method": (req.get("method") or "GET").upper(), "path": path.split("?")[0],
                              "summary": item.get("name", ""), "group": group, "auth": auth, "params": params,
                              "body": body, "responses": [], "deprecated": False})

    walk(collection.get("item"), "General")
    auth = (collection.get("auth") or {}).get("type")
    return {"title": (collection.get("info") or {}).get("name", "Postman collection"), "version": "",
            "base_url": "", "auth": [f"collection auth: {auth}"] if auth else [], "endpoints": endpoints}


def parse(source: str) -> dict:
    data = load(source)
    if "openapi" in data or "swagger" in data:
        api = from_openapi(data)
    elif "item" in data and "info" in data:
        api = from_postman(data)
    else:
        raise ApiSpecError(f"{source}: not an OpenAPI / Swagger definition or a Postman collection")
    if not api["endpoints"]:
        raise ApiSpecError(f"{source}: no endpoints found")
    api["source"] = source
    return api


def to_markdown(apis: list, max_chars: int) -> str:
    """Compact endpoint list. If it is too long, field details are dropped before endpoints are."""
    def render(detail: bool) -> str:
        out = ["# API endpoints (generated by `python3 run.py learn` from the API definitions)", "",
               "Generated from the API definition files; running `learn` again overwrites this file.", ""]
        for api in apis:
            out += [f"## {api['title']} {api['version']}".rstrip(), f"Source: {api['source']}"]
            if api["base_url"]:
                out.append(f"Base URL: {api['base_url']}")
            if api["auth"]:
                out.append("Security schemes: " + "; ".join(api["auth"]))
            groups = {}
            for e in api["endpoints"]:
                groups.setdefault(e["group"], []).append(e)
            for group, items in groups.items():
                out += ["", f"### {group}"]
                for e in items:
                    line = f"- `{e['method']} {e['path']}` {e['summary']}".rstrip()
                    line += f" | auth: {e['auth']}" + (" | DEPRECATED" if e["deprecated"] else "")
                    out.append(line)
                    if detail:
                        if e["params"]:
                            out.append("  - params: " + "; ".join(e["params"]))
                        if e["body"]:
                            out.append("  - body: " + "; ".join(e["body"]))
                    if e["responses"]:
                        out.append("  - responses: " + "; ".join(r[:60] for r in e["responses"]))
            out.append("")
        return "\n".join(out)

    text = render(detail=True)
    if len(text) > max_chars:
        text = render(detail=False)
        text += "\n> Field details left out to keep this file short; see the API definition files.\n"
    if len(text) > max_chars:
        text = text[:max_chars] + "\n...[trimmed: raise learn.api_max_chars or split the definition]\n"
    return text
