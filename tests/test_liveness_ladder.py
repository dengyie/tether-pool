"""tests/test_liveness_ladder.py - 备份快检失败退出码 + 三级判活阶梯单测 (纯离线).

覆盖 2026-12-06 加固:
  1. backup_db.py quick_check 非 ok (含查询抛异常) -> return 1 + [BACKUP_FAIL] 日志;
     正常路径 return 0。
  2. node_pipeline.probe_exit_ip_ladder 三级阶梯: 短路 / 降级 / 全灭 / IP 格式校验;
     import_standalone.cmd_realize 经 np.probe_bridge_exit 消费同一阶梯。
"""
import sqlite3
import sys
import types
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))
import backup_db as bdb  # noqa: E402
import node_pipeline as np  # noqa: E402


# ---------------------------------------------------------------- 判活阶梯

def _install_ladder(monkeypatch, responses: dict, calls: list):
    """monkeypatch 阶梯网络调用: responses[url] -> 文本 (缺 URL 记 KeyError 视为失败)."""
    def fake_fetch(url, proxy_args, timeout):
        calls.append(url)
        return responses.get(url, "")
    monkeypatch.setattr(np, "_ladder_fetch", fake_fetch)


def test_ladder_first_level_success_short_circuits(monkeypatch):
    """(a) CF trace 成功 -> 返回 ip= 行 IP, 不调后两级."""
    calls = []
    _install_ladder(monkeypatch, {
        "https://cloudflare.com/cdn-cgi/trace": "fl=abc\nip=203.0.113.5\nloc=US\n",
    }, calls)
    ip = np.probe_exit_ip_ladder(["--socks5-hostname", "127.0.0.1:11053"])
    assert ip == "203.0.113.5"
    assert calls == ["https://cloudflare.com/cdn-cgi/trace"]


def test_ladder_falls_through_to_second_level(monkeypatch):
    """(a) 失败 (网络空串) -> (b) ip-api 成功 -> 不调 (c)."""
    calls = []
    _install_ladder(monkeypatch, {
        "http://ip-api.com/line/?fields=query": "198.51.100.7\n",
    }, calls)
    ip = np.probe_exit_ip_ladder([])
    assert ip == "198.51.100.7"
    assert calls == ["https://cloudflare.com/cdn-cgi/trace",
                     "http://ip-api.com/line/?fields=query"]


def test_ladder_third_level_used_when_first_two_fail(monkeypatch):
    calls = []
    _install_ladder(monkeypatch, {
        "https://api64.ipify.org": "2001:db8::1\n",
    }, calls)
    ip = np.probe_exit_ip_ladder([])
    assert ip == "2001:db8::1"
    assert len(calls) == 3


def test_ladder_all_levels_fail_returns_empty(monkeypatch):
    calls = []
    _install_ladder(monkeypatch, {}, calls)  # 全部网络失败
    assert np.probe_exit_ip_ladder([]) == ""
    assert len(calls) == 3


def test_ladder_invalid_ip_treated_as_level_failure(monkeypatch):
    """每级返回 'not-an-ip' 等非法格式 -> 视为该级失败, 降级继续."""
    calls = []
    _install_ladder(monkeypatch, {
        "https://cloudflare.com/cdn-cgi/trace": "ip=not-an-ip\n",
        "http://ip-api.com/line/?fields=query": "not-an-ip",
        "https://api64.ipify.org": "999.999.1.1",
    }, calls)
    assert np.probe_exit_ip_ladder([]) == ""
    assert len(calls) == 3


def test_ladder_invalid_then_valid_recovery(monkeypatch):
    """(a) 返回非法 IP -> 降 (b) 返回合法 IP -> 成功且不调 (c)."""
    calls = []
    _install_ladder(monkeypatch, {
        "https://cloudflare.com/cdn-cgi/trace": "ip=<redacted>\n",
        "http://ip-api.com/line/?fields=query": "203.0.113.9\n",
    }, calls)
    assert np.probe_exit_ip_ladder([]) == "203.0.113.9"
    assert len(calls) == 2


