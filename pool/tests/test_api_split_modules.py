"""
tests/test_api_split_modules.py - Structural & dynamic-state tests for the split api/* modules.

Verifies:
1. AST check: api/auth.py, api/lifecycle.py, api/routes_nodes.py, api/routes_export.py,
   and api/routes_allocation.py never import `api.server` (zero circular imports).
2. `api.server.app.routes` registers every expected path + HTTP method across all routers.
3. `monkeypatch.setattr(api.server, ...)` on `API_TOKEN`/`SERVICE_TOKENS`,
   `_EXPORT_RELAY_HOST`, and `storage` propagates dynamically through the split modules.
"""

import ast
from pathlib import Path

from fastapi.testclient import TestClient

import api.server
from core.models import EgressType, HealthStatus, ProxyNode
from core.storage import Storage

REPO_ROOT = Path(__file__).resolve().parent.parent

SPLIT_MODULES = (
    "api/auth.py",
    "api/lifecycle.py",
    "api/routes_nodes.py",
    "api/routes_export.py",
    "api/routes_allocation.py",
    "api/routes_observability.py",
    "api/routes_subscriptions.py",
    "api/backbone.py",
    "api/backbone_p2.py",
)


def test_split_modules_do_not_import_api_server():
    """None of the extracted api submodules may import api.server directly or relatively."""
    for rel_path in SPLIT_MODULES:
        src = (REPO_ROOT / rel_path).read_text(encoding="utf-8")
        tree = ast.parse(src, filename=rel_path)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name != "api.server" and not alias.name.startswith("api.server."), (
                        f"{rel_path} must not import {alias.name}"
                    )
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if node.level == 0:
                    assert mod != "api.server" and not mod.startswith("api.server."), (
                        f"{rel_path} must not import from {mod}"
                    )
                elif node.level == 1:
                    imported_names = {alias.name for alias in node.names}
                    assert mod != "server" and "server" not in imported_names, (
                        f"{rel_path} must not perform relative import of server"
                    )


def test_app_registers_all_expected_paths_and_methods():
    """Composition root registers every route across root, backbone, nodes, export, and allocation."""
    def _collect_routes(routes):
        out = {}
        for route in routes:
            if hasattr(route, "original_router"):
                for k, v in _collect_routes(route.original_router.routes).items():
                    out.setdefault(k, set()).update(v)
                continue
            path = getattr(route, "path", None)
            methods = getattr(route, "methods", None)
            if path and methods:
                out.setdefault(path, set()).update(methods)
        return out

    route_methods = _collect_routes(api.server.app.routes)

    expected = {
        "/": {"GET", "HEAD"},
        "/dashboard": {"GET", "HEAD"},
        "/health": {"GET", "HEAD"},
        "/metrics": {"GET"},
        "/v1/stats": {"GET"},
        "/v1/nodes": {"GET", "POST"},
        "/v1/nodes/{name}": {"GET", "PATCH", "DELETE"},
        "/v1/nodes/bulk-disable": {"POST"},
        "/v1/nodes/{name}/disable": {"POST"},
        "/v1/nodes/{name}/enable": {"POST"},
        "/v1/nodes/{name}/revive": {"POST"},
        "/v1/nodes/{name}/evict": {"POST"},
        "/v1/nodes/{name}/share-policy": {"POST"},
        "/v1/nodes/share-policy/batch": {"POST"},
        "/v1/config/reload": {"POST"},
        "/v1/probe": {"POST"},
        "/v1/probe/host": {"POST"},
        "/v1/probe/test_node": {"POST"},
        "/v1/probe/target": {"POST"},
        "/v1/circuit/events": {"GET"},
        "/v1/circuit/reset": {"POST"},
        "/v1/circuit/rehome": {"POST"},
        "/v1/cooldowns": {"GET"},
        "/v1/release_cooldown": {"POST"},
        "/v1/battery/event": {"POST"},
        "/v1/battery/events": {"GET"},
        "/v1/bindings/epoch": {"GET"},
        "/v1/export/grok2api": {"GET"},
        "/v1/export/clash": {"GET"},
        "/v1/export/clash/share-summary": {"GET"},
        "/v1/acquire": {"GET", "POST"},
        "/v1/acquire_for_registration": {"POST"},
        "/v1/feedback/ban": {"POST"},
        "/v1/feedback/bans": {"GET"},
        "/v1/feedback/ban/release": {"POST"},
        "/v1/allocation/batch": {"POST"},
        "/v1/allocation/acquire": {"POST"},
        "/v1/allocation/status": {"GET"},
        "/v1/allocation/status/account": {"GET"},
        "/v1/allocation/accounts": {"GET"},
        "/v1/allocation/node-tiers": {"GET"},
        "/v1/allocation/release": {"POST"},
        "/v1/entries": {"GET", "POST"},
        "/v1/entries/{entry_id}": {"GET", "PUT", "DELETE"},
        "/v1/entries/{entry_id}/health": {"POST"},
        "/v1/backbone/entries": {"GET"},
        "/v1/backbone/latency": {"GET", "POST"},
        "/v1/backbone/policy": {"GET"},
        "/v1/backbone/policy/evaluate": {"POST"},
        "/v1/backbone/usage/ingest": {"POST"},
        "/v1/backbone/usage/summary": {"GET"},
        "/v1/backbone/reconcile": {"GET"},
        "/v1/health-events": {"GET", "POST"},
        "/v1/observability/summary": {"GET"},
        "/v1/observability/nodes": {"GET"},
        "/v1/observability/trends": {"GET"},
        "/v1/subscriptions": {"GET", "POST"},
        "/v1/subscriptions/preflight": {"POST"},
        "/v1/subscriptions/hygiene": {"POST"},
        "/v1/subscriptions/probe-all": {"POST"},
        "/v1/subscriptions/{slot}/probe": {"POST"},
        "/v1/subscriptions/{slot}": {"PATCH", "DELETE"},
        "/v1/subscriptions/refresh": {"POST"},
        "/v1/subscriptions/jobs": {"GET"},
    }
    for path, methods in expected.items():
        assert path in route_methods, f"Missing route: {path}"
        assert methods.issubset(route_methods[path]), (
            f"Route {path} missing methods {methods - route_methods[path]}"
        )


