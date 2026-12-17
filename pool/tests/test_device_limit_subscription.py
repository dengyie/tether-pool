"""Tests for Phase 1 device-limit protection & scheduled recovery watchdog."""

from __future__ import annotations

import base64
import io
import json
import subprocess
import sys
import urllib.error
from pathlib import Path
from types import SimpleNamespace

import pytest

POOL_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = POOL_ROOT / "scripts"
for _p in (str(POOL_ROOT), str(SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from core.models import EgressType, HealthStatus, ProxyNode  # noqa: E402
from core.storage import Storage  # noqa: E402
from core.subscription_parser import (  # noqa: E402
    _INFO_ENTRY_RE,
    DeviceLimitedSubError,
    PermanentSubError,
    inspect_device_limit_payload,
    is_info_or_notice_proxy_name,
    parse_subscription_payload,
)
from core.subscription_registry import (  # noqa: E402
    SubscriptionRegistry,
    preflight_subscription,
)
import sub_device_limit_watchdog as watchdog  # noqa: E402


def _import_spr(monkeypatch):
    """Import sub_pool_refresh safely even on Windows where fcntl is absent."""
    if "fcntl" not in sys.modules:
        try:
            import fcntl  # noqa: F401
        except ImportError:
            fake_fcntl = SimpleNamespace(
                LOCK_EX=2,
                LOCK_NB=4,
                LOCK_UN=8,
                flock=lambda fd, op: None,
            )
            monkeypatch.setitem(sys.modules, "fcntl", fake_fcntl)
    import sub_pool_refresh as spr

    monkeypatch.setattr(spr, "fcntl", sys.modules.get("fcntl"), raising=False)
    return spr


def test_info_filter_and_inspect_device_limit_payload_formats():
    pseudo_names = [
        "在线设备数量超过套餐允许值！",
        "打开官网获取新订阅链接",
        "请复制新订阅链接重新导入更新",
    ]
    for nm in pseudo_names:
        assert _INFO_ENTRY_RE.search(nm), f"{nm!r} must match _INFO_ENTRY_RE"

    # 1. YAML with only pseudo nodes -> 0 proxies left + detected as device limit
    yaml_pseudo = (
        "proxies:\n"
        "  - {name: '在线设备数量超过套餐允许值！', type: vless, server: 43.165.1.1, port: 10000, uuid: u1}\n"
        "  - {name: '打开官网获取新订阅链接', type: vless, server: 43.165.1.1, port: 10000, uuid: u1}\n"
        "  - {name: '请复制新订阅链接重新导入更新', type: vless, server: 43.165.1.1, port: 10000, uuid: u1}\n"
    )
    proxies, fmt, filtered_info = parse_subscription_payload(yaml_pseudo)
    assert proxies == []
    assert fmt == "clash_yaml"
    assert filtered_info == 3
    assert inspect_device_limit_payload(yaml_pseudo) == "在线设备数量超过套餐允许值！"

    # 2. Normal YAML mixed with pseudo node -> real node preserved, NO false positive
    yaml_mixed = (
        "proxies:\n"
        "  - {name: '🇭🇰 香港 01', type: vless, server: 1.2.3.4, port: 443, uuid: u1}\n"
        "  - {name: '在线设备数量超过套餐允许值！', type: vless, server: 1.2.3.4, port: 10000, uuid: u1}\n"
    )
    proxies_m, _, filtered_m = parse_subscription_payload(yaml_mixed)
    assert [p["name"] for p in proxies_m] == ["🇭🇰 香港 01"]
    assert filtered_m == 1
    assert inspect_device_limit_payload(yaml_mixed) is None

    # 3. Normal YAML & empty YAML -> None
    assert inspect_device_limit_payload("proxies:\n  - {name: 'JP-01', type: trojan, server: 5.5.5.5, port: 443}\n") is None
    assert inspect_device_limit_payload("proxies: []\n") is None

    # 4. Base64 URI pseudo nodes vs mixed real + pseudo nodes
    b64_only_pseudo = base64.b64encode(
        (
            "trojan://x@1.2.3.4:443#%E5%9C%A8%E7%BA%BF%E8%AE%BE%E5%A4%87%E6%95%B0%E9%87%8F%E8%B6%85%E8%BF%87%E5%A5%97%E9%A4%90%E5%85%81%E8%AE%B8%E5%80%BC%EF%BC%81\n"
            "trojan://x@1.2.3.4:443#%E6%89%93%E5%BC%80%E5%AE%98%E7%BD%91%E8%8E%B7%E5%8F%96%E6%96%B0%E8%AE%A2%E9%98%85%E9%93%BE%E6%8E%A5\n"
        ).encode("utf-8")
    ).decode("ascii")
    b64_proxies, b64_fmt, b64_filt = parse_subscription_payload(b64_only_pseudo)
    assert b64_proxies == []
    assert b64_fmt == "base64_uri"
    assert b64_filt == 2
    assert inspect_device_limit_payload(b64_only_pseudo) == "在线设备数量超过套餐允许值！"

    b64_mixed = base64.b64encode(
        (
            "trojan://pass1@1.2.3.4:443#HK-01\n"
            "trojan://x@1.2.3.4:443#%E5%9C%A8%E7%BA%BF%E8%AE%BE%E5%A4%87%E6%95%B0%E9%87%8F%E8%B6%85%E8%BF%87%E5%A5%97%E9%A4%90%E5%85%81%E8%AE%B8%E5%80%BC%EF%BC%81\n"
        ).encode("utf-8")
    ).decode("ascii")
    assert inspect_device_limit_payload(b64_mixed) is None

    # 5. JSON fail error -> DeviceLimitedSubError (NOT PermanentSubError) & redacted
    json_err = json.dumps({
        "status": "fail",
        "message": "Too many devices for https://sub.example.test/api?token=SECRET_999 " + ("x" * 240),
    })
    reason_json = inspect_device_limit_payload(json_err)
    assert reason_json is not None
    assert len(reason_json) <= 200
    assert "SECRET_999" not in reason_json
    with pytest.raises(DeviceLimitedSubError) as exc_info:
        parse_subscription_payload(json_err)
    assert not isinstance(exc_info.value, PermanentSubError)
    assert "SECRET_999" not in str(exc_info.value)

    # 6. HTTP / compact text variants (case-insensitive)
    for sample in (
        "Device Limit reached",
        "Error: TOO MANY DEVICES connected",
        "Maximum devices exceeded",
        "max devices: 3",
        "设备已满，请解绑旧设备",
        "设备数量超限",
    ):
        assert inspect_device_limit_payload(sample) is not None


def test_preflight_and_registry_retain_device_limited_source_enabled(tmp_path):
    secrets_file = tmp_path / "ip-pool-secrets.env"
    secrets_file.write_text("", encoding="utf-8")
    reg = SubscriptionRegistry(
        secrets_file=secrets_file,
        meta_file=tmp_path / "sub_sources_meta.json",
        slots_file=tmp_path / "sub_slots.json",
        fails_file=tmp_path / "sub_source_fails.json",
        bridge_cfg=tmp_path / "bridge.yaml",
        backup_dir=tmp_path / "backups",
    )

    pseudo_yaml = (
        "proxies:\n"
        "  - {name: '在线设备数量超过套餐允许值！', type: vless, server: 1.2.3.4, port: 10000, uuid: u1}\n"
        "  - {name: '打开官网获取新订阅链接', type: vless, server: 1.2.3.4, port: 10000, uuid: u1}\n"
    ).encode("utf-8")

    pre = preflight_subscription(
        "https://vendor.example.test/sub?token=tok_dev_123",
        resolve_dns=False,
        fetcher=lambda u: (200, {}, pseudo_yaml),
    )
    assert pre["ok"] is False
    assert pre["valid_count"] == 0
    assert pre["device_limited"] is True
    assert pre["device_limit_reason"] == "在线设备数量超过套餐允许值！"
    assert "retained for scheduled retry" in pre["error"]
    assert "tok_dev_123" not in json.dumps(pre, ensure_ascii=False)

    # HTTP 403 device limit body also sets device_limited=True with redacted reason
    pre_403 = preflight_subscription(
        "https://vendor2.example.test/sub?token=tok_403_secret",
        resolve_dns=False,
        fetcher=lambda u: (
            403,
            {},
            b"Too many devices from https://vendor2.example.test/sub?token=tok_403_secret",
        ),
    )
    assert pre_403["ok"] is False
    assert pre_403["http_status"] == 403
    assert pre_403["device_limited"] is True
    assert "tok_403_secret" not in str(pre_403["device_limit_reason"])

    # JSON fail error payload on HTTP 200 -> device_limited=True instead of fatal PermanentSubError
    pre_json = preflight_subscription(
        "https://vendor3.example.test/sub?token=tok_json_secret",
        resolve_dns=False,
        fetcher=lambda u: (
            200,
            {},
            json.dumps({"status": "fail", "message": "设备数量超限"}).encode("utf-8"),
        ),
    )
    assert pre_json["device_limited"] is True
    assert pre_json["device_limit_reason"] == "设备数量超限"

    # Import source and verify slot remains enabled + device_limited fields persisted
    src = reg.add_source(
        None,
        url="https://vendor.example.test/sub?token=tok_dev_123",
        label="DevLimitSub",
        enabled=True,
        preflight_result=pre,
    )
    assert src["enabled"] is True
    assert src["device_limited"] is True
    assert src["device_limit_reason"] == "在线设备数量超过套餐允许值！"
    assert src["last_device_limit_at"] is not None
    assert src["last_probe"]["device_limited"] is True

    # Probe existing slot via 403 device-limit keeps it enabled and updates reason
    updated, _ = reg.probe_existing_source(
        None,
        src["slot"],
        resolve_dns=False,
        fetcher=lambda u: (403, {}, b"device limit exceeded"),
    )
    assert updated["enabled"] is True
    assert updated["device_limited"] is True
    assert "device limit exceeded" in updated["device_limit_reason"].lower()


def test_hygiene_skips_device_limited_even_with_high_streak_and_old_age(tmp_path):
    import time

    now = time.time()
    old_created = "2026-12-01T00:00:00Z"
    past_expire = int(now - 3600)

    lines = [f"SUB{s}_URL=https://s{s}.example.test/sub?token=t{s}" for s in range(10, 19)]
    secrets_file = tmp_path / "ip-pool-secrets.env"
    secrets_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

    meta_file = tmp_path / "sub_sources_meta.json"
    meta_file.write_text(
        json.dumps({
            "version": 1,
            "sources": {
                # 10: device-limited via top-level flag + streak=10 + old -> MUST be skipped
                "10": {
                    "label": "DevLimitMeta",
                    "device_limited": True,
                    "device_limit_reason": "在线设备数量超过套餐允许值！",
                    "zero_healthy_streak": 10,
                    "created_at": old_created,
                },
                # 11: device-limited via HTTP 403 last_probe + streak=10 -> MUST NOT become permanent_http_403
                "11": {
                    "label": "DevLimit403",
                    "zero_healthy_streak": 10,
                    "created_at": old_created,
                    "last_probe": {
                        "ok": False,
                        "http_status": 403,
                        "device_limited": True,
                        "device_limit_reason": "too many devices",
                    },
                },
                # 12: permanent 410 (non-device-limited) -> MUST be cleaned
                "12": {
                    "label": "Dead410",
                    "zero_healthy_streak": 5,
                    "created_at": old_created,
                    "last_probe": {"ok": False, "http_status": 410, "device_limited": False},
                },
                # 13: expired plan (even if device_limited was True) -> MUST be cleaned
                "13": {
                    "label": "ExpiredPlan",
                    "device_limited": True,
                    "zero_healthy_streak": 5,
                    "created_at": old_created,
                    "last_probe": {
                        "ok": False,
                        "http_status": 200,
                        "device_limited": True,
                        "userinfo": {"expire_ts": past_expire},
                    },
                },
                "14": {"label": "Ok14", "created_at": old_created, "zero_healthy_streak": 0},
                "15": {"label": "Ok15", "created_at": old_created, "zero_healthy_streak": 0},
                "16": {"label": "Ok16", "created_at": old_created, "zero_healthy_streak": 0},
                "17": {"label": "Ok17", "created_at": old_created, "zero_healthy_streak": 0},
                "18": {"label": "Ok18", "created_at": old_created, "zero_healthy_streak": 0},
            },
        }),
        encoding="utf-8",
    )

    reg = SubscriptionRegistry(
        secrets_file=secrets_file,
        meta_file=meta_file,
        slots_file=tmp_path / "sub_slots.json",
        fails_file=tmp_path / "sub_source_fails.json",
        backup_dir=tmp_path / "backups",
    )
    st = Storage(str(tmp_path / "hygiene_dl.db"))
    try:
        res = reg.evaluate_and_clean_hygiene(
            st,
            dry_run=False,
            min_fail_streak=5,
            min_zero_healthy_streak=3,
            min_age_hours=48,
            min_remaining_enabled=5,
            now_ts=now,
        )
        assert set(res["skipped_device_limited"]) == {10, 11}
        assert set(res["disabled_slots"]) == {12, 13}
        cand_slots = {c["slot"] for c in res["candidates"]}
        assert 10 not in cand_slots
        assert 11 not in cand_slots

        env_text = secrets_file.read_text(encoding="utf-8")
        assert "\nSUB10_URL=" in env_text or env_text.startswith("SUB10_URL=")
        assert "\nSUB11_URL=" in env_text
        assert "DISABLED_HYGIENE_" in env_text
    finally:
        st.close()


def test_probe_all_never_disables_403_device_limit_and_clears_on_recovery(tmp_path):
    secrets_file = tmp_path / "ip-pool-secrets.env"
    secrets_file.write_text(
        "SUB12_URL=https://dl403.example.test/sub?token=t12\n"
        "SUB13_URL=https://dead410.example.test/sub?token=t13\n",
        encoding="utf-8",
    )
    reg = SubscriptionRegistry(
        secrets_file=secrets_file,
        meta_file=tmp_path / "sub_sources_meta.json",
        slots_file=tmp_path / "sub_slots.json",
        fails_file=tmp_path / "sub_source_fails.json",
        backup_dir=tmp_path / "backups",
    )

    def _fetcher_initial(u: str):
        if "dl403" in u:
            return 403, {}, b"Too many devices connected"
        return 410, {}, b"gone"

    res1 = reg.probe_all_sources(
        None,
        auto_disable_dead=True,
        resolve_dns=False,
        fetcher=_fetcher_initial,
    )
    assert res1["dead_slots"] == [13]
    assert res1["auto_disabled_slots"] == [13]
    assert res1["device_limited_slots"] == [12]
    by_slot1 = {r["slot"]: r for r in res1["results"]}
    assert by_slot1[12]["device_limited"] is True
    assert by_slot1[12]["permanent_dead"] is False
    assert by_slot1[12]["auto_disabled"] is False

    listed1 = {s["slot"]: s for s in reg.list_sources(None)["sources"]}
    assert listed1[12]["enabled"] is True
    assert listed1[12]["device_limited"] is True
    first_dl_at = listed1[12]["last_device_limit_at"]
    assert first_dl_at is not None
    assert listed1[13]["enabled"] is False

    # Now SUB12 recovers with valid proxies -> device_limited cleared, history preserved
    good_yaml = b"proxies:\n  - {name: 'HK-Recovered-01', type: vless, server: 1.2.3.4, port: 443, uuid: u1}\n"
    res2 = reg.probe_all_sources(
        None,
        auto_disable_dead=True,
        resolve_dns=False,
        fetcher=lambda u: (200, {}, good_yaml),
    )
    assert res2["ok_count"] == 1
    assert res2["device_limited_slots"] == []
    listed2 = {s["slot"]: s for s in reg.list_sources(None)["sources"]}
    assert listed2[12]["device_limited"] is False
    assert listed2[12]["device_limit_reason"] is None
    assert listed2[12]["last_device_limit_at"] == first_dl_at


def test_update_meta_after_refresh_preserves_streak_and_clears_on_recovery(tmp_path, monkeypatch):
    spr = _import_spr(monkeypatch)
    meta_path = tmp_path / "sub_sources_meta.json"
    meta_path.write_text(
        json.dumps({
            "version": 1,
            "sources": {
                "12": {
                    "label": "Sub12",
                    "zero_healthy_streak": 2,
                    "last_probe": {"ok": False, "device_limited": True, "device_limit_reason": "old"},
                }
            },
        }),
        encoding="utf-8",
    )

    # Even if a carried-over node probes alive (1) or 0, device-limited slot keeps streak intact
    out1 = spr.update_meta_after_refresh(
        {12: 0},
        device_limited_slots={12: "在线设备数量超过套餐允许值！"},
        meta_path=meta_path,
        now_iso="2026-12-17T10:00:00Z",
    )
    s12 = out1["sources"]["12"]
    assert s12["device_limited"] is True
    assert s12["device_limit_reason"] == "在线设备数量超过套餐允许值！"
    assert s12["last_device_limit_at"] == "2026-12-17T10:00:00Z"
    assert s12["zero_healthy_streak"] == 2  # NOT bumped to 3

    out2 = spr.update_meta_after_refresh(
        {12: 1},
        device_limited_slots={12: "still limited"},
        meta_path=meta_path,
        now_iso="2026-12-17T11:00:00Z",
    )
    assert out2["sources"]["12"]["device_limited"] is True
    assert out2["sources"]["12"]["zero_healthy_streak"] == 2

    # Normal recovery (alive > 0, not in device_limited_slots) clears device_limited
    out3 = spr.update_meta_after_refresh(
        {12: 4},
        meta_path=meta_path,
        now_iso="2026-12-17T12:00:00Z",
    )
    s12_rec = out3["sources"]["12"]
    assert s12_rec["device_limited"] is False
    assert s12_rec["device_limit_reason"] == ""
    assert s12_rec["last_device_limit_at"] == "2026-12-17T11:00:00Z"
    assert s12_rec["zero_healthy_streak"] == 0
    assert s12_rec["last_healthy_at"] == "2026-12-17T12:00:00Z"
    assert s12_rec["last_probe"]["device_limited"] is False


def _setup_spr_env(tmp_path: Path, monkeypatch, spr):
    for key in list(__import__("os").environ):
        if key.startswith("SUB") and (key.endswith("_URL") or key.endswith("_RELAY")):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("SUB12_URL", "https://s12.example.test/sub?token=tok12")
    monkeypatch.setenv("SUB43_URL", "https://s43.example.test/sub?token=tok43")

    cfg = tmp_path / "dynamic-sub-bridge.yaml"
    cfg_dir = tmp_path / "dynamic-sub-bridge"
    cfg_dir.mkdir(exist_ok=True)
    nodes = tmp_path / "nodes.yaml"
    db_path = tmp_path / "ip_pool.db"
    lock_path = tmp_path / "sub_pool_refresh.lock"
    backup_dir = tmp_path / "backups"
    meta_path = tmp_path / "sub_sources_meta.json"
    slots_path = tmp_path / "sub_slots.json"
    fails_path = tmp_path / "sub_source_fails.json"
    runs_path = tmp_path / "sub_refresh_runs.jsonl"

    cfg.write_text(
        "proxies:\n"
        "  - {name: SKYWARD-01, type: http, server: 1.1.1.1, port: 443}\n"
        "  - {name: s12-HK-01, type: vless, server: 2.2.2.2, port: 443, uuid: u12}\n"
        "listeners:\n"
        "  - {name: skyward-bridge-000, type: socks, port: 25501, listen: 127.0.0.1, proxy: SKYWARD-01, udp: false}\n"
        "  - {name: sub-bridge-000, type: socks, port: 25947, listen: 127.0.0.1, proxy: s12-HK-01, udp: false}\n",
        encoding="utf-8",
    )
    nodes.write_text(
        "nodes:\n"
        "  - {name: clash-25947-sub-000, host: 127.0.0.1, port: 25947, protocol: socks5h, region: hk, egress_type: clash_proxy, tags: [clash, bridge, sub, s12, vless], vendor_name: s12-HK-01}\n",
        encoding="utf-8",
    )
    slots_path.write_text(
        json.dumps({"version": 1, "next_seq": 1, "slots": {"s12-HK-01": {"port": 25947, "seq": 0}}}),
        encoding="utf-8",
    )
    meta_path.write_text(
        json.dumps({
            "version": 1,
            "sources": {
                "12": {"label": "Sub12", "zero_healthy_streak": 0},
                "43": {"label": "Sub43", "zero_healthy_streak": 1},
            },
        }),
        encoding="utf-8",
    )
    fails_path.write_text(json.dumps({"43": 2}), encoding="utf-8")

    st = Storage(str(db_path))
    st.upsert_node(
        ProxyNode(
            name="clash-25947-sub-000",
            host="127.0.0.1",
            port=25947,
            region="hk",
            egress_type=EgressType.CLASH_PROXY.value,
            status=HealthStatus.HEALTHY.value,
        )
    )
    st.close()

    monkeypatch.setattr(spr, "CFG", cfg)
    monkeypatch.setattr(spr, "CFG_DIR", cfg_dir)
    monkeypatch.setattr(spr, "NODES", nodes)
    monkeypatch.setattr(spr, "DB", db_path)
    monkeypatch.setattr(spr, "LOCK", lock_path)
    monkeypatch.setattr(spr, "BACKUP_DIR", backup_dir)
    monkeypatch.setattr(spr, "SUB_META_STATE", meta_path)
    monkeypatch.setattr(spr, "SUB_RUNS_STATE", runs_path)
    monkeypatch.setattr(spr, "SLOTS_STATE", slots_path)
    monkeypatch.setattr(spr, "FAILS_STATE", fails_path)

    import atomic_yaml
    import refresh_common

    monkeypatch.setattr(atomic_yaml, "BRIDGE_WRITER_LOCK", str(tmp_path / "bw.lock"))
    monkeypatch.setattr(spr, "_restart_services", lambda: None)
    monkeypatch.setattr(
        spr,
        "validate_mihomo_staged",
        lambda *a, **k: SimpleNamespace(returncode=0, stdout="configuration test is successful", stderr=""),
    )
    monkeypatch.setattr(refresh_common, "wait_for_listeners", lambda ports, min_up, timeout_s=30.0: len(ports))
    return {
        "cfg": cfg,
        "nodes": nodes,
        "meta_path": meta_path,
        "fails_path": fails_path,
        "runs_path": runs_path,
        "slots_path": slots_path,
    }


def test_sub_pool_refresh_classify_fetch_and_targeted_device_limit(tmp_path, monkeypatch, capsys):
    spr = _import_spr(monkeypatch)

    # 1. _classify_http_error on 403 device limit returns DeviceLimitedSubError with 0 retries
    http_403 = urllib.error.HTTPError(
        "https://sub.example.test/sub?token=sec",
        403,
        "Forbidden",
        {},
        io.BytesIO(b"Too many devices connected"),
    )
    err, retries = spr._classify_http_error(http_403)
    assert isinstance(err, DeviceLimitedSubError)
    assert not isinstance(err, PermanentSubError)
    assert retries == 0

    # 2. fetch_and_parse fails immediately without retry on YAML pseudo-nodes / JSON / HTTP 403
    calls = []

    def _urlopen_pseudo(req, timeout):
        calls.append(1)
        return SimpleNamespace(
            read=lambda: (
                "proxies:\n"
                "  - {name: '在线设备数量超过套餐允许值！', type: vless, server: 1.2.3.4, port: 10000}\n"
            ).encode("utf-8")
        )

    monkeypatch.setattr(spr.urllib.request, "urlopen", _urlopen_pseudo)
    with pytest.raises(DeviceLimitedSubError, match="在线设备数量超过套餐允许值"):
        spr.fetch_and_parse("https://sub.example.test/sub?token=sec")
    assert len(calls) == 1

    calls.clear()

    def _urlopen_json_err(req, timeout):
        calls.append(1)
        return SimpleNamespace(
            read=lambda: json.dumps({"status": "fail", "message": "Max devices exceeded"}).encode("utf-8")
        )

    monkeypatch.setattr(spr.urllib.request, "urlopen", _urlopen_json_err)
    with pytest.raises(DeviceLimitedSubError, match="Max devices"):
        spr.fetch_and_parse("https://sub.example.test/sub?token=sec")
    assert len(calls) == 1

    # Base64 URI pseudo-nodes in fetch_and_parse also raise DeviceLimitedSubError immediately
    calls.clear()
    b64_pseudo = base64.b64encode(
        "trojan://x@1.2.3.4:443#%E5%9C%A8%E7%BA%BF%E8%AE%BE%E5%A4%87%E6%95%B0%E9%87%8F%E8%B6%85%E8%BF%87%E5%A5%97%E9%A4%90%E5%85%81%E8%AE%B8%E5%80%BC%EF%BC%81\n".encode("utf-8")
    )
    monkeypatch.setattr(
        spr.urllib.request,
        "urlopen",
        lambda req, timeout: calls.append(1) or SimpleNamespace(read=lambda: b64_pseudo),
    )
    with pytest.raises(DeviceLimitedSubError, match="在线设备数量超过套餐允许值"):
        spr.fetch_and_parse("https://sub.example.test/sub?token=sec")
    assert len(calls) == 1

    # 3. Targeted refresh --slots 43 when 43 hits DeviceLimitedSubError exits 0 cleanly without mutating bridge cfg
    ctx = _setup_spr_env(tmp_path, monkeypatch, spr)
    cfg_before = ctx["cfg"].read_bytes()
    nodes_before = ctx["nodes"].read_bytes()

    monkeypatch.setattr(
        spr,
        "fetch_and_parse",
        lambda url: (_ for _ in ()).throw(DeviceLimitedSubError("在线设备数量超过套餐允许值！")),
    )
    rc = spr.main(["--slots", "43"])
    assert rc == 0
    err_out = capsys.readouterr().err
    assert "[SUB_SOURCE_DEVICE_LIMIT]" in err_out
    assert "[SUB_REFRESH_DEVICE_LIMIT_WAIT]" in err_out
    assert ctx["cfg"].read_bytes() == cfg_before
    assert ctx["nodes"].read_bytes() == nodes_before

    meta_doc = json.loads(ctx["meta_path"].read_text(encoding="utf-8"))
    assert meta_doc["sources"]["43"]["device_limited"] is True
    assert meta_doc["sources"]["43"]["zero_healthy_streak"] == 1  # NOT incremented
    fails_doc = json.loads(ctx["fails_path"].read_text(encoding="utf-8"))
    assert "43" not in fails_doc  # cleared rather than incremented
    run_recs = [json.loads(ln) for ln in ctx["runs_path"].read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert run_recs[-1]["rc"] == 0

    # 3b. Targeted refresh --slots 43 WITH carried-over old s43- nodes also exits 0 and preserves state
    ctx["cfg"].write_text(
        "proxies:\n"
        "  - {name: SKYWARD-01, type: http, server: 1.1.1.1, port: 443}\n"
        "  - {name: s12-HK-01, type: vless, server: 2.2.2.2, port: 443, uuid: u12}\n"
        "  - {name: s43-US-old, type: vless, server: 3.3.3.3, port: 443, uuid: u43}\n"
        "listeners:\n"
        "  - {name: skyward-bridge-000, type: socks, port: 25501, listen: 127.0.0.1, proxy: SKYWARD-01, udp: false}\n"
        "  - {name: sub-bridge-000, type: socks, port: 25947, listen: 127.0.0.1, proxy: s12-HK-01, udp: false}\n"
        "  - {name: sub-bridge-001, type: socks, port: 25948, listen: 127.0.0.1, proxy: s43-US-old, udp: false}\n",
        encoding="utf-8",
    )
    cfg_carried_before = ctx["cfg"].read_bytes()
    assert spr.main(["--slots", "43"]) == 0
    assert "[SUB_REFRESH_DEVICE_LIMIT_WAIT]" in capsys.readouterr().err
    assert ctx["cfg"].read_bytes() == cfg_carried_before
    meta_carried = json.loads(ctx["meta_path"].read_text(encoding="utf-8"))
    assert meta_carried["sources"]["43"]["zero_healthy_streak"] == 1

    # 4. Mixed targeted refresh (--slots 43,44): 43 device-limited, 44 non-device-limit fail -> rc == 1
    monkeypatch.setenv("SUB44_URL", "https://s44.example.test/sub?token=tok44")

    def _mixed_target_fetch(url):
        if "s43" in url:
            raise DeviceLimitedSubError("设备已满")
        raise RuntimeError("connection timeout")

    monkeypatch.setattr(spr, "fetch_and_parse", _mixed_target_fetch)
    assert spr.main(["--slots", "43,44"]) == 1

    # 5. Full refresh where SUB12 succeeds (>=5 alive) and SUB43 is device-limited -> rc == 0 & 43 preserved
    monkeypatch.delenv("SUB44_URL", raising=False)

    def _mixed_full_fetch(url):
        if "s43" in url:
            raise DeviceLimitedSubError("在线设备数量超过套餐允许值！")
        return [
            {"name": f"HK-{i}", "type": "vless", "server": f"4.4.4.{i}", "port": 443, "uuid": f"u{i}"}
            for i in range(1, 7)
        ]

    monkeypatch.setattr(spr, "fetch_and_parse", _mixed_full_fetch)
    monkeypatch.setattr(
        spr,
        "probe_via_listeners",
        lambda proxies, extra_proxies=None: [(i, dict(p), f"198.51.100.{i+1}", "HK") for i, p in enumerate(proxies)],
    )
    assert spr.main([]) == 0
    meta_after_full = json.loads(ctx["meta_path"].read_text(encoding="utf-8"))
    assert meta_after_full["sources"]["43"]["device_limited"] is True
    assert meta_after_full["sources"]["43"]["zero_healthy_streak"] == 1
    assert meta_after_full["sources"]["12"]["device_limited"] is False


def test_watchdog_noop_still_limited_and_recovery_refresh(tmp_path, monkeypatch, capsys):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    secrets_file = tmp_path / "ip-pool-secrets.env"
    bridge_cfg = tmp_path / "dynamic-sub-bridge.yaml"
    bridge_cfg.write_text("proxies: []\nlisteners: []\n", encoding="utf-8")

    secrets_file.write_text(
        "SUB12_URL=https://s12.example.test/sub?token=WATCHDOG_SEC_12\n"
        "# DISABLED_WEB_20261210 SUB14_URL=https://s14.example.test/sub?token=WATCHDOG_SEC_14\n",
        encoding="utf-8",
    )
    meta_file = data_dir / "sub_sources_meta.json"
    meta_file.write_text(
        json.dumps({
            "version": 1,
            "sources": {
                "12": {"label": "Sub12", "device_limited": False},
                "14": {"label": "Disabled14", "device_limited": True},
            },
        }),
        encoding="utf-8",
    )

    monkeypatch.setattr(watchdog, "_RESOLVE_DNS", False)

    # 1. Fast no-op when zero enabled slots are device-limited (zero network calls)
    fetch_calls = []
    monkeypatch.setattr(
        watchdog,
        "preflight_subscription",
        lambda *a, **k: fetch_calls.append(a) or {},
    )
    rc_noop = watchdog.main([
        "--secrets-file", str(secrets_file),
        "--data-dir", str(data_dir),
        "--bridge-cfg", str(bridge_cfg),
    ])
    assert rc_noop == 0
    assert fetch_calls == []
    assert "[SUB_WATCHDOG] no device-limited slots" in capsys.readouterr().out

    # --json fast no-op
    rc_noop_json = watchdog.main([
        "--secrets-file", str(secrets_file),
        "--data-dir", str(data_dir),
        "--bridge-cfg", str(bridge_cfg),
        "--json",
    ])
    assert rc_noop_json == 0
    noop_json = json.loads(capsys.readouterr().out)
    assert noop_json["checked"] == 0
    assert noop_json["refresh_ran"] is False

    # Restore real preflight_subscription for next stages
    monkeypatch.undo()
    monkeypatch.setattr(watchdog, "_RESOLVE_DNS", False)

    # Mark slot 12 as device-limited
    meta_file.write_text(
        json.dumps({
            "version": 1,
            "sources": {
                "12": {
                    "label": "Sub12",
                    "device_limited": True,
                    "device_limit_reason": "在线设备数量超过套餐允许值！",
                },
                "14": {"label": "Disabled14", "device_limited": True},
            },
        }),
        encoding="utf-8",
    )

    # 2. Still-limited poll keeps slot enabled, persists updated reason, never runs refresh
    polled_urls = []
    runner_cmds = []

    rc_still, rep_still = watchdog.run_watchdog(
        secrets_file=str(secrets_file),
        data_dir=str(data_dir),
        bridge_cfg=str(bridge_cfg),
        resolve_dns=False,
        fetcher=lambda u: (
            polled_urls.append(u)
            or (403, {}, f"Too many devices {u}".encode("utf-8"))
        ),
        runner=lambda cmd, env: runner_cmds.append(cmd) or SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    assert rc_still == 0
    assert len(polled_urls) == 1  # disabled slot 14 NOT polled
    assert runner_cmds == []
    assert rep_still["still_limited_slots"] == [12]
    assert rep_still["recovered_slots"] == []
    assert "WATCHDOG_SEC_12" not in json.dumps(rep_still)
    still_err = capsys.readouterr().err
    assert "[SUB_WATCHDOG_STILL_LIMITED]" in still_err
    assert "WATCHDOG_SEC_12" not in still_err
    assert "\nSUB12_URL=" in secrets_file.read_text(encoding="utf-8") or secrets_file.read_text(encoding="utf-8").startswith("SUB12_URL=")

    # 3. Dry-run recovery does not mutate meta or run refresh
    rc_dry, rep_dry = watchdog.run_watchdog(
        secrets_file=str(secrets_file),
        data_dir=str(data_dir),
        bridge_cfg=str(bridge_cfg),
        dry_run=True,
        resolve_dns=False,
        fetcher=lambda u: (
            200,
            {},
            b"proxies:\n  - {name: 'HK-01', type: vless, server: 1.2.3.4, port: 443, uuid: u1}\n",
        ),
        runner=lambda cmd, env: runner_cmds.append(cmd) or SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    assert rc_dry == 0
    assert rep_dry["recovered_slots"] == [12]
    assert rep_dry["refresh_ran"] is False
    assert runner_cmds == []
    meta_after_dry = json.loads(meta_file.read_text(encoding="utf-8"))
    assert meta_after_dry["sources"]["12"]["device_limited"] is True

    # 4. Real recovery clears device_limited and triggers --slots 12 refresh
    refresh_script = tmp_path / "fake_refresh.py"
    refresh_script.write_text("import sys; sys.exit(0)\n", encoding="utf-8")

    rc_rec, rep_rec = watchdog.run_watchdog(
        secrets_file=str(secrets_file),
        data_dir=str(data_dir),
        bridge_cfg=str(bridge_cfg),
        refresh_script=str(refresh_script),
        resolve_dns=False,
        fetcher=lambda u: (
            200,
            {},
            b"proxies:\n  - {name: 'HK-01', type: vless, server: 1.2.3.4, port: 443, uuid: u1}\n",
        ),
        runner=lambda cmd, env: runner_cmds.append((cmd, env)) or SimpleNamespace(returncode=0, stdout="deployed ok", stderr=""),
    )
    assert rc_rec == 0
    assert rep_rec["recovered_slots"] == [12]
    assert rep_rec["refresh_ran"] is True
    assert rep_rec["refresh_rc"] == 0
    assert len(runner_cmds) == 1
    cmd_ran, env_ran = runner_cmds[0]
    assert cmd_ran == [sys.executable, "-u", str(refresh_script), "--slots", "12"]
    assert env_ran["SUB12_URL"] == "https://s12.example.test/sub?token=WATCHDOG_SEC_12"

    meta_after_rec = json.loads(meta_file.read_text(encoding="utf-8"))
    assert meta_after_rec["sources"]["12"]["device_limited"] is False
    assert meta_after_rec["sources"]["12"]["device_limit_reason"] == ""
    assert meta_after_rec["sources"]["12"]["last_probe"]["ok"] is True

    # 5. Unexpected refresh failure -> watchdog returns non-zero
    meta_after_rec["sources"]["12"]["device_limited"] = True
    meta_file.write_text(json.dumps(meta_after_rec), encoding="utf-8")
    rc_fail, rep_fail = watchdog.run_watchdog(
        secrets_file=str(secrets_file),
        data_dir=str(data_dir),
        bridge_cfg=str(bridge_cfg),
        refresh_script=str(refresh_script),
        resolve_dns=False,
        fetcher=lambda u: (
            200,
            {},
            b"proxies:\n  - {name: 'HK-01', type: vless, server: 1.2.3.4, port: 443, uuid: u1}\n",
        ),
        runner=lambda cmd, env: SimpleNamespace(returncode=2, stdout="", stderr="boom https://s12.example.test/sub?token=WATCHDOG_SEC_12"),
    )
    assert rc_fail == 2
    assert rep_fail["refresh_rc"] == 2
    fail_err = capsys.readouterr().err
    assert "[SUB_WATCHDOG_FAIL]" in fail_err
    assert "WATCHDOG_SEC_12" not in fail_err


def test_review_regressions_english_notice_rotation_permanent_clear_and_watchdog_hardening(
    tmp_path, monkeypatch, capsys
):
    spr = _import_spr(monkeypatch)

    # 1. English pseudo-node ("Device limit exceeded") filtered consistently everywhere
    assert is_info_or_notice_proxy_name("Device limit exceeded") is True
    assert is_info_or_notice_proxy_name("HK-01-IEPL") is False

    en_yaml = (
        "proxies:\n"
        "  - {name: 'Device limit exceeded', type: vless, server: 1.2.3.4, port: 443, uuid: u1}\n"
    )
    en_proxies, _, en_filt = parse_subscription_payload(en_yaml)
    assert en_proxies == []
    assert en_filt == 1

    en_pre = preflight_subscription(
        "https://en-dl.example.test/sub?token=en_sec_1",
        resolve_dns=False,
        fetcher=lambda u: (200, {}, en_yaml.encode("utf-8")),
    )
    assert en_pre["valid_count"] == 0
    assert en_pre["device_limited"] is True
    assert en_pre["device_limit_reason"] == "Device limit exceeded"

    monkeypatch.setattr(
        spr.urllib.request,
        "urlopen",
        lambda req, timeout: SimpleNamespace(read=lambda: en_yaml.encode("utf-8")),
    )
    with pytest.raises(DeviceLimitedSubError, match="Device limit exceeded"):
        spr.fetch_and_parse("https://en-dl.example.test/sub?token=en_sec_1")

    # 2. url_rotated clears device_limited + pops last_probe & last_device_limit_at
    secrets_file = tmp_path / "ip-pool-secrets.env"
    secrets_file.write_text("", encoding="utf-8")
    meta_file = tmp_path / "sub_sources_meta.json"
    reg = SubscriptionRegistry(
        secrets_file=secrets_file,
        meta_file=meta_file,
        slots_file=tmp_path / "sub_slots.json",
        fails_file=tmp_path / "sub_source_fails.json",
        bridge_cfg=tmp_path / "dynamic-sub-bridge.yaml",
        backup_dir=tmp_path / "backups",
    )
    added = reg.add_source(
        None,
        url="https://old-dl.example.test/sub?token=old_tok",
        label="RotateMe",
        preflight_result=en_pre,
    )
    slot = added["slot"]
    assert added["device_limited"] is True
    assert added["last_probe"] is not None
    assert added["last_device_limit_at"] is not None

    rotated = reg.update_source(None, slot, url="https://new-dl.example.test/sub?token=new_tok")
    assert rotated["device_limited"] is False
    assert rotated["device_limit_reason"] is None
    assert rotated["last_probe"] is None
    assert rotated["last_device_limit_at"] is None
    raw_meta = json.loads(meta_file.read_text(encoding="utf-8"))["sources"][str(slot)]
    assert "last_probe" not in raw_meta
    assert "last_device_limit_at" not in raw_meta

    # 3. Transient 502 keeps device_limited=True, while permanent 404/410 clears stale device_limited
    reg.probe_existing_source(
        None,
        slot,
        resolve_dns=False,
        fetcher=lambda u: (200, {}, en_yaml.encode("utf-8")),
    )
    after_502, _ = reg.probe_existing_source(
        None,
        slot,
        resolve_dns=False,
        fetcher=lambda u: (502, {}, b"bad gateway"),
    )
    assert after_502["device_limited"] is True
    assert after_502["device_limit_reason"] == "Device limit exceeded"

    after_404, _ = reg.probe_existing_source(
        None,
        slot,
        resolve_dns=False,
        fetcher=lambda u: (404, {}, b"not found"),
    )
    assert after_404["device_limited"] is False
    assert after_404["device_limit_reason"] is None

    # 4. Top-level device_limited=True protects against older HTTP 403 last_probe (even without flag in last_probe)
    # and explicit device_limited=False overrides stale last_probe.device_limited in both hygiene & watchdog
    lines = [f"SUB{s}_URL=https://s{s}.example.test/sub?token=t{s}" for s in range(30, 38)]
    secrets_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    meta_file.write_text(
        json.dumps({
            "version": 1,
            "sources": {
                # Top-level device_limited=True with legacy 403 last_probe -> NOT permanent_http_403
                "30": {
                    "label": "TopLevelDL403",
                    "device_limited": True,
                    "device_limit_reason": "在线设备数量超过套餐允许值！",
                    "zero_healthy_streak": 6,
                    "created_at": "2026-12-01T00:00:00Z",
                    "last_probe": {"ok": False, "http_status": 403},
                },
                # Explicit device_limited=False overrides stale last_probe.device_limited=True
                "31": {
                    "label": "ClearedTopLevel",
                    "device_limited": False,
                    "zero_healthy_streak": 6,
                    "created_at": "2026-12-01T00:00:00Z",
                    "last_probe": {"ok": False, "http_status": 403, "device_limited": True},
                },
                "32": {"label": "Ok32", "created_at": "2026-12-01T00:00:00Z"},
                "33": {"label": "Ok33", "created_at": "2026-12-01T00:00:00Z"},
                "34": {"label": "Ok34", "created_at": "2026-12-01T00:00:00Z"},
                "35": {"label": "Ok35", "created_at": "2026-12-01T00:00:00Z"},
                "36": {"label": "Ok36", "created_at": "2026-12-01T00:00:00Z"},
                "37": {"label": "Ok37", "created_at": "2026-12-01T00:00:00Z"},
            },
        }),
        encoding="utf-8",
    )
    st = Storage(str(tmp_path / "rev_hyg.db"))
    try:
        hyg = reg.evaluate_and_clean_hygiene(
            st,
            dry_run=True,
            min_fail_streak=5,
            min_zero_healthy_streak=3,
            min_age_hours=48,
            min_remaining_enabled=5,
        )
        assert hyg["skipped_device_limited"] == [30]
        assert hyg["would_disable_slots"] == [31]
    finally:
        st.close()

    # Watchdog also respects canonical device_limited=False on slot 31 (polls ONLY slot 30)
    data_dir = tmp_path / "wd_data"
    data_dir.mkdir()
    wd_secrets = tmp_path / "wd-secrets.env"
    wd_secrets.write_text(
        "SUB30_URL=https://fresh30.example.test/sub?token=FRESH_TOK_30\n"
        "SUB31_URL=https://fresh31.example.test/sub?token=FRESH_TOK_31\n",
        encoding="utf-8",
    )
    wd_meta = data_dir / "sub_sources_meta.json"
    wd_meta.write_text(meta_file.read_text(encoding="utf-8"), encoding="utf-8")

    # 5. Watchdog child_env overwrites stale outer SUB30_URL/SUB30_RELAY and handles subprocess.TimeoutExpired
    monkeypatch.setenv("SUB30_URL", "https://stale.example.test/sub?token=STALE_TOK")
    monkeypatch.setenv("SUB30_RELAY", "STALE_RELAY")

    seen_subprocess_calls = []

    def _fake_subprocess_run(cmd, **kwargs):
        seen_subprocess_calls.append((cmd, kwargs))
        raise subprocess.TimeoutExpired(
            cmd=cmd,
            timeout=kwargs.get("timeout") or 15.0,
            output=b"partial https://fresh30.example.test/sub?token=FRESH_TOK_30\n",
            stderr=b"timeout stderr token=FRESH_TOK_30\n",
        )

    monkeypatch.setattr(watchdog.subprocess, "run", _fake_subprocess_run)
    monkeypatch.setattr(watchdog, "_RESOLVE_DNS", False)
    capsys.readouterr()

    polled = []
    rc_to, rep_to = watchdog.run_watchdog(
        secrets_file=str(wd_secrets),
        data_dir=str(data_dir),
        bridge_cfg=str(tmp_path / "dynamic-sub-bridge.yaml"),
        refresh_timeout=15.0,
        resolve_dns=False,
        fetcher=lambda u: (
            polled.append(u)
            or (200, {}, b"proxies:\n  - {name: 'HK-01', type: vless, server: 1.2.3.4, port: 443, uuid: u1}\n")
        ),
    )
    assert polled == ["https://fresh30.example.test/sub?token=FRESH_TOK_30"]  # slot 31 skipped!
    assert rc_to == 124
    assert rep_to["refresh_rc"] == 124
    assert len(seen_subprocess_calls) == 1
    _cmd_to, kw_to = seen_subprocess_calls[0]
    assert kw_to["timeout"] == 15.0
    assert kw_to["env"]["SUB30_URL"] == "https://fresh30.example.test/sub?token=FRESH_TOK_30"
    assert "SUB30_RELAY" not in kw_to["env"]
    to_err = capsys.readouterr().err
    assert "timed out after 15.0s" in to_err
    assert "FRESH_TOK_30" not in to_err
