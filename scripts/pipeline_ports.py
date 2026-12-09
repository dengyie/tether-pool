"""
scripts/pipeline_ports.py - 桥接端口段规划、保留段隔离、YAML/EasyTier 端口扫描与 seq 分配.

Pure move from scripts/node_pipeline.py (zero node_pipeline import).
"""
from __future__ import annotations

import re
import socket
from pathlib import Path

import yaml

# 2026-12-06 事故根修: easytier socks5(11080) / mesh-chain(11081) / port_forward
# (11082-11089) 与控制面端口必须从桥核自动/手工分配段永久隔离, 防止 freebatch 等
# 桥段跨过 11080-11082 造成抢占或 os error 98 导致 easytier 启动崩溃。
RESERVED_INFRA_PORTS: frozenset[int] = (
    frozenset(range(11080, 11090))
    | frozenset({9100, 9101, 10801, 10880, 10882, 12222, 15888, 18610})
)
EASYTIER_CONFIG_PATH = Path("/personal/easytier/config.toml")


def _yaml_load_fast(path: Path) -> dict:
    """优先使用 libyaml CSafeLoader 解析大 YAML (huawei-bridge 3800+ listeners ~30ms)."""
    loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
    with open(path, encoding="utf-8") as f:
        return yaml.load(f, Loader=loader) or {}


def _collect_easytier_ports(easytier_toml: Path | None = None) -> set[int]:
    """解析 easytier config.toml 中的本机监听端口 (socks5_proxy / rpc_portal / port_forward.bind_addr)."""
    path = easytier_toml
    if path is None or not path.exists():
        return set()
    ports: set[int] = set()
    port_re = re.compile(r'^(?:socks5_proxy|rpc_portal|bind_addr)\s*=.*?:(\d+)"')
    for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = port_re.match(line)
        if m:
            ports.add(int(m.group(1)))
    return ports


def _collect_bridge_yaml_ports(
    config_dir: Path,
    exclude_group: str = "",
    *,
    _yaml_loader=None,
) -> set[int]:
    """扫描所有 *-bridge.yaml 的 listener 端口 (涵盖未登记在 node_groups.yaml 的 huawei 等池)."""
    if not config_dir or not config_dir.exists():
        return set()
    loader = _yaml_load_fast if _yaml_loader is None else _yaml_loader
    ports: set[int] = set()
    skip_name = f"{exclude_group}-bridge.yaml" if exclude_group else ""
    for path in sorted(config_dir.glob("*-bridge.yaml")):
        if skip_name and path.name == skip_name:
            continue
        try:
            data = loader(path)
        except Exception:  # noqa: BLE001
            continue
        for item in data.get("listeners") or []:
            if isinstance(item, dict) and item.get("port"):
                try:
                    ports.add(int(item["port"]))
                except (TypeError, ValueError):
                    pass
    return ports


def _is_localhost_port_busy(port: int) -> bool:
    """无 SO_REUSEADDR 实测 127.0.0.1 TCP/UDP 端口是否已被占用."""
    for sock_type in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
        s = socket.socket(socket.AF_INET, sock_type)
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            return True
        finally:
            s.close()
    return False


