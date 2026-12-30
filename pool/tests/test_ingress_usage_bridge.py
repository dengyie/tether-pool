"""tests/test_ingress_usage_bridge.py - Auth /v1/nodes contract & ingress_usage_bridge tests."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import threading
import urllib.error

from fastapi.testclient import TestClient

import api.server
from core.backbone_p2_models import UsageIngestRequest
from core.models import ProxyNode


ROOT = Path(__file__).resolve().parents[1]
BRIDGE_PATH = ROOT / "scripts" / "backbone" / "ingress_usage_bridge.py"

_bridge_spec = importlib.util.spec_from_file_location(
    "backbone_ingress_usage_bridge", BRIDGE_PATH
)
bridge = importlib.util.module_from_spec(_bridge_spec)
_bridge_spec.loader.exec_module(bridge)


def test_ingress_usage_bridge_is_executable():
    mode = os.stat(BRIDGE_PATH).st_mode
    assert mode & stat.S_IXUSR, "ingress_usage_bridge.py must be executable (0755)"


def test_api_auth_backbone_nodes_read_only_least_privilege(monkeypatch, storage):
    storage.upsert_node(
        ProxyNode(
            name="exit-hk-01",
            host="203.0.113.10",
            port=1080,
            region="hk",
            egress_type="native_ipv4",
            status="healthy",
            latency_ms=15.0,
        )
    )
    backbone_tok = "bb-read-secret"
    other_tok = "other-svc-secret"
    admin_tok = "admin-secret"

    monkeypatch.setattr(api.server, "API_TOKEN", "")
    monkeypatch.setattr(api.server, "ADMIN_TOKEN", admin_tok)
    monkeypatch.setattr(
        api.server,
        "SERVICE_TOKENS",
        {"backbone": backbone_tok, "other": other_tok},
    )

    client = TestClient(api.server.app)
    h_bb = {"Authorization": f"Bearer {backbone_tok}"}
    h_other = {"Authorization": f"Bearer {other_tok}"}
    h_admin = {"Authorization": f"Bearer {admin_tok}"}

    # backbone token: read-only GET/HEAD on exact /v1/nodes allowed
    r_list = client.get("/v1/nodes", headers=h_bb)
    assert r_list.status_code == 200
    assert [n["name"] for n in r_list.json()] == ["exit-hk-01"]

    r_filtered = client.get("/v1/nodes?status=healthy&limit=1", headers=h_bb)
    assert r_filtered.status_code == 200
    assert len(r_filtered.json()) == 1

    r_scoped = client.get("/v1/nodes?service=backbone", headers=h_bb)
    assert r_scoped.status_code == 200

    # Auth middleware permits HEAD for backbone (older FastAPI returns 405;
    # Starlette 1.11+/FastAPI 0.170+ auto-serves HEAD on GET routes -> 200).
    r_head = client.head("/v1/nodes", headers=h_bb)
    assert r_head.status_code != 401
    assert r_head.status_code in (200, 405)
    assert client.head("/v1/nodes", headers=h_other).status_code == 401

    # backbone token: writes, subpaths, conflicting service scope, and admin routes denied
    r_post = client.post(
        "/v1/nodes",
        json={
            "name": "inject-node",
            "host": "203.0.113.99",
            "port": 1080,
            "region": "us",
            "egress_type": "datacenter",
        },
        headers=h_bb,
    )
    assert r_post.status_code == 401

    assert client.get("/v1/nodes/exit-hk-01", headers=h_bb).status_code == 401
    assert client.get("/v1/nodes/", headers=h_bb).status_code == 401
    assert client.get("/v1/nodes?service=other", headers=h_bb).status_code == 401
    assert client.get("/v1/entries", headers=h_bb).status_code == 401

    # other service token & unauthenticated denied
    assert client.get("/v1/nodes", headers=h_other).status_code == 401
    assert client.get("/v1/nodes?service=backbone", headers=h_other).status_code == 401
    assert client.get("/v1/nodes").status_code == 401

    # admin token still works on /v1/nodes
    assert client.get("/v1/nodes", headers=h_admin).status_code == 200

    # global API_TOKEN mode also permits backbone token on GET /v1/nodes without leaking others
    monkeypatch.setattr(api.server, "API_TOKEN", "global-api-secret")
    assert client.get("/v1/nodes", headers=h_bb).status_code == 200
    assert client.get("/v1/nodes", headers=h_other).status_code == 401
    assert client.post("/v1/nodes", json={}, headers=h_bb).status_code == 401


def test_token_resolution_precedence(monkeypatch):
    for key in (
        "IP_POOL_API_TOKEN",
        "IP_POOL_ADMIN_TOKEN",
        "IP_POOL_BACKBONE_TOKEN",
        "IP_POOL_SERVICE_TOKENS",
    ):
        monkeypatch.delenv(key, raising=False)

    assert bridge.resolve_token() == ""

    monkeypatch.setenv("IP_POOL_SERVICE_TOKENS", "other=aaa,backbone=svc-bb-tok")
    assert bridge.resolve_token() == "svc-bb-tok"

    monkeypatch.setenv("IP_POOL_BACKBONE_TOKEN", "bb-tok")
    assert bridge.resolve_token() == "bb-tok"

    monkeypatch.setenv("IP_POOL_ADMIN_TOKEN", "adm-tok")
    assert bridge.resolve_token() == "adm-tok"

    monkeypatch.setenv("IP_POOL_API_TOKEN", "api-tok")
    assert bridge.resolve_token() == "api-tok"


def test_jsonl_parsing_filtering_and_malformed_lines(tmp_path, monkeypatch, capsys):
    secret = "secret-admin-tok-xyz"
    monkeypatch.setenv("IP_POOL_ADMIN_TOKEN", secret)
    monkeypatch.delenv("IP_POOL_API_TOKEN", raising=False)

    log_file = tmp_path / "traffic-ingest.log"
    state_file = tmp_path / "state" / "bridge_state.json"

    lines = [
        json.dumps({"user": "mango", "node": "tebi-relay", "up": 5000, "down": 9000, "at": 1796716883}),
        "",
        "{broken json line",
        "[1, 2, 3]",
        json.dumps({"user": "mango", "node": "huawei-sh-1", "up": -1, "down": 100, "at": 1796716883}),
        json.dumps({"user": "mango", "node": "huawei-sh-1", "up": True, "down": 100, "at": 1796716883}),
        json.dumps({"user": "mango", "node": "huawei-sh-1", "up": 10.5, "down": 100, "at": 1796716883}),
        json.dumps({"user": "mango", "node": "huawei-sh-1", "up": 100, "down": 200}),
        json.dumps({"user": "mango", "node": "huawei-sh-1", "up": 100, "down": 250, "at": 1796716883, "batch_id": "ignored"}),
        json.dumps({"user": "mango", "node": "huawei-sh-1", "up": 400, "down": 750, "at": 1796716893}),
        json.dumps({"user": "mango", "node": "hk-azure-1", "up": 0, "down": 1024, "at": 1796716903}),
    ]
    log_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

    posted = []

    def fake_request(url, token, timeout, payload=None):
        assert token == secret
        if payload is None:
            assert url.endswith("/v1/entries?limit=500")
            return [
                {"entry_id": "huawei-sh-1", "enabled": True},
                {"entry_id": "hk-azure-1", "enabled": False},
            ]
        posted.append((url, payload))
        return {"batch_id": payload["batch_id"], "accepted": len(payload["records"]), "duplicate": False}

    monkeypatch.setattr(bridge, "_request", fake_request)

    rc = bridge.main(["--log-path", str(log_file), "--state-file", str(state_file)])
    assert rc == 0

    captured = capsys.readouterr()
    assert secret not in captured.out
    assert secret not in captured.err
    assert "skipping" in captured.err

    assert len(posted) == 1
    url, body = posted[0]
    assert url.endswith("/v1/backbone/usage/ingest")
    parsed_req = UsageIngestRequest.model_validate(body)
    assert parsed_req.date_utc == "2026-12-08"
    assert len(parsed_req.batch_id) <= 128
    assert re.fullmatch(r"bridge-2026-12-08-[0-9a-f]{24}", parsed_req.batch_id)
    assert [r.model_dump() for r in parsed_req.records] == [
        {
            "exit_node": "ingress:hk-azure-1",
            "bytes_in": 1024,
            "bytes_out": 0,
            "connections": 1,
            "entry_id": "hk-azure-1",
        },
        {
            "exit_node": "ingress:huawei-sh-1",
            "bytes_in": 1000,
            "bytes_out": 500,
            "connections": 2,
            "entry_id": "huawei-sh-1",
        },
    ]

    saved = json.loads(state_file.read_text(encoding="utf-8"))
    assert saved["inode"] == log_file.stat().st_ino
    assert saved["offset"] == log_file.stat().st_size
    assert list(state_file.parent.glob(".ingress_bridge_state_*")) == []


def test_bridge_reuses_share_outbox_batch_id_for_idempotent_double_write():
    raw = (
        json.dumps({
            "user": "mango", "node": "huawei-sh-1", "up": 100, "down": 200,
            "at": 1796716883, "batch_id": "share-deterministic-batch",
        }) + "\n"
    ).encode()
    grouped, matched, skipped, malformed, digests, identified = bridge._aggregate_slice(
        raw, {"huawei-sh-1"}, 0)
    payloads = bridge._build_batch_payloads(
        grouped, 1, 0, len(raw), raw,
        day_digests=digests,
        identified_batches=identified,
    )
    assert (matched, skipped, malformed) == (1, 0, 0)
    assert len(payloads) == 1
    assert payloads[0]["batch_id"] == "share-deterministic-batch"
    assert payloads[0]["records"] == [{
        "exit_node": "ingress:huawei-sh-1",
        "bytes_in": 200,
        "bytes_out": 100,
        "connections": 1,
        "entry_id": "huawei-sh-1",
    }]


def test_cursor_persistence_incremental_and_only_tebi_relay(tmp_path, monkeypatch):
    monkeypatch.setenv("IP_POOL_SERVICE_TOKENS", "backbone=bb-tok")
    monkeypatch.delenv("IP_POOL_API_TOKEN", raising=False)
    monkeypatch.delenv("IP_POOL_ADMIN_TOKEN", raising=False)
    monkeypatch.delenv("IP_POOL_BACKBONE_TOKEN", raising=False)

    log_file = tmp_path / "traffic.log"
    state_file = tmp_path / "state.json"

    line1 = json.dumps({"user": "mango", "node": "huawei-sh-1", "up": 10, "down": 20, "at": 1796716883}) + "\n"
    log_file.write_text(line1, encoding="utf-8")

    posted = []

    def fake_request(url, token, timeout, payload=None):
        assert token == "bb-tok"
        assert payload is not None
        posted.append(payload)
        return {"batch_id": payload["batch_id"], "accepted": len(payload["records"]), "duplicate": False}

    monkeypatch.setattr(bridge, "_request", fake_request)

    assert bridge.main([
        "--once",
        "--entries", "huawei-sh-1,hk-azure-1",
        "--log-path", str(log_file),
        "--state-file", str(state_file),
    ]) == 0
    assert len(posted) == 1
    offset1 = json.loads(state_file.read_text(encoding="utf-8"))["offset"]
    assert offset1 == len(line1.encode("utf-8"))

    # Second pass with no new bytes: 0 POSTs
    assert bridge.main([
        "--entries", "huawei-sh-1,hk-azure-1",
        "--log-path", str(log_file),
        "--state-file", str(state_file),
    ]) == 0
    assert len(posted) == 1

    # Append tebi-relay only: 0 POSTs, cursor still advances
    relay_line = json.dumps({"user": "mango", "node": "tebi-relay", "up": 999, "down": 999, "at": 1796716890}) + "\n"
    with open(log_file, "a", encoding="utf-8") as f:
        f.write(relay_line)

    assert bridge.main([
        "--entries", "huawei-sh-1,hk-azure-1",
        "--log-path", str(log_file),
        "--state-file", str(state_file),
    ]) == 0
    assert len(posted) == 1
    offset2 = json.loads(state_file.read_text(encoding="utf-8"))["offset"]
    assert offset2 == offset1 + len(relay_line.encode("utf-8"))

    # Append new backbone line: reads incrementally from offset2
    line3 = json.dumps({"user": "mango", "node": "hk-azure-1", "up": 77, "down": 88, "at": 1796716900}) + "\n"
    with open(log_file, "a", encoding="utf-8") as f:
        f.write(line3)

    assert bridge.main([
        "--entries", "huawei-sh-1,hk-azure-1",
        "--log-path", str(log_file),
        "--state-file", str(state_file),
    ]) == 0
    assert len(posted) == 2
    assert posted[1]["records"] == [
        {
            "exit_node": "ingress:hk-azure-1",
            "bytes_in": 88,
            "bytes_out": 77,
            "connections": 1,
            "entry_id": "hk-azure-1",
        }
    ]
    offset3 = json.loads(state_file.read_text(encoding="utf-8"))["offset"]
    assert offset3 == offset2 + len(line3.encode("utf-8"))


def test_partial_trailing_line_stops_at_last_newline(tmp_path, monkeypatch):
    monkeypatch.setenv("IP_POOL_BACKBONE_TOKEN", "bb-tok")

    log_file = tmp_path / "traffic.log"
    state_file = tmp_path / "state.json"

    line1 = json.dumps({"user": "mango", "node": "huawei-sh-1", "up": 100, "down": 200, "at": 1796716883}) + "\n"
    partial = '{"user": "mango", "node": "huawei-sh-1", "up": 300'
    log_file.write_text(line1 + partial, encoding="utf-8")

    posted = []
    monkeypatch.setattr(
        bridge,
        "_request",
        lambda url, token, timeout, payload=None: posted.append(payload) or {},
    )

    assert bridge.main([
        "--entries", "huawei-sh-1",
        "--log-path", str(log_file),
        "--state-file", str(state_file),
    ]) == 0
    assert len(posted) == 1
    assert posted[0]["records"][0]["bytes_in"] == 200
    assert posted[0]["records"][0]["bytes_out"] == 100
    saved_offset = json.loads(state_file.read_text(encoding="utf-8"))["offset"]
    assert saved_offset == len(line1.encode("utf-8"))

    # Re-run while trailing line is still incomplete -> no POST, cursor unchanged
    assert bridge.main([
        "--entries", "huawei-sh-1",
        "--log-path", str(log_file),
        "--state-file", str(state_file),
    ]) == 0
    assert len(posted) == 1
    assert json.loads(state_file.read_text(encoding="utf-8"))["offset"] == saved_offset

    # Complete the partial line with trailing \n
    with open(log_file, "a", encoding="utf-8") as f:
        f.write(', "down": 400, "at": 1796716890}\n')

    assert bridge.main([
        "--entries", "huawei-sh-1",
        "--log-path", str(log_file),
        "--state-file", str(state_file),
    ]) == 0
    assert len(posted) == 2
    assert posted[1]["records"][0]["bytes_in"] == 400
    assert posted[1]["records"][0]["bytes_out"] == 300
    assert json.loads(state_file.read_text(encoding="utf-8"))["offset"] == log_file.stat().st_size


def test_inode_change_and_truncation_reset(tmp_path, monkeypatch):
    monkeypatch.setenv("IP_POOL_BACKBONE_TOKEN", "bb-tok")

    log_file = tmp_path / "traffic.log"
    state_file = tmp_path / "state.json"

    initial = (
        json.dumps({"user": "mango", "node": "huawei-sh-1", "up": 1000, "down": 2000, "at": 1796716883}) + "\n"
        + json.dumps({"user": "mango", "node": "huawei-sh-1", "up": 1000, "down": 2000, "at": 1796716884}) + "\n"
    )
    log_file.write_text(initial, encoding="utf-8")

    posted = []
    monkeypatch.setattr(
        bridge,
        "_request",
        lambda url, token, timeout, payload=None: posted.append(payload) or {},
    )

    assert bridge.main([
        "--entries", "huawei-sh-1",
        "--log-path", str(log_file),
        "--state-file", str(state_file),
    ]) == 0
    old_state = json.loads(state_file.read_text(encoding="utf-8"))
    assert old_state["offset"] == len(initial.encode("utf-8"))

    # 1. Truncation on same inode with partial line first, then completion
    with open(log_file, "r+b") as f:
        f.truncate(0)
        f.write(b'{"user":"mango","node":"huawei-sh-1"')
    assert log_file.stat().st_ino == old_state["inode"]
    assert bridge.main([
        "--entries", "huawei-sh-1",
        "--log-path", str(log_file),
        "--state-file", str(state_file),
    ]) == 0
    assert len(posted) == 1
    assert json.loads(state_file.read_text(encoding="utf-8"))["offset"] == 0

    with open(log_file, "ab") as f:
        f.write(b',"up":55,"down":66,"at":1796716890}\n')
    assert bridge.main([
        "--entries", "huawei-sh-1",
        "--log-path", str(log_file),
        "--state-file", str(state_file),
    ]) == 0
    assert len(posted) == 2
    assert posted[1]["records"][0]["bytes_in"] == 66
    assert posted[1]["records"][0]["bytes_out"] == 55

    # 2. Rotation (inode change) even when new file is LARGER than previous offset
    with open(log_file, "rb") as held_old_fd:
        rotated_tmp = tmp_path / "traffic.log.new"
        new_lines = "\n".join(
            json.dumps({"user": "mango", "node": "hk-azure-1", "up": 10, "down": 20, "at": 1796716900 + i})
            for i in range(5)
        ) + "\n"
        rotated_tmp.write_text(new_lines, encoding="utf-8")
        os.replace(rotated_tmp, log_file)
        assert log_file.stat().st_ino != old_state["inode"]
        _ = held_old_fd.fileno()

    assert bridge.main([
        "--entries", "huawei-sh-1,hk-azure-1",
        "--log-path", str(log_file),
        "--state-file", str(state_file),
    ]) == 0
    assert len(posted) == 3
    assert posted[2]["records"][0]["entry_id"] == "hk-azure-1"
    assert posted[2]["records"][0]["bytes_in"] == 100
    assert posted[2]["records"][0]["bytes_out"] == 50
    assert posted[2]["records"][0]["connections"] == 5
    new_state = json.loads(state_file.read_text(encoding="utf-8"))
    assert new_state["inode"] == log_file.stat().st_ino
    assert new_state["offset"] == log_file.stat().st_size


def test_deterministic_batch_id_and_storage_idempotency(tmp_path, monkeypatch, storage):
    monkeypatch.setenv("IP_POOL_API_TOKEN", "api-tok")
    monkeypatch.setattr(api.server, "API_TOKEN", "api-tok")
    monkeypatch.setattr(api.server, "ADMIN_TOKEN", "")
    monkeypatch.setattr(api.server, "SERVICE_TOKENS", {})

    log_file = tmp_path / "traffic.log"
    state_file = tmp_path / "state.json"
    raw_bytes = (
        json.dumps({"user": "mango", "node": "huawei-sh-1", "up": 123, "down": 456, "at": 1796716883}) + "\n"
    ).encode("utf-8")
    log_file.write_bytes(raw_bytes)
    ino = log_file.stat().st_ino

    day_sha = hashlib.sha256(b"0:" + raw_bytes).hexdigest()
    expected_digest = hashlib.sha256(
        f"{ino}:0:2026-12-08:{day_sha}".encode("utf-8")
    ).hexdigest()[:24]
    expected_batch_id = f"bridge-2026-12-08-{expected_digest}"

    client = TestClient(api.server.app)
    seen_responses = []

    def live_client_request(url, token, timeout, payload=None):
        assert payload is not None
        res = client.post(
            "/v1/backbone/usage/ingest",
            json=payload,
            headers={"Authorization": f"Bearer {token}"},
        )
        assert res.status_code == 200
        seen_responses.append(res.json())
        return res.json()

    monkeypatch.setattr(bridge, "_request", live_client_request)

    assert bridge.main([
        "--entries", "huawei-sh-1",
        "--log-path", str(log_file),
        "--state-file", str(state_file),
    ]) == 0
    assert seen_responses[0] == {"batch_id": expected_batch_id, "accepted": 1, "duplicate": False}

    # Simulate crash recovery / cursor reset before state persistence -> identical batch_id deduplicated
    state_file.unlink()
    assert bridge.main([
        "--entries", "huawei-sh-1",
        "--log-path", str(log_file),
        "--state-file", str(state_file),
    ]) == 0
    assert seen_responses[1] == {"batch_id": expected_batch_id, "accepted": 0, "duplicate": True}

    summary = storage.get_exit_usage_summary(date_utc="2026-12-08")
    assert summary.total_bytes_in == 456
    assert summary.total_bytes_out == 123
    assert summary.total_connections == 1


def test_multiday_grouping_and_max_500_chunking(tmp_path, monkeypatch):
    monkeypatch.setenv("IP_POOL_BACKBONE_TOKEN", "bb-tok")

    log_file = tmp_path / "traffic.log"
    state_file = tmp_path / "state.json"

    # 2026-12-07T23:59:59Z = 1796687999, 2026-12-08T00:00:01Z = 1796688001
    lines = [
        json.dumps({"user": "mango", "node": "huawei-sh-1", "up": 10, "down": 20, "at": 1796687990}),
        json.dumps({"user": "mango", "node": "huawei-sh-1", "up": 15, "down": 25, "at": 1796687999}),
        json.dumps({"user": "mango", "node": "hk-azure-1", "up": 100, "down": 200, "at": 1796688001}),
        json.dumps({"user": "mango", "node": "huawei-sh-1", "up": 50, "down": 60, "at": 1796688010}),
    ]
    log_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

    posted = []
    monkeypatch.setattr(
        bridge,
        "_request",
        lambda url, token, timeout, payload=None: posted.append(payload) or {},
    )

    assert bridge.main([
        "--entries", "huawei-sh-1,hk-azure-1",
        "--log-path", str(log_file),
        "--state-file", str(state_file),
    ]) == 0

    assert len(posted) == 2
    assert posted[0]["date_utc"] == "2026-12-07"
    assert posted[0]["records"] == [
        {
            "exit_node": "ingress:huawei-sh-1",
            "bytes_in": 45,
            "bytes_out": 25,
            "connections": 2,
            "entry_id": "huawei-sh-1",
        }
    ]
    assert posted[1]["date_utc"] == "2026-12-08"
    assert posted[1]["records"] == [
        {
            "exit_node": "ingress:hk-azure-1",
            "bytes_in": 200,
            "bytes_out": 100,
            "connections": 1,
            "entry_id": "hk-azure-1",
        },
        {
            "exit_node": "ingress:huawei-sh-1",
            "bytes_in": 60,
            "bytes_out": 50,
            "connections": 1,
            "entry_id": "huawei-sh-1",
        },
    ]

    # > 500 records in single day splits into <= 500 record requests
    big_day = {
        f"entry-{i:04d}": {"bytes_in": i, "bytes_out": i * 2, "connections": 1}
        for i in range(505)
    }
    chunked = bridge._build_batch_payloads(
        {"2026-12-08": big_day}, 99, 0, 1000, b"x"
    )
    assert [len(b["records"]) for b in chunked] == [500, 5]
    assert chunked[0]["batch_id"] != chunked[1]["batch_id"]
    for b in chunked:
        UsageIngestRequest.model_validate(b)


def test_dry_run_and_cursor_not_advanced_on_http_failure(tmp_path, monkeypatch, capsys):
    secret = "super-secret-bridge-tok"
    monkeypatch.setenv("IP_POOL_BACKBONE_TOKEN", secret)

    log_file = tmp_path / "traffic.log"
    state_file = tmp_path / "state.json"
    log_file.write_text(
        json.dumps({"user": "mango", "node": "huawei-sh-1", "up": 10, "down": 20, "at": 1796687999}) + "\n"
        + json.dumps({"user": "mango", "node": "huawei-sh-1", "up": 30, "down": 40, "at": 1796688001}) + "\n",
        encoding="utf-8",
    )

    calls = []

    def fail_on_second(url, token, timeout, payload=None):
        calls.append(payload)
        if len(calls) == 2:
            raise urllib.error.HTTPError(url, 503, "Service Unavailable", {}, None)
        return {"accepted": 1, "duplicate": False}

    monkeypatch.setattr(bridge, "_request", fail_on_second)

    # Dry-run: zero HTTP calls, state file untouched, token never leaked
    rc_dry = bridge.main([
        "--dry-run",
        "--entries", "huawei-sh-1",
        "--log-path", str(log_file),
        "--state-file", str(state_file),
    ])
    assert rc_dry == 0
    assert calls == []
    assert not state_file.exists()
    cap_dry = capsys.readouterr()
    assert secret not in cap_dry.out
    assert secret not in cap_dry.err
    dry_json = json.loads(cap_dry.out)
    assert dry_json["dry_run"] is True
    assert len(dry_json["batches"]) == 2

    # Partial failure across multi-day POSTs: cursor MUST NOT advance
    rc_fail = bridge.main([
        "--entries", "huawei-sh-1",
        "--log-path", str(log_file),
        "--state-file", str(state_file),
    ])
    assert rc_fail == 1
    assert len(calls) == 2
    assert not state_file.exists()
    cap_fail = capsys.readouterr()
    assert secret not in cap_fail.out
    assert secret not in cap_fail.err


def test_multiday_partial_failure_retry_with_appended_next_day_no_double_count(
    tmp_path, monkeypatch, storage
):
    monkeypatch.setenv("IP_POOL_API_TOKEN", "api-tok")
    monkeypatch.setattr(api.server, "API_TOKEN", "api-tok")
    monkeypatch.setattr(api.server, "ADMIN_TOKEN", "")
    monkeypatch.setattr(api.server, "SERVICE_TOKENS", {})

    log_file = tmp_path / "traffic.log"
    state_file = tmp_path / "state.json"

    # Initial slice: 2026-12-07 (2 lines) + 2026-12-08 (1 line)
    initial_lines = [
        json.dumps({"user": "mango", "node": "huawei-sh-1", "up": 100, "down": 200, "at": 1796687990}),
        json.dumps({"user": "mango", "node": "hk-azure-1", "up": 50, "down": 75, "at": 1796687999}),
        json.dumps({"user": "mango", "node": "huawei-sh-1", "up": 300, "down": 400, "at": 1796688001}),
    ]
    log_file.write_text("\n".join(initial_lines) + "\n", encoding="utf-8")

    client = TestClient(api.server.app)
    fail_day8 = True
    posted_responses = []

    def live_client_request(url, token, timeout, payload=None):
        assert payload is not None
        if fail_day8 and payload["date_utc"] == "2026-12-08":
            raise urllib.error.HTTPError(url, 503, "Service Unavailable", {}, None)
        res = client.post(
            "/v1/backbone/usage/ingest",
            json=payload,
            headers={"Authorization": f"Bearer {token}"},
        )
        assert res.status_code == 200
        body = res.json()
        posted_responses.append((payload["date_utc"], payload["batch_id"], body))
        return body

    monkeypatch.setattr(bridge, "_request", live_client_request)

    # First run: 2026-12-07 commits, 2026-12-08 fails -> cursor must NOT advance
    rc1 = bridge.main([
        "--entries", "huawei-sh-1,hk-azure-1",
        "--log-path", str(log_file),
        "--state-file", str(state_file),
    ])
    assert rc1 == 1
    assert not state_file.exists()
    assert len(posted_responses) == 1
    first_day7_date, first_day7_batch_id, first_day7_resp = posted_responses[0]
    assert first_day7_date == "2026-12-07"
    assert first_day7_resp["duplicate"] is False

    # Append additional 2026-12-08 lines + non-backbone lines before retry
    appended_lines = [
        json.dumps({"user": "mango", "node": "tebi-relay", "up": 9999, "down": 9999, "at": 1796688005}),
        json.dumps({"user": "mango", "node": "huawei-sh-1", "up": 150, "down": 250, "at": 1796688010}),
        json.dumps({"user": "mango", "node": "hk-azure-1", "up": 40, "down": 60, "at": 1796688020}),
    ]
    with open(log_file, "a", encoding="utf-8") as handle:
        handle.write("\n".join(appended_lines) + "\n")

    # Retry succeeds
    fail_day8 = False
    rc2 = bridge.main([
        "--entries", "huawei-sh-1,hk-azure-1",
        "--log-path", str(log_file),
        "--state-file", str(state_file),
    ])
    assert rc2 == 0
    assert json.loads(state_file.read_text(encoding="utf-8"))["offset"] == log_file.stat().st_size

    assert len(posted_responses) == 3
    retry_day7_date, retry_day7_batch_id, retry_day7_resp = posted_responses[1]
    assert retry_day7_date == "2026-12-07"
    assert retry_day7_batch_id == first_day7_batch_id
    assert retry_day7_resp["duplicate"] is True
    assert retry_day7_resp["accepted"] == 0

    retry_day8_date, _, retry_day8_resp = posted_responses[2]
    assert retry_day8_date == "2026-12-08"
    assert retry_day8_resp["duplicate"] is False

    summary_day7 = storage.get_exit_usage_summary(date_utc="2026-12-07")
    assert summary_day7.total_bytes_in == 275
    assert summary_day7.total_bytes_out == 150
    assert summary_day7.total_connections == 2

    summary_day8 = storage.get_exit_usage_summary(date_utc="2026-12-08")
    assert summary_day8.total_bytes_in == 710
    assert summary_day8.total_bytes_out == 490
    assert summary_day8.total_connections == 3


def test_bridge_skips_cleanly_when_lock_held(tmp_path, monkeypatch, capsys):
    secret = "lock-test-admin-secret"
    monkeypatch.setenv("IP_POOL_ADMIN_TOKEN", secret)
    monkeypatch.delenv("IP_POOL_API_TOKEN", raising=False)
    monkeypatch.delenv("IP_POOL_BACKBONE_TOKEN", raising=False)
    monkeypatch.delenv("IP_POOL_SERVICE_TOKENS", raising=False)

    log_file = tmp_path / "traffic.log"
    state_file = tmp_path / "state" / "ingress_bridge_state.json"
    state_file.parent.mkdir(parents=True, exist_ok=True)
    log_file.write_text(
        json.dumps({"user": "mango", "node": "huawei-sh-1", "up": 120, "down": 340, "at": 1796716883}) + "\n",
        encoding="utf-8",
    )
    initial_state = json.dumps({"inode": log_file.stat().st_ino, "offset": 0}, sort_keys=True) + "\n"
    state_file.write_text(initial_state, encoding="utf-8")

    http_calls = []

    def fake_request(url, token, timeout, payload=None):
        http_calls.append((url, payload))
        return {"batch_id": payload["batch_id"], "accepted": 1, "duplicate": False}

    monkeypatch.setattr(bridge, "_request", fake_request)

    lock_path = state_file.with_name(state_file.name + ".lock")
    lock_fh = open(lock_path, "a+", encoding="utf-8")
    try:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

        # Normal run skips immediately with exit 0, zero HTTP calls, cursor unchanged
        rc_locked = bridge.main([
            "--log-path", str(log_file),
            "--state-file", str(state_file),
        ])
        assert rc_locked == 0
        assert http_calls == []
        assert state_file.read_text(encoding="utf-8") == initial_state
        cap_locked = capsys.readouterr()
        assert "another instance holds lock" in cap_locked.out
        assert secret not in cap_locked.out + cap_locked.err

        # --dry-run still succeeds without blocking on the held lock
        rc_dry = bridge.main([
            "--dry-run",
            "--entries", "huawei-sh-1",
            "--log-path", str(log_file),
            "--state-file", str(state_file),
        ])
        assert rc_dry == 0
        assert http_calls == []
        assert state_file.read_text(encoding="utf-8") == initial_state
        cap_dry = capsys.readouterr()
        dry_json = json.loads(cap_dry.out)
        assert dry_json["dry_run"] is True
        assert len(dry_json["batches"]) == 1
    finally:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
        lock_fh.close()

    # Once lock is released, normal run proceeds and advances cursor
    rc_unlocked = bridge.main([
        "--entries", "huawei-sh-1",
        "--log-path", str(log_file),
        "--state-file", str(state_file),
    ])
    assert rc_unlocked == 0
    assert len(http_calls) == 1
    assert json.loads(state_file.read_text(encoding="utf-8"))["offset"] == log_file.stat().st_size


def test_usr_bin_python3_help_and_live_http_smoke(tmp_path):
    res_help = subprocess.run(
        ["/usr/bin/python3", str(BRIDGE_PATH), "--help"],
        capture_output=True,
        text=True,
    )
    assert res_help.returncode == 0, res_help.stderr

    admin_secret = "smoke-admin-secret"
    bb_secret = "smoke-bb-secret"
    received = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_GET(self):
            assert self.path == "/v1/entries?limit=500"
            assert self.headers.get("Authorization") == f"Bearer {admin_secret}"
            body = json.dumps([
                {"entry_id": "huawei-sh-1", "enabled": True},
                {"entry_id": "hk-azure-1", "enabled": True},
            ]).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            assert self.path == "/v1/backbone/usage/ingest"
            assert self.headers.get("Authorization") == f"Bearer {admin_secret}"
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            received.append(payload)
            body = json.dumps({"batch_id": payload["batch_id"], "accepted": len(payload["records"]), "duplicate": False}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()

    log_file = tmp_path / "traffic-ingest.log"
    state_file = tmp_path / "ingress_bridge_state.json"
    log_file.write_text(
        json.dumps({"user": "mango", "node": "tebi-relay", "up": 5, "down": 5, "at": 1796716880}) + "\n"
        + json.dumps({"user": "mango", "node": "huawei-sh-1", "up": 1000, "down": 2000, "at": 1796716883}) + "\n",
        encoding="utf-8",
    )

    env = os.environ.copy()
    env.pop("IP_POOL_API_TOKEN", None)
    env.pop("IP_POOL_BACKBONE_TOKEN", None)
    env["IP_POOL_ADMIN_TOKEN"] = admin_secret
    env["IP_POOL_SERVICE_TOKENS"] = f"backbone={bb_secret}"
    env["IP_POOL_BACKBONE_API_BASE"] = f"http://127.0.0.1:{port}"

    try:
        res = subprocess.run(
            [
                "/usr/bin/python3",
                str(BRIDGE_PATH),
                "--log-path", str(log_file),
                "--state-file", str(state_file),
            ],
            env=env,
            capture_output=True,
            text=True,
        )
        assert res.returncode == 0, res.stderr
        assert admin_secret not in res.stdout + res.stderr
        assert bb_secret not in res.stdout + res.stderr
        assert len(received) == 1
        assert received[0]["records"][0]["exit_node"] == "ingress:huawei-sh-1"
        assert json.loads(state_file.read_text(encoding="utf-8"))["offset"] == log_file.stat().st_size
    finally:
        srv.shutdown()
        srv.server_close()


def test_ingress_and_gateway_reconcile_directional_bytes_match(
    tmp_path, monkeypatch, storage
):
    monkeypatch.setenv("IP_POOL_API_TOKEN", "api-tok")
    monkeypatch.setattr(api.server, "API_TOKEN", "api-tok")
    monkeypatch.setattr(api.server, "ADMIN_TOKEN", "")
    monkeypatch.setattr(api.server, "SERVICE_TOKENS", {})

    log_file = tmp_path / "traffic.log"
    state_file = tmp_path / "state.json"
    log_file.write_text(
        json.dumps(
            {
                "user": "mango",
                "node": "huawei-sh-1",
                "up": 8751,
                "down": 23944,
                "at": 1796716883,
            }
        )
        + "\n",
        encoding="utf-8",
    )

    client = TestClient(api.server.app)

    def live_client_request(url, token, timeout, payload=None):
        assert payload is not None
        res = client.post(
            "/v1/backbone/usage/ingest",
            json=payload,
            headers={"Authorization": f"Bearer {token}"},
        )
        assert res.status_code == 200
        return res.json()

    monkeypatch.setattr(bridge, "_request", live_client_request)

    assert (
        bridge.main(
            [
                "--entries",
                "huawei-sh-1",
                "--log-path",
                str(log_file),
                "--state-file",
                str(state_file),
            ]
        )
        == 0
    )

    storage.record_gateway_exit_usage(
        [("aws-tokyo-warp-01", 23944, 8751, 1, "gateway:huawei-sh-1")],
        date_utc="2026-12-08",
    )

    res = client.get(
        "/v1/backbone/reconcile?date_utc=2026-12-08",
        headers={"Authorization": "Bearer api-tok"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["ingress_bytes_in"] == body["exit_bytes_in"] == 23944
    assert body["ingress_bytes_out"] == body["exit_bytes_out"] == 8751
    assert body["drift_bytes"] == 0
    assert body["drift_ratio"] == 0.0
    assert body["alert"] is False
