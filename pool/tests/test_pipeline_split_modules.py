"""
tests/test_pipeline_split_modules.py - 结构拆分 (gateway/errors+headers, scripts/pipeline_ports+js) 定向回归测试.

覆盖:
  * AST 零反向依赖检查: gateway/errors.py & gateway/headers.py 绝不导入 gateway.server;
    scripts/pipeline_ports.py & scripts/pipeline_js.py 绝不导入 node_pipeline / scripts.node_pipeline.
  * 对象同一性 (is) 与 re-export 检查: gateway.server 与 scripts.node_pipeline 对外符号保持兼容.
  * monkeypatch 穿透检查: 在 node_pipeline 上 patch RESERVED_INFRA_PORTS / EASYTIER_CONFIG_PATH /
    _is_localhost_port_busy / log / group_kind 仍对端口规划与 JS 辅助生效.
  * 双模式 subprocess 导入检查: PYTHONPATH=scripts (import node_pipeline, import_standalone)
    与包模式 (import scripts.node_pipeline) 均正常导入.
"""

import ast
import inspect
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent


def _imported_targets(py_path: Path) -> set[str]:
    tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
    targets: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                targets.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if mod:
                targets.add(mod)
                for alias in node.names:
                    targets.add(f"{mod}.{alias.name}")
            else:
                for alias in node.names:
                    targets.add(alias.name)
    return targets


# ---------------------------------------------------------------- AST 零反向导入

def test_gateway_split_modules_never_import_server():
    for rel in ("gateway/errors.py", "gateway/headers.py"):
        targets = _imported_targets(REPO / rel)
        bad = {t for t in targets if t == "gateway.server" or t.startswith("gateway.server.")}
        assert not bad, f"{rel} 不得导入 gateway.server, 发现: {sorted(bad)}"


def test_pipeline_split_modules_never_import_node_pipeline():
    for rel in ("scripts/pipeline_ports.py", "scripts/pipeline_js.py"):
        targets = _imported_targets(REPO / rel)
        bad = {
            t for t in targets
            if t == "node_pipeline"
            or t.startswith("node_pipeline.")
            or t == "scripts.node_pipeline"
            or t.startswith("scripts.node_pipeline.")
        }
        assert not bad, f"{rel} 不得导入 node_pipeline, 发现: {sorted(bad)}"


# ---------------------------------------------------------------- gateway identity & delegation

def test_gateway_server_reexports_exact_identity():
    import gateway.errors as gw_errors
    import gateway.headers as gw_headers
    import gateway.server as gw_server

    for name in (
        "MESH_NETWORK",
        "ERR_POOL_EXHAUSTED",
        "ERR_BINDING_REHOMED",
        "ERR_NO_HEALTHY_TARGET",
        "NoPoolNodesError",
        "MeshChainUnreachableError",
        "UpstreamFailoverError",
        "_is_conn_refused",
        "_is_mesh_host",
        "_decode_basic_userpass",
        "_escape_label",
        "_sanitize_log_field",
        "_safe_log_target",
    ):
        assert getattr(gw_server, name) is getattr(gw_errors, name), f"gateway.server.{name} 未保持同一对象"

    assert gw_server.ForwardProxyGateway._escape_label is gw_errors._escape_label
    assert gw_server.ForwardProxyGateway._sanitize_log_field is gw_errors._sanitize_log_field
    assert gw_server.ForwardProxyGateway._safe_log_target is gw_errors._safe_log_target
    assert gw_server.extract_routing_headers is gw_headers.extract_routing_headers


def test_gateway_extract_routing_headers_delegates_compatibly():
    from gateway.server import ForwardProxyGateway

    gw = ForwardProxyGateway.__new__(ForwardProxyGateway)
    ctx = gw._extract_routing_headers(
        {"x-account-id": "acct-1", "x-region": "us-west", "x-tier": "Premium"},
        "127.0.0.1",
    )
    acc, region, egress, svc = ctx
    assert (acc, region, egress, svc) == ("acct-1", "us-west", None, None)
    assert ctx.tier == "premium"


# ---------------------------------------------------------------- node_pipeline re-exports & monkeypatch

