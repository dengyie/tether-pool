#!/usr/bin/env python3
"""Validate all OpenAPI 3.1.0 contracts and example payloads under contracts/."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List

import yaml

VALID_HTTP_METHODS = frozenset({"get", "post", "put", "patch", "delete", "head", "options"})
FORBIDDEN_EXAMPLE_RE = re.compile(r"mangoqwq\.com|cfargotunnel|BEGIN [A-Z ]*PRIVATE KEY", re.IGNORECASE)


def _resolve_ref(spec: Dict[str, Any], ref: str) -> Any:
    if not isinstance(ref, str) or not ref.startswith("#/"):
        raise ValueError(f"Unsupported external or relative $ref: {ref!r}")
    node: Any = spec
    for part in ref[2:].split("/"):
        if not isinstance(node, dict) or part not in node:
            raise ValueError(f"Broken internal $ref: {ref!r}")
        node = node[part]
    return node


def _walk_refs(spec: Dict[str, Any], obj: Any) -> None:
    if isinstance(obj, dict):
        if "$ref" in obj:
            _resolve_ref(spec, obj["$ref"])
        for val in obj.values():
            _walk_refs(spec, val)
    elif isinstance(obj, list):
        for item in obj:
            _walk_refs(spec, item)


def _schema_check_required(spec: Dict[str, Any], schema: Dict[str, Any], sample: Any, label: str) -> None:
    if "$ref" in schema:
        schema = _resolve_ref(spec, schema["$ref"])
    stype = schema.get("type")
    if stype == "array" and isinstance(sample, list):
        items_schema = schema.get("items")
        if isinstance(items_schema, dict) and sample:
            _schema_check_required(spec, items_schema, sample[0], f"{label}[0]")
        return
    if stype == "object" or "required" in schema:
        if not isinstance(sample, dict):
            raise AssertionError(f"{label}: expected JSON object, got {type(sample).__name__}")
        for key in schema.get("required", []):
            if key not in sample:
                raise AssertionError(f"{label}: missing required key {key!r}")


def validate_all(repo_root: Path) -> List[str]:
    contracts_dir = repo_root / "contracts"
    openapi_dir = contracts_dir / "openapi"
    examples_dir = contracts_dir / "examples"
    checked: List[str] = []

    if not openapi_dir.is_dir():
        raise AssertionError(f"Missing directory: {openapi_dir}")

    specs: Dict[str, Dict[str, Any]] = {}
    for ypath in sorted(openapi_dir.glob("*.yaml")):
        raw_bytes = ypath.read_bytes()
        if b"\r" in raw_bytes:
            raise AssertionError(f"CR (CRLF) byte found in {ypath}")
        raw_text = raw_bytes.decode("utf-8")
        if FORBIDDEN_EXAMPLE_RE.search(raw_text):
            raise AssertionError(f"Forbidden production/secret identifier found in {ypath}")
        doc = yaml.safe_load(raw_text)
        if not isinstance(doc, dict):
            raise AssertionError(f"{ypath}: OpenAPI document must be a mapping")
        if str(doc.get("openapi") or "") != "3.1.0":
            raise AssertionError(f"{ypath}: expected openapi: '3.1.0', got {doc.get('openapi')!r}")
        info = doc.get("info")
        if not isinstance(info, dict) or not info.get("title") or not info.get("version"):
            raise AssertionError(f"{ypath}: info.title and info.version are required")
        paths = doc.get("paths")
        if not isinstance(paths, dict) or not paths:
            raise AssertionError(f"{ypath}: paths must be non-empty")
        for path_str, path_item in paths.items():
            if not isinstance(path_str, str) or not path_str.startswith("/"):
                raise AssertionError(f"{ypath}: invalid path key {path_str!r}")
            if not isinstance(path_item, dict):
                raise AssertionError(f"{ypath}: path {path_str} must map to operations")
            methods = [k for k in path_item if k in VALID_HTTP_METHODS]
            if not methods:
                raise AssertionError(f"{ypath}: path {path_str} declares no HTTP methods")
            for m in methods:
                op = path_item[m]
                if not isinstance(op, dict) or not op.get("responses"):
                    raise AssertionError(f"{ypath}: {m.upper()} {path_str} missing responses")
        _walk_refs(doc, doc)
        specs[ypath.name] = doc
        checked.append(ypath.name)

    expected_targets = {
        "clash-export.v1.json": lambda s: s["paths"]["/v1/export/clash"]["get"]["responses"]["200"]["content"]["application/json"]["schema"],
        "health-events.v1.json": lambda s: s["paths"]["/v1/observability/summary"]["get"]["responses"]["200"]["content"]["application/json"]["schema"],
        "ingress-manifest.v1.json": lambda s: s["paths"]["/v1/backbone/entries"]["get"]["responses"]["200"]["content"]["application/json"]["schema"],
        "subscriptions.v1.json": lambda s: s["paths"]["/v1/subscriptions"]["get"]["responses"]["200"]["content"]["application/json"]["schema"],
        "traffic-ingest.v1.json": lambda s: s["paths"]["/ingest/traffic"]["post"]["requestBody"]["content"]["application/json"]["schema"],
        "usage-push.v1.json": lambda s: s["paths"]["/v1/backbone/usage/ingest"]["post"]["requestBody"]["content"]["application/json"]["schema"],
    }

    for jpath in sorted(examples_dir.glob("*.json")):
        raw_bytes = jpath.read_bytes()
        if b"\r" in raw_bytes:
            raise AssertionError(f"CR (CRLF) byte found in {jpath}")
        raw_text = raw_bytes.decode("utf-8")
        if FORBIDDEN_EXAMPLE_RE.search(raw_text):
            raise AssertionError(f"Forbidden production/secret identifier found in {jpath}")
        sample = json.loads(raw_text)
        spec_name = jpath.stem + ".yaml"
        if spec_name not in specs:
            raise AssertionError(f"{jpath}: missing matching OpenAPI file {spec_name}")
        if jpath.name in expected_targets:
            schema = expected_targets[jpath.name](specs[spec_name])
            _schema_check_required(specs[spec_name], schema, sample, jpath.name)
        checked.append(jpath.name)

    return checked


def main(argv: List[str] | None = None) -> int:
    _ = argv
    repo_root = Path(__file__).resolve().parents[1]
    checked = validate_all(repo_root)
    print(f"[contracts] validated {len(checked)} artifacts: {', '.join(checked)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
