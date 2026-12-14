"""tests/test_bridge_probe_isolation.py - 探活段隔离与 /proc/net/tcp 回退探测单测。"""
import inspect
import os
import socket
import subprocess
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import bridge_probe  # noqa: E402
import pigeonw_pool_refresh as pigeonw  # noqa: E402
import skyward_pool_refresh as skyward  # noqa: E402
import sub_pool_refresh as sub  # noqa: E402
import teleapi_pool_refresh as teleapi  # noqa: E402


EXPECTED_SEGMENTS = {
    "sub": (61001, 64999),
    "pigeonw": (30701, 30899),
    "skyward": (30901, 31099),
    "teleapi": (31101, 32760),
}


def test_probe_pool_values_match_segments():
    assert bridge_probe.PROBE_POOL_SEGMENTS == EXPECTED_SEGMENTS
    mods = {
        "sub": sub,
        "pigeonw": pigeonw,
        "skyward": skyward,
        "teleapi": teleapi,
    }
    for name, mod in mods.items():
        seg_start, seg_end = bridge_probe.PROBE_POOL_SEGMENTS[name]
        assert seg_start < seg_end
        assert mod.PROBE_POOL == seg_start, f"{name}.PROBE_POOL={mod.PROBE_POOL} != {seg_start}"


def test_probe_pool_segments_disjoint_from_each_other_bridge_and_ephemeral_ports():
    listener_bridge_range = set(range(11000, 30000))
    ephemeral_range = set(range(32768, 61000))
    seen_ports = set()
    for name, (start, end) in bridge_probe.PROBE_POOL_SEGMENTS.items():
        seg = set(range(start, end + 1))
        overlap_with_other = seen_ports & seg
        assert not overlap_with_other, f"{name} overlaps other probe segments: {sorted(overlap_with_other)[:5]}"
        seen_ports |= seg

        overlap_with_bridge = seg & listener_bridge_range
        assert not overlap_with_bridge, (
            f"{name} probe segment {start}-{end} overlaps listener bridge ports 11000..29999"
        )

        overlap_with_ephemeral = seg & ephemeral_range
        assert not overlap_with_ephemeral, (
            f"{name} probe segment {start}-{end} overlaps ephemeral range 32768..60999"
        )

        for mod_name, mod in (("sub", sub), ("pigeonw", pigeonw), ("skyward", skyward), ("teleapi", teleapi)):
            mod_range = set(range(mod.BASE_PORT, mod.MAX_PORT + 1))
            overlap_live = seg & mod_range
            assert not overlap_live, (
                f"{name} probe segment {start}-{end} overlaps {mod_name} live ports "
                f"{mod.BASE_PORT}-{mod.MAX_PORT}: {sorted(overlap_live)[:5]}"
            )


def test_default_external_controller_port_outside_ephemeral_range():
    sig = inspect.signature(bridge_probe.probe_via_listeners)
    default_ec = sig.parameters["external_controller"].default
    assert default_ec == "127.0.0.1:65000"
    ec_port = int(default_ec.rsplit(":", 1)[1])
    assert ec_port not in range(32768, 61000)
    assert ec_port not in range(11000, 30000)
    for start, end in bridge_probe.PROBE_POOL_SEGMENTS.values():
        assert not (start <= ec_port <= end)


def test_parse_proc_net_tcp_parses_listen_0a_and_ignores_established_01():
    # 0xEE49 = 61001, 0x7531 = 30001, 0x7725 = 30501, 0x7919 = 31001
    text = """  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode
   0: 0100007F:EE49 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 101001 1 00000000 100 0 0 10 0
   1: 0100007F:7531 0100007F:C350 01 00000000:00000000 00:00000000 00000000     0        0 101002 1 00000000 20 4 30 10 -1
   2: 00000000000000000000000000000000:7725 00000000000000000000000000000000:0000 0A 00000000:00000000 00:00000000 00000000 0 0 101003 1 00000000 100 0 0 10 0
   3: 0100007F:7919 00000000:0000 06 00000000:00000000 00:00000000 00000000     0        0 101004 1 00000000
   4: malformed_line_without_columns
"""
    got = bridge_probe._parse_proc_net_tcp(text)
    assert got == {(61001, "101001"), (30501, "101003")}