def test_node_pipeline_reexports_and_signature_compat():
    import scripts.node_pipeline as np_pkg
    import scripts.pipeline_js as pjs
    import scripts.pipeline_ports as pports

    for name in (
        "RESERVED_INFRA_PORTS",
        "EASYTIER_CONFIG_PATH",
        "_yaml_load_fast",
        "_collect_easytier_ports",
        "_is_localhost_port_busy",
        "next_free_seq",
    ):
        assert getattr(np_pkg, name) is getattr(pports, name), f"node_pipeline.{name} 同一性不匹配"

    for name in (
        "BLOCK_BEGIN",
        "BLOCK_END",
        "MAIN_BEGIN",
        "MAIN_END",
        "PROXY_FIELDS",
        "clean_nodes",
        "gen_group_js",
        "group_kind",
        "strip_managed",
        "upsert_js_block",
        "parse_managed_nodes",
        "parse_managed_dialer",
        "parse_managed_relay_group",
        "js_block_drift",
    ):
        assert getattr(np_pkg, name) is getattr(pjs, name), f"node_pipeline.{name} 同一性不匹配"

    for name in (
        "collect_blocked_ports",
        "validate_port_range",
        "next_free_ports",
        "gen_main_call_js",
        "upsert_main_call",
        "js_check_or_rollback",
    ):
        assert callable(getattr(np_pkg, name)), f"node_pipeline.{name} 必须可调用"

    # import_standalone.py 通过 inspect.signature 判断是否传 config_dir/exclude_group/check_live
    sig = inspect.signature(np_pkg.next_free_ports)
    for param in ("config_dir", "exclude_group", "check_live"):
        assert param in sig.parameters


def test_node_pipeline_monkeypatches_propagate_to_split_ports(tmp_path, monkeypatch):
    import scripts.node_pipeline as np_pkg

    et_toml = tmp_path / "easytier.toml"
    et_toml.write_text('socks5_proxy = "socks5://127.0.0.1:11054"\n', encoding="utf-8")

    monkeypatch.setattr(np_pkg, "RESERVED_INFRA_PORTS", frozenset({11053}))
    monkeypatch.setattr(np_pkg, "EASYTIER_CONFIG_PATH", et_toml)
    monkeypatch.setattr(np_pkg, "_is_localhost_port_busy", lambda p: p == 11055)

    manifest = {"groups": {}}
    blocked = np_pkg.collect_blocked_ports(manifest)
    assert 11053 in blocked and 11054 in blocked

    conflicts = np_pkg.validate_port_range([11053, 11054, 11055, 11056], manifest, check_live=True)
    assert conflicts == [11053, 11054, 11055]

    ports = np_pkg.next_free_ports(manifest, 2, check_live=True)
    assert ports == [11056, 11057]


def test_pipeline_ports_tolerates_non_dict_groups(monkeypatch):
    """manifest.groups 允许出现列表型元数据 (extra_listeners) 与 None 占位
    (2026-12-10 socksshare 现场): 旧实现 g.get() 直接 AttributeError, 整条
    import/check 链崩。列表型还须把其中 listener 端口并入 blocked, 否则端口
    重复分配。"""
    import scripts.node_pipeline as np_pkg

    monkeypatch.setattr(np_pkg, "RESERVED_INFRA_PORTS", frozenset())
    monkeypatch.setattr(np_pkg, "EASYTIER_CONFIG_PATH", None)
    monkeypatch.setattr(np_pkg, "_is_localhost_port_busy", lambda p: False)

    manifest = {"groups": {
        "g1": {"bridge_ports": {"realized": "11001-11002"}, "tether_seq_start": 7},
        "extra_listeners": [{"port": 11003}, {"port": "11004"}, {"nope": 1}],
        "empty": None,
    }}
    blocked = np_pkg.collect_blocked_ports(manifest)
    assert {11001, 11002, 11003, 11004} <= blocked
    # seq 计算不得因非 dict 组崩溃
    assert np_pkg.next_free_seq({"nodes": []}, manifest) == 8


# ---------------------------------------------------------------- dual-mode subprocess import

def test_subprocess_dual_import_modes():
    env_scripts = dict(os.environ)
    scripts_dir = str(REPO / "scripts")
    existing_pp = env_scripts.get("PYTHONPATH", "")
    env_scripts["PYTHONPATH"] = f"{scripts_dir}{os.pathsep}{existing_pp}" if existing_pp else scripts_dir

    r1 = subprocess.run(
        [sys.executable, "-c", "import node_pipeline, import_standalone; assert hasattr(node_pipeline, 'next_free_ports')"],
        cwd=str(REPO),
        env=env_scripts,
        capture_output=True,
        text=True,
        check=False,
    )
    assert r1.returncode == 0, f"scripts sys.path mode failed: {r1.stderr}"

    r2 = subprocess.run(
        [sys.executable, "-c", "import scripts.node_pipeline as np; assert hasattr(np, 'next_free_ports')"],
        cwd=str(REPO),
        capture_output=True,
        text=True,
        check=False,
    )
    assert r2.returncode == 0, f"scripts.* package mode failed: {r2.stderr}"
