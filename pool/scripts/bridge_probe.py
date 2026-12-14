#!/usr/bin/env python3
"""
scripts/bridge_probe.py - 刷新脚本共享的桥核出口探活 (二轮 review F9 抽出)

sub_pool_refresh.py 与 pigeonw_pool_refresh.py 此前各持一份 ~90% 相同的
probe_via_listeners: 起临时 mihomo 核, 为每个 proxy 开一个本地 socks listener,
经明文 ip-api 查询出口 IP。差异只有三处常量 —— 全部参数化:

  - PROBE_POOL   监听段起点 (见 PROBE_POOL_SEGMENTS, 避免并发冲突)
  - PROBE_DIR    独立 datadir (共享 /tmp 曾有并发写坏 geo 缓存事故)
  - MODE / 控制器 两脚本各自的 mihomo 顶层配置偏好
  - MAX_WORKERS  探活线程数 (sub 50 / pigeonw 20)
"""

import ipaddress
import json
import os
import re
import shutil
import socket
import tempfile
import subprocess
import sys
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Dict, Optional, Set, Tuple

MIHOMO_BIN = "/opt/ip-pool/bin/mihomo"
SOCKS_CONNECT_TIMEOUT = 10.0
SOCKS_READ_TIMEOUT = 10.0
HTTP_READ_TIMEOUT = 6.0

PROBE_POOL_SEGMENTS: Dict[str, Tuple[int, int]] = {
    "sub": (61001, 64999),
    "pigeonw": (30701, 30899),
    "skyward": (30901, 31099),
    "teleapi": (31101, 32760),
}

_PROC_NET_TCP_PATHS: Tuple[str, ...] = ("/proc/net/tcp", "/proc/net/tcp6")
_PROC_ROOT: str = "/proc"
_SEM_IP_RE = re.compile(r"\d{1,3}(?:\.\d{1,3}){3}|\[[0-9a-f:]+\]")
_SEM_DOMAIN_RE = re.compile(r"^[^.]+(?:\.[^.]+)*?\.([^.]+\.[^.]+)$")
_PROXY_GATEWAY_TYPES = frozenset({"http", "socks5"})


def _sem_key(p: dict) -> str:
    """Group proxies sharing an upstream server IP or apex domain."""
    srv = str(p.get("server") or "")
    if _SEM_IP_RE.fullmatch(srv):
        return srv
    m = _SEM_DOMAIN_RE.match(srv)
    return m.group(1).lower() if m else (srv or str(p.get("name") or ""))