def test_proc_inode_to_pid_and_proc_listening_ports(tmp_path, monkeypatch):
    proc_root = tmp_path / "proc"
    (proc_root / "4242" / "fd").mkdir(parents=True)
    (proc_root / "4242" / "fd" / "10").symlink_to("socket:[101001]")
    (proc_root / "4242" / "fd" / "11").symlink_to("/dev/null")
    (proc_root / "notapid" / "fd").mkdir(parents=True)
    (proc_root / "notapid" / "fd" / "1").symlink_to("socket:[999999]")

    tcp_file = tmp_path / "tcp"
    tcp_file.write_text(
        "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
        "   0: 0100007F:7531 00000000:0000 0A 00000000:00000000 00:00000000 00000000 0 0 101001 1\n"
        "   1: 0100007F:7532 00000000:0000 0A 00000000:00000000 00:00000000 00000000 0 0 202002 1\n",
        encoding="utf-8",
    )
    missing_tcp6 = tmp_path / "tcp6_missing"

    monkeypatch.setattr(bridge_probe, "_PROC_ROOT", str(proc_root))
    monkeypatch.setattr(bridge_probe, "_PROC_NET_TCP_PATHS", (str(tcp_file), str(missing_tcp6)))

    assert bridge_probe._proc_inode_to_pid() == {"101001": 4242}
    assert bridge_probe._proc_listening_ports() == {(30001, 4242), (30002, None)}

    # Neither /proc/net/tcp nor /proc/net/tcp6 readable -> None
    monkeypatch.setattr(
        bridge_probe,
        "_PROC_NET_TCP_PATHS",
        (str(tmp_path / "missing_tcp"), str(missing_tcp6)),
    )
    assert bridge_probe._proc_listening_ports() is None


def test_listening_ports_uses_proc_when_ss_missing(monkeypatch):
    calls = []

    def fake_run(cmd, *args, **kwargs):
        calls.append(cmd[0])
        if cmd[0] == "ss":
            raise FileNotFoundError("ss not installed")
        raise AssertionError(f"unexpected subprocess call: {cmd}")

    monkeypatch.setattr(bridge_probe.subprocess, "run", fake_run)
    monkeypatch.setattr(bridge_probe, "_proc_listening_ports", lambda: {(30001, 777)})

    assert bridge_probe._listening_ports() == {(30001, 777)}
    assert calls == ["ss"]


def test_listening_ports_falls_back_to_lsof_when_ss_and_proc_unavailable(monkeypatch):
    def fake_run(cmd, *args, **kwargs):
        if cmd[0] == "ss":
            raise FileNotFoundError("ss not installed")
        if cmd[0] == "lsof":
            return subprocess.CompletedProcess(
                cmd,
                0,
                stdout=(
                    "COMMAND   PID USER   FD   TYPE DEVICE SIZE/OFF NODE NAME\n"
                    "mihomo   888 mango   18u  IPv4 0x1    0t0      TCP 127.0.0.1:30501 (LISTEN)\n"
                ),
                stderr="",
            )
        raise AssertionError(f"unexpected cmd: {cmd}")

    monkeypatch.setattr(bridge_probe.subprocess, "run", fake_run)
    monkeypatch.setattr(bridge_probe, "_proc_listening_ports", lambda: None)
    assert bridge_probe._listening_ports() == {(30501, 888)}

    # All three unavailable -> None
    def all_fail(cmd, *args, **kwargs):
        raise FileNotFoundError(cmd[0])

    monkeypatch.setattr(bridge_probe.subprocess, "run", all_fail)
    assert bridge_probe._listening_ports() is None


