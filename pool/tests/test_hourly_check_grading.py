"""2026-12-06 巡检分级 + CONN_RESTART 收敛 + service 参数校验 回归测试.

覆盖 scripts/hourly_conn_check.py 的:
  - 慢性告警分级: 同一链连续 >=6 轮非 OK 标 [CRITICAL]; 全灭 rc=2 /
    多数链降级 (>=半数) rc=1 / 个别链降级 rc=1
  - CONN_RESTART 收敛: 只重启判坏链对应的单个程序/单元; still-bad 不写
    LAST_RESTART、STATE 只保留 still-bad 名单 (升级判断可见「重启无效」)
与 api/server.py list_service_allocations 的 service strip + 空串 422。

脚本以系统 python3 运行 (无 pydantic), 这里用 importlib 按路径加载;
POOLS/DB/STATE 等常量与探针函数全部 monkeypatch 到 tmp_path, 不触真实环境。
2 池 + 网关 = 3 链的小世界, 阈值按 total_chains 动态推导, 与生产 6 链同公式。
"""
import importlib.util
import json
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "hourly_conn_check.py"

POOLS = [("pa", "tags LIKE '%pa%'"), ("pb", "tags LIKE '%pb%'")]


def _load_script():
    spec = importlib.util.spec_from_file_location("hourly_conn_check_under_test", SCRIPT_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _probe_fail(ip, port, region, region_check=True):
    return False, "timeout"


def _probe_ok(ip, port, region, region_check=True):
    return True, "203.0.113.9/US"


def _probe_pa_down(ip, port, region, region_check=True):
    """仅 pa 池 (ports 10000-10004) 判坏, pb 与网关正常 —— 单链故障小世界。"""
    return (False, "timeout") if port < 10005 else (True, "203.0.113.9/US")


@pytest.fixture
def script_env(tmp_path, monkeypatch):
    mod = _load_script()
    db = tmp_path / "ip_pool.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE nodes (name TEXT, port INTEGER, region TEXT, "
                 "exit_ip TEXT, status TEXT, host TEXT, tags TEXT)")
    for pool, base in (("pa", 10000), ("pb", 10005)):
        for i in range(5):
            conn.execute("INSERT INTO nodes VALUES (?,?,?,?,?,?,?)",
                         (f"{pool}-node-{i}", base + i, "us", "203.0.113.1",
                          "healthy", "127.0.0.1", pool))
    conn.commit()
    conn.close()
    monkeypatch.setattr(mod, "DB", str(db))
    monkeypatch.setattr(mod, "POOLS", list(POOLS))
    monkeypatch.setattr(mod, "STATE", str(tmp_path / "state"))
    monkeypatch.setattr(mod, "FAIL_DETAIL", str(tmp_path / "fail_detail"))
    monkeypatch.setattr(mod, "LAST_RESTART", str(tmp_path / "last_restart"))
    monkeypatch.setattr(mod, "RESTART_LOCK", str(tmp_path / "restart.lock"))
    monkeypatch.setattr(mod, "STREAK", str(tmp_path / "streaks"))
    # 探测重试 / 重启复验的 sleep 全部短路, 测试秒级完成
    monkeypatch.setattr(time, "sleep", lambda *_: None)
    return mod, tmp_path


def test_six_consecutive_fail_rounds_mark_critical(script_env, monkeypatch, capsys):
    """同一链连续 6 轮非 OK -> 文案出现 [CRITICAL]; 前 5 轮不标。"""
    mod, tmp_path = script_env
    monkeypatch.setattr(mod, "socks5_probe", _probe_pa_down)
    monkeypatch.setattr(mod, "gateway_probe", lambda: 3)
    # 预写最近重启时间戳 -> 重启分支被限频跳过, 聚焦分级文案
    (tmp_path / "last_restart").write_text(str(time.time()))

    for round_no in range(1, 9):
        rc = mod.main()
        err = capsys.readouterr().err
        if round_no == 1:
            assert rc == 0
            assert "[HOURLY_CONN_WARN]" in err
        else:
            assert rc == 1
            assert "[HOURLY_CONN_FAIL]" in err
            assert "SEVERITY=PARTIAL(1/3)" in err
        if round_no >= 6:
            assert f"[CRITICAL x{round_no}r]" in err
            assert "[CRITICAL] chronic={'pa':" in err
        else:
            assert "[CRITICAL]" not in err
    streaks = json.loads((tmp_path / "streaks").read_text())
    assert streaks == {"pa": 8}
    # 两轮确认名单持续保留
    assert (tmp_path / "state").read_text().split() == ["pa"]


