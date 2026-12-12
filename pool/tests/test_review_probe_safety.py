"""Regression tests for bridge probe credential and input safety."""
import json
import socket
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import bridge_probe  # noqa: E402


PROXY = {"name": "secret-node", "type": "socks5", "server": "proxy.example", "port": 1080,
         "password": "sensitive-credential"}


def _setup(monkeypatch, tmp_path, *, validate=None, popen=None, wait=None):
    monkeypatch.setattr(bridge_probe, "_listening_ports", lambda: set())
    monkeypatch.setattr(bridge_probe.subprocess, "run", validate or (lambda *a, **k:
                        bridge_probe.subprocess.CompletedProcess(a[0], 0, "successful", "")))
    if popen:
        monkeypatch.setattr(bridge_probe.subprocess, "Popen", popen)
    if wait:
        monkeypatch.setattr(bridge_probe, "wait_for_listeners", wait)
    monkeypatch.setattr(bridge_probe, "MIHOMO_BIN", "/fake/mihomo")
    return str(tmp_path / "probe-parent")


def test_validation_rejection_removes_credentials_and_uses_private_unique_run_dir(monkeypatch, tmp_path):
    parent = tmp_path / "probe-parent"
    parent.mkdir()
    planted = parent / "probe.yaml"
    planted.write_text("attacker-owned")
    monkeypatch.setattr(bridge_probe.subprocess, "run", lambda *a, **k:
                        bridge_probe.subprocess.CompletedProcess(a[0], 1, "invalid", ""))
    monkeypatch.setattr(bridge_probe, "_listening_ports", lambda: set())
    monkeypatch.setattr(bridge_probe, "MIHOMO_BIN", "/fake/mihomo")

    assert bridge_probe.probe_via_listeners([PROXY], 39801, str(parent)) == []
    assert planted.read_text() == "attacker-owned"
    assert list(parent.iterdir()) == [planted]


def test_validation_timeout_cleans_credentials(monkeypatch, tmp_path):
    parent = _setup(monkeypatch, tmp_path, validate=lambda *a, **k: (_ for _ in ()).throw(TimeoutError()))
    assert bridge_probe.probe_via_listeners([PROXY], 39801, parent) == []
    assert list(Path(parent).iterdir()) == []


def test_popen_failure_cleans_credentials(monkeypatch, tmp_path):
    parent = _setup(monkeypatch, tmp_path, popen=lambda *a, **k: (_ for _ in ()).throw(OSError("spawn")))
    assert bridge_probe.probe_via_listeners([PROXY], 39801, parent) == []
    assert list(Path(parent).iterdir()) == []


def test_wait_error_terminates_kills_waits_and_cleans_credentials(monkeypatch, tmp_path):
    class Core:
        pid = 123
        calls = []
        def terminate(self): self.calls.append("terminate")
        def kill(self): self.calls.append("kill")
        def wait(self, timeout=None):
            self.calls.append("wait")
            if len(self.calls) == 2:
                raise OSError("wait failed")
    core = Core()
    parent = _setup(monkeypatch, tmp_path, popen=lambda *a, **k: core)
    monkeypatch.setattr(bridge_probe, "wait_for_listeners",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("wait listeners")))
    assert bridge_probe.probe_via_listeners([PROXY], 39801, parent) == []
    assert core.calls == ["terminate", "wait", "kill", "wait"]
    assert list(Path(parent).iterdir()) == []


def test_socket_is_closed_after_probe(monkeypatch, tmp_path):
    client, server = socket.socketpair()
    seen = []
    class SocketProxy:
        def __enter__(self): return client
        def __exit__(self, *args): client.close()
    monkeypatch.setattr(bridge_probe.socket, "create_connection", lambda *a, **k: SocketProxy())
    monkeypatch.setattr(bridge_probe, "_probe_socket", lambda s: seen.append(s) or None)
    monkeypatch.setattr(bridge_probe, "_listening_ports", lambda: set())
    monkeypatch.setattr(bridge_probe.subprocess, "run", lambda *a, **k:
                        bridge_probe.subprocess.CompletedProcess(a[0], 0, "successful", ""))
    monkeypatch.setattr(bridge_probe, "MIHOMO_BIN", "/fake/mihomo")
    monkeypatch.setattr(bridge_probe.subprocess, "Popen", lambda *a, **k: type(
        "Core", (), {"pid": 123, "terminate": lambda self: None,
                     "wait": lambda self, timeout=None: None})())
    monkeypatch.setattr(bridge_probe, "wait_for_listeners", lambda *a, **k: True)
    parent = str(tmp_path / "probe-parent")
    assert bridge_probe.probe_via_listeners([PROXY], 39801, parent) == []
    assert seen == [client]
    assert client.fileno() == -1
    server.close()


def test_probe_segment_capacity_validation(monkeypatch, tmp_path):
    parent = _setup(monkeypatch, tmp_path)
    proxies = [dict(PROXY, name=f"n{i}") for i in range(2)]
    assert bridge_probe.probe_via_listeners(proxies, 65535, parent) == []
    assert bridge_probe.probe_via_listeners(proxies, 0, parent) == []
    assert not Path(parent).exists()


def test_probe_accepts_valid_custom_port(monkeypatch, tmp_path):
    parent = _setup(monkeypatch, tmp_path)
    starts = []
    class Core:
        pid = 123
        def terminate(self): pass
        def wait(self, timeout=None): pass
    monkeypatch.setattr(bridge_probe.subprocess, "Popen", lambda cmd, **kw: starts.append(cmd) or Core())
    monkeypatch.setattr(bridge_probe, "wait_for_listeners", lambda *a, **k: True)
    monkeypatch.setattr(bridge_probe, "_probe_socket", lambda s: None)
    assert bridge_probe.probe_via_listeners([PROXY], 50000, parent) == []
    assert starts and "/50000" not in starts[0]
    assert starts[0][-1].endswith("probe.yaml")
    assert list(Path(parent).iterdir()) == []


def test_reality_short_id_requires_even_hex_and_allows_explicit_empty():
    def node(sid):
        return {"reality-opts": {"public-key": "key", "short-id": sid}}
    assert bridge_probe._reality_ok(node("")) is True
    assert bridge_probe._reality_ok(node("a")) is False
    assert bridge_probe._reality_ok(node("zz")) is False
    assert bridge_probe._reality_ok(node("0123456789abcdef")) is True


def test_probe_socket_rejects_non_ip_query_and_non_alpha2_country(monkeypatch):
    class Response:
        def __init__(self, body): self.body = body; self.stage = 0
        def settimeout(self, _): pass
        def sendall(self, _): pass
        def recv(self, _):
            self.stage += 1
            if self.stage == 1: return b"\x05\x00"
            if self.stage == 2: return b"\x05\x00\x00\x01\x01\x02\x03\x04\x00\x50"
            if self.stage == 3: return b"HTTP/1.0 200 OK\r\n\r\n" + self.body
            return b""
    for payload in ({"query": "not-an-ip", "countryCode": "US"},
                    {"query": "1.2.3.4", "countryCode": "USA"},
                    {"query": "1.2.3.4", "countryCode": "1!"}):
        assert bridge_probe._probe_socket(Response(json.dumps(payload).encode())) is None
    assert bridge_probe._probe_socket(Response(b'{"query":"2001:db8::1","countryCode":"us"}')) == ("2001:db8::1", "US")
