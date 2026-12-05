"""tests/test_refresh_skip_escalate.py - 刷新链 busy-SKIP 兜底 (升级机制) 回归。

背景: 四条刷新链共享 bridge-writer 写锁, 锁域收缩 (2026-12-05, 对齐
sub_pool_refresh 模板) 后 pigeonw/skyward/teleapi 在「落盘前一刻」才取锁。
busy-SKIP 旧版只打日志退出 (pigeonw 返回 0), 若写锁长期被占该链永远不刷新。
新增 refresh_common.note_skip_and_maybe_escalate: 连续 SKIP >= 3 轮升级为
阻塞等锁兜底 (wait_timeout=900); 成功落盘后 clear_skip_state 清零。
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.refresh_common import (  # noqa: E402
    SKIP_ESCALATE_AFTER, SKIP_STATE_DIR, backup_with_rotation,
    clear_skip_state, note_skip_and_maybe_escalate)

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


# ---------------------------------------------------------------- 计数与阈值
def test_skip_below_threshold_returns_false(tmp_path, capsys):
    """连续 1/2 次返回 False (照常 SKIP 退出), 不打升级标记。"""
    sd = tmp_path / "skip_state"
    assert note_skip_and_maybe_escalate("pigeonw", sd) is False
    assert note_skip_and_maybe_escalate("pigeonw", sd) is False
    err = capsys.readouterr().err
    assert "[SKIP_ESCALATE]" not in err
    assert f"1/{SKIP_ESCALATE_AFTER}" in err


def test_third_consecutive_skip_escalates(tmp_path, capsys):
    """第 3 次返回 True 且打 [SKIP_ESCALATE] 标记日志。"""
    sd = tmp_path
    note_skip_and_maybe_escalate("pigeonw", sd)
    note_skip_and_maybe_escalate("pigeonw", sd)
    capsys.readouterr()
    assert note_skip_and_maybe_escalate("pigeonw", sd) is True
    err = capsys.readouterr().err
    assert "[SKIP_ESCALATE]" in err
    assert "pigeonw" in err


def test_clear_skip_state_resets_counter(tmp_path, capsys):
    """成功落盘后清零: 清零后重新计数 (第 1 次不再升级)。"""
    sd = tmp_path
    results = [note_skip_and_maybe_escalate("skyward", sd) for _ in range(SKIP_ESCALATE_AFTER)]
    assert results == [False, False, True]
    clear_skip_state("skyward", sd)
    capsys.readouterr()
    assert note_skip_and_maybe_escalate("skyward", sd) is False  # 重新从 1 计数
    assert "[SKIP_ESCALATE]" not in capsys.readouterr().err


def test_clear_skip_state_idempotent_when_absent(tmp_path):
    """无状态文件时清零不抛栈 (成功路径无 SKIP 历史是常态)。"""
    clear_skip_state("skyward", tmp_path)


def test_chains_counted_independently(tmp_path):
    """pigeonw 连续 2 次 SKIP 不影响 skyward 的计数 (各自状态文件)。"""
    for _ in range(SKIP_ESCALATE_AFTER - 1):
        note_skip_and_maybe_escalate("pigeonw", tmp_path)
    assert note_skip_and_maybe_escalate("skyward", tmp_path) is False


def test_state_file_records_count_and_timestamp(tmp_path):
    """状态文件记连续 SKIP 次数 + 时间戳 (跨轮持久化的全部凭据)。"""
    note_skip_and_maybe_escalate("teleapisub", tmp_path)
    d = json.loads((tmp_path / "teleapisub.json").read_text())
    assert d["consecutive_skips"] == 1
    assert d["last_skip_at"]          # ISO 形式时间戳 (非空即可)


# ---------------------------------------------------------------- 坏状态文件
def test_corrupt_state_file_recounts_from_zero(tmp_path, capsys):
    """坏 JSON (半截写/手工误改) → 当 0 重新计数, 不抛栈。"""
    sd = tmp_path
    (sd / "teleapisub.json").write_text("{not valid json!!", encoding="utf-8")
    assert note_skip_and_maybe_escalate("teleapisub", sd) is False   # 1/3
    assert note_skip_and_maybe_escalate("teleapisub", sd) is False   # 2/3
    capsys.readouterr()
    assert note_skip_and_maybe_escalate("teleapisub", sd) is True    # 3/3 升级
    assert "[SKIP_ESCALATE]" in capsys.readouterr().err


def test_non_dict_state_file_recounts_from_zero(tmp_path):
    """JSON 合法但非 dict (如列表) → 同样当 0 重新计数。"""
    (tmp_path / "pigeonw.json").write_text("[1, 2, 3]", encoding="utf-8")
    assert note_skip_and_maybe_escalate("pigeonw", tmp_path) is False


# ---------------------------------------------------------------- 默认状态目录
def test_default_state_dir_under_data():
    """生产状态目录落在 /opt/ip-pool/data/refresh_skip_state (模块级常量)。"""
    assert SKIP_STATE_DIR == "/opt/ip-pool/data/refresh_skip_state"


# ---------------------------------------------------------------- 脚本锁位置回归
def _script_source(name):
    return (SCRIPTS / name).read_text().splitlines()


def _first_code_line(lines, needle):
    """首个非注释代码行下标 (含 needle)。"""
    for i, ln in enumerate(lines):
        if needle in ln and not ln.lstrip().startswith("#"):
            return i
    raise AssertionError(f"line not found: {needle}")


def test_lock_acquire_moved_after_probe_and_before_disk_write():
    """锁域回归 (对齐 sub_pool_refresh 模板): acquire 必须位于探活之后、
    磁盘写入 (含锁内 CFG 重读) 之前 —— 探活/下载在锁外, 读 CFG 前持锁。"""
    for fname, probe_line, write_needle in (
        ("pigeonw_pool_refresh.py", "alive = probe_via_listeners(fetched)",
         "atomic_write_text(CFG,"),
        ("skyward_pool_refresh.py", "alive = probe_via_listeners(fetched)",
         "atomic_write_text(CFG,"),
        ("teleapi_pool_refresh.py", "alive = probe_via_listeners(fetched)",
         "cfg_before, nodes_before = write_config_pair("),
    ):
        lines = _script_source(fname)
        i_probe = _first_code_line(lines, probe_line)
        i_acquire = _first_code_line(lines, "bridge_wlock = acquire_bridge_writer_lock()")
        i_cfg_read = _first_code_line(lines, "yaml.safe_load(CFG.read_text())")
        i_write = _first_code_line(lines, write_needle)
        assert i_probe < i_acquire, f"{fname}: acquire 仍早于探活 (锁域未收缩)"
        assert i_acquire < i_cfg_read, f"{fname}: CFG 首读不在锁内"
        assert i_acquire < i_write, f"{fname}: acquire 未落在磁盘写入之前"


def test_skip_escalate_wired_into_all_three_scripts():
    """三脚本均接入 SKIP 兜底: busy-SKIP 计数 (exit 1) + 升级阻塞等锁 +
    成功路径清零。"""
    for fname, chain in (("pigeonw_pool_refresh.py", '"pigeonw"'),
                         ("skyward_pool_refresh.py", '"skyward"'),
                         ("teleapi_pool_refresh.py", '"teleapisub"')):
        src = (SCRIPTS / fname).read_text()
        assert "note_skip_and_maybe_escalate(" in src, fname
        assert f"note_skip_and_maybe_escalate({chain}" in src, fname
        assert f"clear_skip_state({chain}" in src, fname
        assert "acquire_bridge_writer_lock(timeout_s=900)" in src, fname


def test_empty_glob_rollback_hardened():
    """回滚空 glob 回归: `sorted(glob.glob(...))[-1]` IndexError 抛栈旧形态
    不得回潮, 必须走 _latest_backup_or_fail (空时 ROLLBACK_FAIL 日志 + exit 1)。"""
    for fname in ("pigeonw_pool_refresh.py", "skyward_pool_refresh.py"):
        lines = _script_source(fname)
        assert "def _latest_backup_or_fail(" in "\n".join(lines), fname
        for i, ln in enumerate(lines):
            if "sorted(glob.glob(" in ln and not ln.lstrip().startswith("#"):
                assert "[-1]" not in ln, (
                    f"{fname}:{i + 1}: 回滚 glob 仍直接 [-1] 取值, 空 glob 会 IndexError 抛栈")
        assert "ROLLBACK_FAIL" in "\n".join(lines), fname


def test_genfix_backups_not_rotated_by_sub(tmp_path):
    """refresh_common 轮转排除表补 -genfix: sub(无后缀) 轮转不得删
    gen_region_fix.py 产出的备份 (nodes.yaml.genfix-<stamp> / 纯 -genfix 后缀)。"""
    bdir = tmp_path / "backups"
    bdir.mkdir()
    genfix = bdir / "nodes.yaml.genfix-20261206-000000"
    genfix2 = bdir / "huawei-bridge.yaml.20261206-000000-genfix"
    genfix.write_bytes(b"g")
    genfix2.write_bytes(b"g")
    own = [bdir / f"huawei-bridge.yaml.2026112{i}-000000" for i in range(1, 9)]
    own += [bdir / f"nodes.yaml.2026112{i}-000000" for i in range(1, 8)]
    for p in own:
        p.write_bytes(b"x")

    backup_with_rotation(bdir, [], 7)   # sub 口径 (suffix="")

    assert genfix.exists() and genfix2.exists(), "genfix 备份被轮转误删"