def test_all_down_rc2_and_majority_rc1(script_env, monkeypatch, capsys):
    """全灭 (3/3 链) -> rc=2 + ALL_DOWN 文案; 多数降级 (2/3) -> rc=1 + MAJORITY 文案。"""
    mod, tmp_path = script_env
    (tmp_path / "last_restart").write_text(str(time.time()))  # 限频跳过重启分支

    # 全灭: 两池 + 网关全非 OK
    monkeypatch.setattr(mod, "socks5_probe", _probe_fail)
    monkeypatch.setattr(mod, "gateway_probe", lambda: 0)
    mod.main()  # round 1 -> WARN
    capsys.readouterr()
    rc = mod.main()  # round 2 -> persistent 全灭
    err = capsys.readouterr().err
    assert rc == 2
    assert "SEVERITY=ALL_DOWN(3/3)" in err

    # 多数降级: 1/2 池 + 网关 = 2/3 链非 OK
    (tmp_path / "streaks").unlink()
    (tmp_path / "state").unlink()

    def _probe_pa_only(ip, port, region, region_check=True):
        return (False, "timeout") if port < 10005 else (True, "203.0.113.9/US")

    monkeypatch.setattr(mod, "socks5_probe", _probe_pa_only)
    mod.main()  # round 1 -> WARN
    capsys.readouterr()
    rc = mod.main()  # round 2 -> persistent 多数降级
    err = capsys.readouterr().err
    assert rc == 1
    assert "SEVERITY=MAJORITY_DEGRADED(2/3)" in err


def test_restart_single_unit_and_still_bad_keeps_state(script_env, monkeypatch, capsys):
    """重启收敛: 只 supervisorctl restart 判坏链的单个程序 (绝不连带 api/gateway);
    still-bad 时不更新 LAST_RESTART、STATE 保留 still-bad 名单。"""
    mod, tmp_path = script_env
    # The subprocess mock below models the container supervisor branch. GitHub
    # runners may expose /run/systemd/system, so pin the branch instead of
    # letting the host's init system choose a different command set.
    monkeypatch.setattr(mod, "_IN_CONTAINER", True)
    monkeypatch.setattr(mod, "socks5_probe", _probe_pa_down)
    monkeypatch.setattr(mod, "gateway_probe", lambda: 3)
    (tmp_path / "last_restart").write_text("0.0")  # 久远 -> 允许重启
    calls = []

    def fake_run(args, **kwargs):
        calls.append(list(args))
        return SimpleNamespace(stdout="RUNNING")

    monkeypatch.setattr(mod, "subprocess", SimpleNamespace(run=fake_run))
    mod.main()  # round 1 -> WARN (落 STATE + FAIL_DETAIL)
    capsys.readouterr()
    calls.clear()
    rc = mod.main()  # round 2 -> persistent -> CONN_RESTART
    err = capsys.readouterr().err

    restarts = [c for c in calls if c[:2] == ["supervisorctl", "restart"]]
    assert restarts == [["supervisorctl", "restart", "ip-pool-dynamic-sub-bridge"]]
    assert "still-bad" in err and "[CONN_RESTART]" in err
    # still-bad: 限频时间戳不被无效重启续期
    assert (tmp_path / "last_restart").read_text() == "0.0"
    # still-bad: STATE 保留, 升级判断可见「重启无效」
    assert (tmp_path / "state").read_text().split() == ["pa"]
    assert rc == 1