def _sem_limit_for_bucket(bucket_proxies, max_workers: int = 50) -> int:
    """Return per-bucket semaphore limit balancing REALITY throttling with probe throughput."""
    if not bucket_proxies:
        return 1
    worker_cap = max(1, int(max_workers or 1))
    if all(str(p.get("type") or "").lower() in _PROXY_GATEWAY_TYPES for p in bucket_proxies):
        return min(worker_cap, 8)
    if len(bucket_proxies) <= 30:
        return 1
    return min(worker_cap, min(6, max(2, len(bucket_proxies) // 30)))


def _parse_ss_ports(text):
    """从 `ss -tlnp` 输出提取 (端口, pid) 对; 无 pid 归属时 pid=None。

    行样例: `LISTEN 0 4096 127.0.0.1:39001 0.0.0.0:* users:(("mihomo",pid=1234,fd=18))`
    pid 归属是防串扰的关键: 刷新脚本各自 flock, 但探活段可并发,
    整机端口集会把别的临时核 listener 误当自己就绪 (出口 IP 错配)。
    """
    pairs = set()
    for line in text.splitlines():
        m = re.search(r":(\d+)\s", line)
        if not m:
            continue
        pm = re.search(r"pid=(\d+)", line)
        pairs.add((int(m.group(1)), int(pm.group(1)) if pm else None))
    return pairs


def _parse_lsof_ports(text):
    """从 lsof -nP -iTCP -sTCP:LISTEN 输出提取 (端口, pid) 对 (跳过表头)。"""
    pairs = set()
    for line in text.splitlines()[1:]:
        f = line.split()
        if len(f) >= 9 and f[1].isdigit():
            port = f[8].rsplit(":", 1)[-1]
            if port.isdigit():
                pairs.add((int(port), int(f[1])))
    return pairs


def _parse_proc_net_tcp(text: str) -> Set[Tuple[int, str]]:
    """从 /proc/net/tcp{,6} 文本提取处于 LISTEN (第 4 列 st == '0A') 的 (port, inode) 对。"""
    pairs: Set[Tuple[int, str]] = set()
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 10 or parts[3].upper() != "0A":
            continue
        if ":" not in parts[1]:
            continue
        hex_port = parts[1].rsplit(":", 1)[1]
        try:
            port = int(hex_port, 16)
        except ValueError:
            continue
        if port <= 0:
            continue
        inode = parts[9]
        if not inode.isdigit():
            continue
        pairs.add((port, inode))
    return pairs


def _proc_inode_to_pid() -> Dict[str, int]:
    """扫描 /proc/[0-9]*/fd/* 符号链接, 构建 socket inode -> pid 映射。"""
    mapping: Dict[str, int] = {}
    try:
        proc_entries = os.scandir(_PROC_ROOT)
    except (PermissionError, FileNotFoundError, OSError):
        return mapping
    with proc_entries:
        for ent in proc_entries:
            if not ent.name.isdigit():
                continue
            pid = int(ent.name)
            fd_dir = os.path.join(_PROC_ROOT, ent.name, "fd")
            try:
                fd_entries = os.scandir(fd_dir)
            except (PermissionError, FileNotFoundError, OSError):
                continue
            with fd_entries:
                for fd_ent in fd_entries:
                    try:
                        target = os.readlink(fd_ent.path)
                    except (PermissionError, FileNotFoundError, OSError):
                        continue
                    if target.startswith("socket:[") and target.endswith("]"):
                        inode = target[8:-1]
                        if inode:
                            mapping.setdefault(inode, pid)
    return mapping


def _proc_listening_ports() -> Optional[Set[Tuple[int, Optional[int]]]]:
    """读取 /proc/net/tcp{,6} 返回 (port, pid) 集合; 仅当两者皆不可读时返回 None。"""
    parsed: Set[Tuple[int, str]] = set()
    readable = False
    for path in _PROC_NET_TCP_PATHS:
        try:
            text = Path(path).read_text(encoding="utf-8", errors="replace")
            readable = True
        except (PermissionError, FileNotFoundError, OSError):
            continue
        parsed |= _parse_proc_net_tcp(text)
    if not readable:
        return None
    if not parsed:
        return set()
    inode_pid = _proc_inode_to_pid()
    return {(port, inode_pid.get(inode)) for port, inode in parsed}


def _listening_ports():
    """(端口, pid) 集合; 优先 ss -tlnp, 不可用/空时回退 /proc/net/tcp{,6}, 再回退 lsof, 均不可得返回 None。"""
    try:
        r = subprocess.run(["ss", "-tlnp"], capture_output=True, text=True, timeout=5)
        if r.returncode == 0 and r.stdout.strip():
            return _parse_ss_ports(r.stdout)
    except Exception:
        pass
    proc_ports = _proc_listening_ports()
    if proc_ports is not None:
        return proc_ports
    try:  # macOS / 无 ss 且无 /proc 环境: lsof 按端口归属查
        r = subprocess.run(["lsof", "-nP", "-iTCP", "-sTCP:LISTEN"],
                           capture_output=True, text=True, timeout=5)
        if r.returncode == 0:
            return _parse_lsof_ports(r.stdout)
    except Exception:
        pass
    return None


def wait_for_listeners(core, probe_pool, count, timeout=None):
    """等临时核的 probe listener 全部就位再开探。

    固定 sleep(4) 在节点数多时不够: mihomo 按配置顺序建 listener, 末尾节点首轮
    探活时端口尚未 listen → 被误判 dead (2026-11-19 SUB4 实测 15 全活只入 5;
    2026-11-22 SUB10 复发并升级: 716 listener 时尾部 15 条 ConnectionRefused,
    40s 固定超时耗尽后 probing anyway, 重放同配置单独探 2/17 立即活)。
    → 超时改为随 count 缩放: 40s 基底 + 每 100 listener +10s (1300 条 ≈ 170s)。

    就绪判定优先按 pid 圈定 (core.pid 的 listener 才算数) —— 各刷新脚本独立
    flock 可并发, 整机端口集会把别的临时核 listener 误当自己就绪, 探到的端口
    实际落在别的核上 (出口 IP 错配)。pid 不可得时退回整机端口集, 都不可得时
    逐端口 connect 试探首尾两个 (宽松但可用的最后兜底)。
    """
    if count <= 0:
        return True
    if timeout is None:
        timeout = 40 + (count // 100) * 10
    want = set(range(probe_pool, probe_pool + count))
    want_pairs = {(p, core.pid) for p in want}
    want_any = {(p, None) for p in want}
    deadline = time.time() + timeout
    while time.time() < deadline and core.poll() is None:
        have = _listening_ports()
        if have is not None:
            # 严格: 本核 pid 持有全部端口; 宽容: 端口在且无 pid 归属 (ss 无权限等)
            if want_pairs <= have or (want_any <= have and not (want & {p for p, pid in have if pid is not None})):
                return True
        else:  # 端口归属完全不可得: 逐端口 connect 试探 (首尾)
            if all(_port_open(p) for p in (probe_pool, probe_pool + count - 1)):
                return True
        time.sleep(0.4)
    return False


def _port_open(port, timeout=0.4):
    try:
        socket.create_connection(("127.0.0.1", port), timeout=timeout).close()
        return True
    except OSError:
        return False


def _reality_ok(p):
    """REALITY 数据完整性: 有 public-key 必须有 short-id (0-16 hex)。

    上游订阅存在"半截 reality"节点 (s8 批 14/255 实测), mihomo 对其报
    invalid REALITY short ID 并拒整份探活配置 —— 主探活全灭会级联成
    刷新部署残缺池。缺 short-id 的 reality 节点本就无法握手, 剔除不损失
    真实可用性。"""
    ro = p.get("reality-opts")
    if isinstance(ro, dict) and "public-key" in ro:
        sid = ro.get("short-id")
        # mihomo decodes hex into a fixed [8]byte short ID; empty is valid,
        # but odd-length/non-hex strings and values longer than 16 chars fail.
        return isinstance(sid, str) and len(sid) <= 16 and re.fullmatch(r"(?:[0-9a-fA-F]{2})*", sid) is not None
    return True


_REPO_ROOT = str(Path(__file__).resolve().parent.parent)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from core.yaml_util import (  # noqa: E402
    _Quoted,
    quote_numeric_like_strings,
    yaml_safe_dump,
)


def _numeric_like_strings(obj):
    """Wrap YAML-1.1-ambiguous / credential strings as quoted scalars."""
    return quote_numeric_like_strings(obj)


def _probe_socket(s):
    """Run the SOCKS + ip-api probe with buffered, bounded reads at every stage."""
    buf = bytearray()

    def _read_n(n: int, deadline: Optional[float] = None) -> bytes:
        while len(buf) < n:
            if deadline is not None:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    return b""
                s.settimeout(rem)
            chunk = s.recv(max(4096, n - len(buf)))
            if not chunk:
                return b""
            buf.extend(chunk)
        out = bytes(buf[:n])
        del buf[:n]
        return out

    # create_connection() only bounds connect(); without a read timeout, a
    # half-open upstream can park this worker forever during SOCKS negotiation.
    s.settimeout(SOCKS_READ_TIMEOUT)
    s.sendall(b"\x05\x01\x00")
    if _read_n(2) != b"\x05\x00":
        return None
    ipb = bytes(int(x) for x in "208.95.112.1".split("."))
    s.sendall(b"\x05\x01\x00\x01" + ipb + b"\x00\x50")
    hdr = _read_n(4)
    if len(hdr) != 4 or hdr[0] != 5 or hdr[1] != 0:
        return None
    atyp = hdr[3]
    if atyp == 1:
        if len(_read_n(6)) != 6:
            return None
    elif atyp == 4:
        if len(_read_n(18)) != 18:
            return None
    elif atyp == 3:
        ln_b = _read_n(1)
        if not ln_b or len(_read_n(ln_b[0] + 2)) != ln_b[0] + 2:
            return None
    else:
        return None
    s.sendall(b"GET /json HTTP/1.0\r\nHost: ip-api.com\r\n\r\n")
    http_deadline = time.monotonic() + HTTP_READ_TIMEOUT
    data = bytes(buf)
    buf.clear()
    while len(data) <= 8192:
        remaining = http_deadline - time.monotonic()
        if remaining <= 0:
            break
        s.settimeout(remaining)
        c = s.recv(4096)
        if not c:
            break
        data += c
    body = data.split(b"\r\n\r\n", 1)[1] if b"\r\n\r\n" in data else b""
    j = json.loads(body)
    if not isinstance(j, dict):
        return None
    query = j.get("query")
    country_code = j.get("countryCode")
    if not isinstance(query, str):
        return None
    try:
        ipaddress.ip_address(query)
    except ValueError:
        return None
    if country_code is not None:
        if not isinstance(country_code, str):
            return None
        country_code = country_code.strip()
        if not country_code:
            country_code = None
        elif not re.fullmatch(r"[A-Za-z]{2}", country_code):
            return None
        else:
            country_code = country_code.upper()
    return query, country_code


def probe_via_listeners(
    proxies,
    probe_pool: int,
    probe_dir: str,
    mode: str = "direct",
    external_controller: str = "127.0.0.1:65000",
    allow_lan: bool = None,
    max_workers: int = 50,
    extra_proxies=None,
):
    """临时 mihomo 核 + 明文 ip-api 探活, 返回 [(idx, proxy, exit_ip, country_code)] (仅活节点)。

    country_code 是 ip-api 的两字母国家码 (US/DE/...), 查不到时为 None;
    gen 区域纠偏 (gen_region_fix) 依赖它, 旧调用方按位置取前三个不受影响。
    调用方传入互不重叠的 probe_pool / probe_dir, 两个刷新脚本即可并发运行。

    extra_proxies: 只进配置、不开 listener 的辅助节点 (如 dialer-proxy 中转),
    供代理里的 `dialer-proxy: <name>` 解析, 不参与探活结果。
    """
    import yaml
    core = None
    pdir = None
    try:
        # 探活前剔除半截 reality 节点 (见 _reality_ok docstring)
        dropped_reality = [p["name"] for p in proxies if not _reality_ok(p)]
        if dropped_reality:
            print("probe: dropped %d proxies with invalid REALITY opts (e.g. %s)" % (
                len(dropped_reality), dropped_reality[0]), file=sys.stderr)
            proxies = [p for p in proxies if _reality_ok(p)]
        if not isinstance(probe_pool, int) or isinstance(probe_pool, bool) or not 1 <= probe_pool <= 65535:
            print("probe: invalid probe pool start", file=sys.stderr)
            return []
        if len(proxies) > 65536 - probe_pool:
            print("probe: probe port range exceeds TCP port capacity", file=sys.stderr)
            return []
        for seg_name, (seg_lo, seg_hi) in PROBE_POOL_SEGMENTS.items():
            if seg_lo <= probe_pool <= seg_hi and proxies and (probe_pool + len(proxies) - 1) > seg_hi:
                print("probe: port count %d exceeds allocated %s segment (%d-%d)" % (
                    len(proxies), seg_name, seg_lo, seg_hi), file=sys.stderr)
                return []
        ctrl_port = None
        if external_controller:
            try:
                _, _, pstr = str(external_controller).rpartition(":")
                ctrl_port = int(pstr)
            except (TypeError, ValueError):
                ctrl_port = None
        _want_ports = {probe_pool + i for i in range(len(proxies))}
        if ctrl_port is not None and ctrl_port in _want_ports:
            print("probe: external_controller port %d overlaps probe listeners" % ctrl_port, file=sys.stderr)
            return []
        extra_proxies = [p for p in (extra_proxies or [])
                         if p.get("name") not in {x.get("name") for x in proxies}]
        listeners = [{"name": f"probe-{i:03d}", "type": "socks", "port": probe_pool + i,
                      "listen": "127.0.0.1", "proxy": p["name"]} for i, p in enumerate(proxies)]

        # 端口段占用预检 (2026-11-23 SUB10 实证): 8 天前遗留的孤儿探活核占着
        # 39001+ 端口段, 新核 listener 端口冲突被 mihomo 静默跳过, 探活 connect
        # 连到孤儿核的旧配置 -> 假活 (s10-only 探活 16 活全是假象, 清核后 0 活)。
        # 起核前先确认段空闲, 占用即 fail-fast —— 不带着污染探活。
        # ss / /proc/net/tcp{,6} / lsof 均不可得 (_listening_ports 返回 None) 时跳过, 走宽松兜底。
        _occupied = _listening_ports()
        if _occupied is not None:
            _check_ports = set(_want_ports)
            if ctrl_port is not None and ctrl_port > 0:
                _check_ports.add(ctrl_port)
            _busy = _check_ports & {p for p, _ in _occupied}
            if _busy:
                print("probe: probe port range occupied (e.g. %d), refusing to probe "
                      "(cross-core contamination risk)" % min(_busy), file=sys.stderr)
                return []

        cfg = {"proxies": extra_proxies + list(proxies), "listeners": listeners, "mode": mode,
               "log-level": "warning", "ipv6": False,
               "external-controller": external_controller}
        if allow_lan is not None:
            cfg["allow-lan"] = allow_lan
        # probe_dir remains the caller-compatible parent location. Each invocation
        # gets a fresh 0700 child so an existing probe.yaml can never be replaced.
        parent = Path(probe_dir)
        parent.mkdir(exist_ok=True, mode=0o700)
        pdir = Path(tempfile.mkdtemp(prefix="mihomo-probe-", dir=str(parent)))
        tmp = pdir / "probe.yaml"
        fd = os.open(str(tmp), os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(yaml_safe_dump(_numeric_like_strings(cfg), allow_unicode=True, sort_keys=False))
        proc = subprocess.run([MIHOMO_BIN, "-t", "-d", str(pdir), "-f", str(tmp)],
                              capture_output=True, text=True, timeout=60)
        if "successful" not in proc.stdout + proc.stderr:
            print("probe config invalid:", proc.stdout[-300:], proc.stderr[-300:], file=sys.stderr)
            return []
        core = subprocess.Popen([MIHOMO_BIN, "-d", str(pdir), "-f", str(tmp)],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        foreign_ports = set()
        if not wait_for_listeners(core, probe_pool, len(proxies)):
            if core.poll() is not None:
                print("probe: mihomo exited prematurely (rc=%s), aborting probe" % core.returncode,
                      file=sys.stderr)
                return []
            have_now = _listening_ports()
            if have_now is not None:
                foreign_ports = {
                    p for p, pid in have_now
                    if pid is not None and pid != core.pid and p in _want_ports
                }
            print("probe listeners not all up after timeout; probing remaining sockets", file=sys.stderr)

        # 按上游 server 分组节流: 小批加密节点 (<=30, 如 SUB10 单主机 reality)
        # 严格保持并发 1 防设备数限流; HTTP/SOCKS 网关池及超大同域重试批次适度放开,
        # 避免单域 300+ 死节点全串行触发 >45m 探活悬停。
        buckets = defaultdict(list)
        for p in proxies:
            buckets[_sem_key(p)].append(p)
        _sems = {
            k: threading.Semaphore(_sem_limit_for_bucket(items, max_workers))
            for k, items in buckets.items()
        }

        def probe(i_p):
            i, p = i_p
            port = probe_pool + i
            if port in foreign_ports:
                return None
            try:
                with _sems[_sem_key(p)]:
                    with socket.create_connection(
                            ("127.0.0.1", port), timeout=SOCKS_CONNECT_TIMEOUT) as s:
                        result = _probe_socket(s)
                        if result:
                            ip, country_code = result
                            return (i, p, ip, country_code)
            except Exception:
                return None
            return None

        with ThreadPoolExecutor(max_workers=max_workers) as ex:
            return [r for r in ex.map(probe, enumerate(proxies)) if r]
    except Exception as e:
        print("probe: setup failed: %s" % e, file=sys.stderr)
        return []
    finally:
        if core is not None:
            try:
                core.terminate()
            except Exception:
                pass
            try:
                core.wait(timeout=5)
            except Exception:
                try:
                    core.kill()
                except Exception:
                    pass
                try:
                    core.wait(timeout=5)
                except Exception:
                    pass
        if pdir is not None:
            try:
                shutil.rmtree(str(pdir))
            except Exception as e:
                print("probe: cleanup of %s failed: %s" % (pdir, e), file=sys.stderr)