def test_monkeypatch_propagates_through_split_modules(monkeypatch, tmp_path):
    """Mutating API_TOKEN, SERVICE_TOKENS, _EXPORT_RELAY_HOST, and storage on api.server
    is observed dynamically across auth, nodes, export, allocation, and lifecycle modules."""
    db_path = tmp_path / "split_dynamic.db"
    custom_storage = Storage(db_path=str(db_path))
    try:
        custom_storage.upsert_node(ProxyNode(
            name="split-hk-01",
            host="127.0.0.1",
            port=18001,
            region="hongkong",
            egress_type=EgressType.NATIVE_IPV4.value,
            status=HealthStatus.HEALTHY.value,
            exit_ip="203.0.113.10",
            latency_ms=25.0,
        ))
        custom_storage.batch_save_allocations([
            ("svc-a", "acc-1", "split-hk-01", "2026-12-07T00:00:00"),
        ])

        monkeypatch.setattr(api.server, "storage", custom_storage)
        monkeypatch.setattr(api.server, "API_TOKEN", "dyn-global-tok")
        monkeypatch.setattr(api.server, "ADMIN_TOKEN", "")
        monkeypatch.setattr(api.server, "SERVICE_TOKENS", {"svc-a": "dyn-svc-tok"})
        monkeypatch.setattr(api.server, "_EXPORT_RELAY_HOST", "10.144.144.99")
        monkeypatch.setattr(api.server, "_EXPORT_RELAY_PORT", 9101)

        client = TestClient(api.server.app)

        # Auth middleware reads API_TOKEN/SERVICE_TOKENS dynamically
        assert client.get("/v1/stats").status_code == 401
        stats_res = client.get("/v1/stats", headers={"Authorization": "Bearer dyn-global-tok"})
        assert stats_res.status_code == 200
        assert stats_res.json()["total_nodes"] == 1

        # Allocation router reads SERVICE_TOKENS + storage dynamically
        assert client.get(
            "/v1/allocation/accounts?service=svc-a",
            headers={"Authorization": "Bearer wrong"},
        ).status_code == 401
        alloc_res = client.get(
            "/v1/allocation/accounts?service=svc-a",
            headers={"Authorization": "Bearer dyn-svc-tok"},
        )
        assert alloc_res.status_code == 200
        assert len(alloc_res.json()) == 1
        assert alloc_res.json()[0]["node_name"] == "split-hk-01"

        # Export router reads _EXPORT_RELAY_HOST + storage dynamically
        clash_res = client.get(
            "/v1/export/clash?min_score=0",
            headers={"Authorization": "Bearer dyn-global-tok"},
        )
        assert clash_res.status_code == 200
        proxies = clash_res.json()["proxies"]
        assert len(proxies) == 1
        assert proxies[0]["server"] == "10.144.144.99"
        assert proxies[0]["type"] == "http"

        # Flipping _EXPORT_RELAY_HOST back takes effect immediately without rebuild
        monkeypatch.setattr(api.server, "_EXPORT_RELAY_HOST", "")
        clash_direct = client.get(
            "/v1/export/clash?min_score=0",
            headers={"Authorization": "Bearer dyn-global-tok"},
        )
        assert clash_direct.status_code == 200
        assert clash_direct.json()["proxies"][0]["server"] == "127.0.0.1"
        assert clash_direct.json()["proxies"][0]["type"] == "socks5"
    finally:
        custom_storage.close()