def test_restart_effective_writes_timestamp_and_clears_state(script_env, monkeypatch, capsys):
    """重启有效: 写 LAST_RESTART + 清 STATE + rc=0 (既有行为不回退)。"""
    mod, tmp_path = script_env
    # Keep this test on the same supervisor branch as its subprocess mock;
    # production restart selection remains host-detected in the script.
    monkeypatch.setattr(mod, "_IN_CONTAINER", True)
    monkeypatch.setattr(mod, "gateway_probe", lambda: 3)
    (tmp_path / "last_restart").write_text("0.0")
    restarted_flag = []

    def _probe_until_restart(ip, port, region, region_check=True):
        if restarted_flag:
            return True, "203.0.113.9/US"
        return False, "timeout"

    def fake_run(args, **kwargs):
        if args[:2] == ["supervisorctl", "restart"]:
            restarted_flag.append(True)
        return SimpleNamespace(stdout="RUNNING")

    monkeypatch.setattr(mod, "subprocess", SimpleNamespace(run=fake_run))
    monkeypatch.setattr(mod, "socks5_probe", _probe_until_restart)
    mod.main()  # round 1 -> WARN
    capsys.readouterr()
    rc = mod.main()  # round 2 -> restart 后复验通过
    err = capsys.readouterr().err
    assert "verify=ok" in err
    assert float((tmp_path / "last_restart").read_text()) > 0
    assert not (tmp_path / "state").exists()
    assert rc == 0


def test_list_service_allocations_blank_service_422(monkeypatch):
    """/v1/allocation/accounts 的 query service strip 后为空 -> 422; 正常值不受影响。"""
    import api.server
    from starlette.testclient import TestClient

    monkeypatch.setattr(api.server, "API_TOKEN", "")
    monkeypatch.setattr(api.server, "SERVICE_TOKENS", {})
    client = TestClient(api.server.app)
    for raw in ("", "%20", "%20%20"):
        resp = client.get(f"/v1/allocation/accounts?service={raw}")
        assert resp.status_code == 422, (raw, resp.status_code, resp.text)
    resp = client.get("/v1/allocation/accounts?service=zcode-hub")
    assert resp.status_code == 200


def test_optional_retired_pool_zero_configured_skips_without_alarm(script_env, monkeypatch, capsys):
    """Optional retired pools (skyward/pigeonw) with 0 non-disabled nodes skip cleanly without alarm."""
    mod, tmp_path = script_env
    monkeypatch.setattr(
        mod,
        "POOLS",
        [("pa", "tags LIKE '%pa%'"), ("skyward", "tags LIKE '%skyward%'"), ("pigeonw", "tags LIKE '%pigeonw%'")],
    )
    monkeypatch.setattr(mod, "socks5_probe", _probe_ok)
    monkeypatch.setattr(mod, "gateway_probe", lambda: 3)
    (tmp_path / "streaks").write_text(json.dumps({"skyward": 20, "pigeonw": 20}))

    rc = mod.main()
    out = capsys.readouterr().out
    assert rc == 0
    assert "[HOURLY_CONN_OK]" in out
    assert "skyward: SKIP(0-configured)" in out
    assert "pigeonw: SKIP(0-configured)" in out
    assert json.loads((tmp_path / "streaks").read_text()) == {}

    # Core pool with 0 configured nodes still alarms.
    monkeypatch.setattr(mod, "POOLS", [("pa", "tags LIKE '%missing%'"), ("pb", "tags LIKE '%pb%'")])
    rc1 = mod.main()
    err1 = capsys.readouterr().err
    assert rc1 == 0
    assert "pa: NO-HEALTHY-NODES" in err1
    rc2 = mod.main()
    err2 = capsys.readouterr().err
    assert rc2 == 1
    assert "SEVERITY=MAJORITY_DEGRADED(1/3)" not in err2
    assert "SEVERITY=PARTIAL(1/3)" in err2