def test_valid_exit_ip_format_gate():
    assert np.valid_exit_ip("203.0.113.5") == "203.0.113.5"
    assert np.valid_exit_ip("2001:db8::1") == "2001:db8::1"
    assert np.valid_exit_ip(" 203.0.113.5\n") == "203.0.113.5"
    assert np.valid_exit_ip("not-an-ip") == ""
    assert np.valid_exit_ip("999.999.1.1") == ""
    assert np.valid_exit_ip("") == ""
    assert np.valid_exit_ip("example.com") == ""


def test_ladder_constants_order_and_timeout():
    kinds = [k for k, _ in np.LIVENESS_LADDER]
    assert kinds == ["cf_trace", "ip_api", "ipify"]
    assert np.LIVENESS_TIMEOUT == 18


def test_probe_bridge_exit_signature_compat(monkeypatch):
    """probe_bridge_exit/probe_vendor_exit 签名不变, 走阶梯 (调用方零改动)."""
    seen = {}

    def fake_fetch(url, proxy_args, timeout):
        seen["proxy_args"] = proxy_args
        seen["timeout"] = timeout
        return "" if url == np.LIVENESS_LADDER[0][1] else "203.0.113.1\n"

    monkeypatch.setattr(np, "_ladder_fetch", fake_fetch)
    assert np.probe_bridge_exit(11053) == "203.0.113.1"
    assert seen["proxy_args"] == ["--socks5-hostname", "127.0.0.1:11053"]
    assert seen["timeout"] == 18

    seen.clear()
    node = {"server": "brd.example.com", "port": 33335,
            "username": "u", "password": "p"}
    assert np.probe_vendor_exit(node) == "203.0.113.1"
    assert seen["proxy_args"][:2] == ["-x", "brd.example.com:33335"]
    assert any(a.startswith("Proxy-Authorization: Basic ") for a in seen["proxy_args"])


def test_import_standalone_realize_uses_ladder(monkeypatch, tmp_path):
    """import_standalone.cmd_realize 的判活消费 np.probe_bridge_exit (阶梯接入点)."""
    sys.path.insert(0, str(REPO / "scripts"))
    import import_standalone as ist

    group = {
        "nodes": [
            {"idx": 1, "name": "N-01", "exit_ip": "203.0.113.5"},
            {"idx": 2, "name": "N-02", "exit_ip": "203.0.113.6"},
        ],
        "bridge_ports": {"declared": "11053-11054", "realized": ""},
        "tether_name_template": "clash-{seq:03d}-g-{idx:02d}",
        "tether_seq_start": 52,
    }
    manifest = {"groups": {"g": group}}
    mpath = tmp_path / "manifest.yaml"
    mpath.write_text("groups: {}\n")
    npath = tmp_path / "nodes.yaml"
    npath.write_text("nodes: []\n")
    monkeypatch.setattr(np, "MANIFEST_PATH", mpath)
    monkeypatch.setattr(np, "NODES_YAML", npath)
    monkeypatch.setattr(np, "load_manifest", lambda: manifest)
    monkeypatch.setattr(np, "listening_ports", lambda *a, **k: {11053, 11054})

    # 端口 11053 一级即活; 端口 11054 前两级失败、第三级活 —— 都应判活
    def fake_fetch(url, proxy_args, timeout):
        port = proxy_args[1].split(":")[1]
        if port == "11053" and url == np.LIVENESS_LADDER[0][1]:
            return "ip=203.0.113.5\n"
        if port == "11054" and url == np.LIVENESS_LADDER[2][1]:
            return "203.0.113.6\n"
        return ""

    monkeypatch.setattr(np, "_ladder_fetch", fake_fetch)

    class A:
        group = "g"
        workers = 2

    rc = ist.cmd_realize(A())
    assert rc == 0
    assert group["bridge_ports"]["realized"] == "11053-11054"
    assert group["import_audit"]["alive"] == 2


# ---------------------------------------------------------------- backup_db

