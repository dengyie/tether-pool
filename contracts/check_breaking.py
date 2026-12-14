#!/usr/bin/env python3
"""Lightweight OpenAPI breaking-change checker for versioned contracts/openapi/*.yaml."""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Set

import yaml

HTTP_METHODS = frozenset({"get", "post", "put", "patch", "delete", "head", "options"})


def _resolve_schema(spec: Dict[str, Any], schema: Any) -> Dict[str, Any]:
    if not isinstance(schema, dict):
        return {}
    ref = schema.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/"):
        cur: Any = spec
        for part in ref[2:].split("/"):
            cur = cur.get(part, {}) if isinstance(cur, dict) else {}
        return _resolve_schema(spec, cur)
    return schema


def detect_breaking_changes(
    old_spec: Dict[str, Any],
    new_spec: Dict[str, Any],
    *,
    contract_name: str = "contract",
) -> List[str]:
    """Return human-readable breaking changes between old_spec and new_spec."""
    breaks: List[str] = []
    old_paths = old_spec.get("paths") or {}
    new_paths = new_spec.get("paths") or {}

    for path_key, old_item in old_paths.items():
        if path_key not in new_paths:
            breaks.append(f"{contract_name}: removed path {path_key}")
            continue
        new_item = new_paths[path_key] or {}
        for method in sorted(k for k in (old_item or {}) if k in HTTP_METHODS):
            if method not in new_item:
                breaks.append(f"{contract_name}: removed method {method.upper()} {path_key}")
                continue
            old_op = old_item[method] or {}
            new_op = new_item[method] or {}

            # Request required fields must not expand destructively
            old_req_schema = _resolve_schema(
                old_spec,
                (((old_op.get("requestBody") or {}).get("content") or {}).get("application/json") or {}).get("schema"),
            )
            new_req_schema = _resolve_schema(
                new_spec,
                (((new_op.get("requestBody") or {}).get("content") or {}).get("application/json") or {}).get("schema"),
            )
            if old_req_schema and new_req_schema:
                old_req: Set[str] = set(old_req_schema.get("required") or [])
                new_req: Set[str] = set(new_req_schema.get("required") or [])
                for added in sorted(new_req - old_req):
                    breaks.append(
                        f"{contract_name}: {method.upper()} {path_key} added required request field {added!r}"
                    )

            # 2xx response codes and their top-level properties must remain compatible
            old_resps = old_op.get("responses") or {}
            new_resps = new_op.get("responses") or {}
            for code in sorted(str(c) for c in old_resps if str(c).startswith("2")):
                if code not in {str(k) for k in new_resps}:
                    breaks.append(f"{contract_name}: {method.upper()} {path_key} removed {code} response")
                    continue
                old_resp_obj = old_resps.get(code) or old_resps.get(int(code), {})
                new_resp_obj = new_resps.get(code) or new_resps.get(int(code), {})
                old_rs = _resolve_schema(
                    old_spec,
                    (((old_resp_obj.get("content") or {}).get("application/json") or {}).get("schema")),
                )
                new_rs = _resolve_schema(
                    new_spec,
                    (((new_resp_obj.get("content") or {}).get("application/json") or {}).get("schema")),
                )
                old_props = set((old_rs.get("properties") or {}).keys())
                new_props = set((new_rs.get("properties") or {}).keys())
                for missing_prop in sorted(old_props - new_props):
                    breaks.append(
                        f"{contract_name}: {method.upper()} {path_key} removed response property {missing_prop!r}"
                    )

    return breaks


def _git_ls_contracts(repo_root: Path, ref: str) -> Dict[str, Dict[str, Any]]:
    out = subprocess.check_output(
        ["git", "-C", str(repo_root), "ls-tree", "-r", "--name-only", ref, "--", "contracts/openapi/"],
        text=True,
    )
    loaded: Dict[str, Dict[str, Any]] = {}
    for rel in out.splitlines():
        if not rel.endswith(".yaml"):
            continue
        content = subprocess.check_output(
            ["git", "-C", str(repo_root), "show", f"{ref}:{rel}"],
            text=True,
            encoding="utf-8",
        )
        doc = yaml.safe_load(content)
        if isinstance(doc, dict):
            loaded[Path(rel).name] = doc
    return loaded


def check_git_refs(repo_root: Path, base_ref: str, head_ref: str = "HEAD") -> List[str]:
    old_specs = _git_ls_contracts(repo_root, base_ref)
    if head_ref == "WORKTREE":
        new_specs = {
            p.name: yaml.safe_load(p.read_text(encoding="utf-8"))
            for p in sorted((repo_root / "contracts" / "openapi").glob("*.yaml"))
        }
    else:
        new_specs = _git_ls_contracts(repo_root, head_ref)

    all_breaks: List[str] = []
    for name, old_doc in sorted(old_specs.items()):
        if name not in new_specs:
            all_breaks.append(f"{name}: existing versioned contract file was deleted without major bump")
            continue
        all_breaks.extend(detect_breaking_changes(old_doc, new_specs[name], contract_name=name))
    return all_breaks


def main(argv: List[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--base", required=True, help="Base git ref (e.g. origin/main or HEAD~1)")
    ap.add_argument("--head", default="HEAD", help="Head git ref or WORKTREE")
    args = ap.parse_args(argv)

    repo_root = Path(__file__).resolve().parents[1]
    breaks = check_git_refs(repo_root, args.base, args.head)
    if breaks:
        print("[contracts-breaking] FAIL:")
        for item in breaks:
            print(f"  - {item}")
        return 1
    print(f"[contracts-breaking] OK ({args.base} -> {args.head})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