def collect_blocked_ports(
    manifest: dict,
    *,
    config_dir: Path | None = None,
    exclude_group: str = "",
    reserved_ports=None,
    easytier_toml: Path | None = EASYTIER_CONFIG_PATH,
    _easytier_collector=None,
    _bridge_collector=None,
) -> set[int]:
    """汇总全部不可分配端口 = manifest 声明/实际段 + 基础设施保留段 + easytier + 现存 *-bridge.yaml."""
    blocked: set[int] = set(RESERVED_INFRA_PORTS if reserved_ports is None else reserved_ports)
    for gname, g in (manifest.get("groups") or {}).items():
        if exclude_group and gname == exclude_group:
            continue
        if isinstance(g, list):
            # extra_listeners 等非组元数据列表: 其 listener 端口同样不可分配
            for item in g:
                if isinstance(item, dict) and item.get("port"):
                    try:
                        blocked.add(int(item["port"]))
                    except (TypeError, ValueError):
                        pass
            continue
        if not isinstance(g, dict):
            continue
        bp = g.get("bridge_ports") or {}
        for key in ("declared", "realized"):
            val = str(bp.get(key) or "").strip()
            if val and "-" in val:
                lo, hi = val.split("-", 1)
                blocked.update(range(int(lo), int(hi) + 1))
        for port in (bp.get("realized_map") or {}).values():
            try:
                blocked.add(int(port))
            except (TypeError, ValueError):
                pass
    if easytier_toml is not None:
        et_fn = _collect_easytier_ports if _easytier_collector is None else _easytier_collector
        blocked.update(et_fn(easytier_toml))
    if config_dir is not None:
        br_fn = _collect_bridge_yaml_ports if _bridge_collector is None else _bridge_collector
        blocked.update(br_fn(config_dir, exclude_group=exclude_group))
    return blocked


def validate_port_range(
    ports: list[int],
    manifest: dict,
    *,
    config_dir: Path | None = None,
    exclude_group: str = "",
    reserved_ports=None,
    easytier_toml: Path | None = EASYTIER_CONFIG_PATH,
    check_live: bool = False,
    _blocked_collector=None,
    _port_busy_fn=None,
) -> list[int]:
    """检查给定端口列表与保留/已用/实绑端口的冲突, 返回排序后的冲突端口."""
    blocked_fn = collect_blocked_ports if _blocked_collector is None else _blocked_collector
    busy_fn = _is_localhost_port_busy if _port_busy_fn is None else _port_busy_fn
    blocked = blocked_fn(
        manifest,
        config_dir=config_dir,
        exclude_group=exclude_group,
        reserved_ports=reserved_ports,
        easytier_toml=easytier_toml,
    )
    conflicts = [p for p in ports if p in blocked or (check_live and busy_fn(p))]
    return sorted(set(conflicts))


def next_free_ports(
    manifest: dict,
    count: int,
    *,
    base_port: int = 11053,
    config_dir: Path | None = None,
    exclude_group: str = "",
    reserved_ports=None,
    easytier_toml: Path | None = EASYTIER_CONFIG_PATH,
    check_live: bool = False,
    _blocked_collector=None,
    _port_busy_fn=None,
) -> list[int]:
    """从 base_port 起寻找最低连续空闲窗口, 自动绕过保留段/已用桥段/easytier/实占端口."""
    if count <= 0:
        return []
    blocked_fn = collect_blocked_ports if _blocked_collector is None else _blocked_collector
    busy_fn = _is_localhost_port_busy if _port_busy_fn is None else _port_busy_fn
    blocked = blocked_fn(
        manifest,
        config_dir=config_dir,
        exclude_group=exclude_group,
        reserved_ports=reserved_ports,
        easytier_toml=easytier_toml,
    )
    cand = base_port
    limit = 65535 - count + 1
    while cand <= limit:
        conflict_offset = -1
        for offset in range(count):
            port = cand + offset
            if port in blocked or (check_live and busy_fn(port)):
                conflict_offset = offset
                break
        if conflict_offset == -1:
            return list(range(cand, cand + count))
        cand += conflict_offset + 1
    raise SystemExit(f"[-] 无法为 {count} 个节点分配连续可用端口 (base={base_port})")


def next_free_seq(nodes_yaml: dict, manifest: dict) -> int:
    """tether 注册名 seq 起始 = 已用最大 seq + 1 (扫描 nodes.yaml 的 clash-NNN-*)."""
    seqs = [int(m.group(1)) for n in nodes_yaml.get("nodes", [])
            if (m := re.match(r"clash-(\d+)-", str(n.get("name", ""))))]
    for g in manifest["groups"].values():
        if isinstance(g, dict):
            seqs.append(int(g.get("tether_seq_start", 0)))
    return (max(seqs) + 1) if seqs else 52