def test_probe_via_listeners_fails_fast_when_proc_reports_occupied_port(monkeypatch, tmp_path):
    """ss 缺失但 /proc/net/tcp 报告探活段端口被占时, 必须 fail-fast 返回 [] 且不得起 mihomo Popen。"""
    fake_bin = tmp_path / "fake-mihomo"
    fake_bin.write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
    os.chmod(fake_bin, 0o755)
    monkeypatch.setattr(bridge_probe, "MIHOMO_BIN", str(fake_bin))

    popen_called = []
    run_cmds = []

    def fake_run(cmd, *args, **kwargs):
        run_cmds.append(cmd)
        if cmd[0] == "ss":
            raise FileNotFoundError("ss not installed")
        raise AssertionError(f"unexpected subprocess.run: {cmd}")

    def fail_popen(*args, **kwargs):
        popen_called.append((args, kwargs))
        raise AssertionError("Popen must not be called when probe port range is occupied")

    monkeypatch.setattr(bridge_probe.subprocess, "run", fake_run)
    monkeypatch.setattr(bridge_probe.subprocess, "Popen", fail_popen)
    monkeypatch.setattr(bridge_probe, "_proc_listening_ports", lambda: {(30702, 9999)})

    proxies = [
        {"name": "p1", "type": "socks5", "server": "1.2.3.4", "port": 1001},
        {"name": "p2", "type": "socks5", "server": "1.2.3.5", "port": 1002},
    ]
    got = bridge_probe.probe_via_listeners(proxies, 30701, str(tmp_path / "probe"))
    assert got == []
    assert popen_called == []
    assert run_cmds == [["ss", "-tlnp"]]


def test_probe_socket_has_timeout_during_socks_handshake(monkeypatch):
    """A half-open SOCKS upstream must not park a refresh worker forever."""
    client, server = socket.socketpair()
    monkeypatch.setattr(bridge_probe, "SOCKS_READ_TIMEOUT", 0.05)

    def run_probe():
        try:
            bridge_probe._probe_socket(client)
        except socket.timeout:
            pass

    worker = threading.Thread(target=run_probe, daemon=True)
    worker.start()
    worker.join(timeout=0.5)
    client.close()
    server.close()
    assert not worker.is_alive()


def test_sem_limit_for_bucket_balances_http_small_reality_and_large_domains():
    # Small buckets (<= 30), regardless of protocol (e.g. socks5 / vless), stay strictly 1
    small_socks = [{"name": f"s-{i}", "type": "socks5", "server": f"x{i}.e.yuetong.online"} for i in range(2)]
    assert bridge_probe._sem_key(small_socks[0]) == "yuetong.online"
    assert bridge_probe._sem_limit_for_bucket(small_socks, max_workers=3) == 1
    small_vless = [{"name": f"v-{i}", "type": "vless", "server": "1.2.3.4"} for i in range(17)]
    assert bridge_probe._sem_key(small_vless[0]) == "1.2.3.4"
    assert bridge_probe._sem_limit_for_bucket(small_vless, max_workers=50) == 1

    # Huge HTTP / SOCKS5 proxy gateway pool (e.g. superproxy.io 166 entries) scales up to 8
    http_pool = [{"name": f"h-{i}", "type": "http", "server": f"s{i}.superproxy.io"} for i in range(166)]
    assert bridge_probe._sem_key(http_pool[0]) == "superproxy.io"
    assert bridge_probe._sem_limit_for_bucket(http_pool, max_workers=50) == 8

    # Huge VLESS apex-domain bucket (> 30) scales gently to avoid multi-hour retry stalls
    large_vless = [{"name": f"lv-{i}", "type": "vless", "server": f"n{i}.big.example"} for i in range(180)]
    assert bridge_probe._sem_limit_for_bucket(large_vless, max_workers=50) == 6
    medium_vless = [{"name": f"mv-{i}", "type": "vless", "server": f"n{i}.med.example"} for i in range(60)]
    assert bridge_probe._sem_limit_for_bucket(medium_vless, max_workers=50) == 2