class _FakeCursor:
    def __init__(self, rows):
        self._rows = rows

    def fetchone(self):
        return self._rows


class _FakeConn:
    """sqlite3.connect 替身: 按路径区分 VACUUM 源/快检目标/checkpoint 源."""

    def __init__(self, factory, path):
        self._factory = factory
        self._path = path
        self.executed = []
        self.closed = False

    def execute(self, sql, *args):
        self.executed.append(sql)
        if "VACUUM INTO" in sql:
            target = args[0][0] if args else ""
            Path(target).write_bytes(b"sqlite-fake-snapshot")
            return _FakeCursor(())
        if "quick_check" in sql:
            return _FakeCursor((self._factory.quick_result,))
        return _FakeCursor(("ok",))

    def close(self):
        self.closed = True


def _install_fake_sqlite(monkeypatch, quick_result):
    state = types.SimpleNamespace(quick_result=quick_result, connects=[])

    def fake_connect(path, *a, **k):
        conn = _FakeConn(state, str(path))
        state.connects.append((str(path), conn))
        return conn

    fake_mod = types.SimpleNamespace(connect=fake_connect, Error=sqlite3.Error)
    monkeypatch.setattr(bdb, "sqlite3", fake_mod)
    return state


def _run_backup(tmp_path, monkeypatch, quick_result):
    root = tmp_path / "pool"
    (root / "data").mkdir(parents=True)
    (root / "data" / "ip_pool.db").write_bytes(b"prod-db")
    monkeypatch.setattr(sys, "argv", ["backup_db.py", "--root", str(root)])
    _install_fake_sqlite(monkeypatch, quick_result)
    rc = bdb.main()
    log_text = (root / "logs" / "backup_db.log").read_text(encoding="utf-8")
    return rc, log_text, root


def test_backup_quick_check_fail_returns_1_with_marker(tmp_path, monkeypatch):
    rc, log_text, root = _run_backup(tmp_path, monkeypatch, quick_result="corrupt")
    assert rc == 1
    assert "[BACKUP_FAIL]" in log_text
    assert "quick_check=corrupt" in log_text
    # 失败时不轮转: 既有恢复点不被删
    snaps = list((root / "data" / "snapshots" / "daily").glob("ip_pool-*.db"))
    assert len(snaps) == 1


def test_backup_quick_check_exception_returns_1_with_marker(tmp_path, monkeypatch):
    """quick_check 查询本身抛异常 -> chk='error: ...' -> 同样 [BACKUP_FAIL] + return 1."""
    root = tmp_path / "pool"
    (root / "data").mkdir(parents=True)
    (root / "data" / "ip_pool.db").write_bytes(b"prod-db")
    monkeypatch.setattr(sys, "argv", ["backup_db.py", "--root", str(root)])

    def fake_connect(path, *a, **k):
        if "snapshots" in str(path):
            raise sqlite3.OperationalError("unable to open database file")
        return _FakeConn(types.SimpleNamespace(quick_result="ok"), str(path))

    monkeypatch.setattr(bdb, "sqlite3",
                        types.SimpleNamespace(connect=fake_connect, Error=sqlite3.Error))
    rc = bdb.main()
    log_text = (root / "logs" / "backup_db.log").read_text(encoding="utf-8")
    assert rc == 1
    assert "[BACKUP_FAIL]" in log_text
    assert "error:" in log_text


def test_backup_quick_check_ok_returns_0(tmp_path, monkeypatch):
    rc, log_text, root = _run_backup(tmp_path, monkeypatch, quick_result="ok")
    assert rc == 0
    assert "[BACKUP_FAIL]" not in log_text
    assert "backup ok" in log_text
    assert "quick_check=ok" in log_text


def test_backup_db_missing_returns_1(tmp_path, monkeypatch):
    root = tmp_path / "pool"
    (root / "data").mkdir(parents=True)
    monkeypatch.setattr(sys, "argv", ["backup_db.py", "--root", str(root)])
    assert bdb.main() == 1
