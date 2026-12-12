"""tests/test_backbone_p2_scripts.py - Backbone P2 scripts coverage."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import sys
import threading

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]

_lat_spec = importlib.util.spec_from_file_location(
    "backbone_latency_prober", ROOT / "scripts" / "backbone" / "latency_prober.py"
)
latency_prober = importlib.util.module_from_spec(_lat_spec)
_lat_spec.loader.exec_module(latency_prober)

_pol_spec = importlib.util.spec_from_file_location(
    "backbone_render_ingress_policy",
    ROOT / "scripts" / "backbone" / "render_ingress_policy.py",
)
render_policy = importlib.util.module_from_spec(_pol_spec)
_pol_spec.loader.exec_module(render_policy)


def _closed_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def test_scripts_are_executable():
    for rel in (
        "scripts/backbone/latency_prober.py",
        "scripts/backbone/render_ingress_policy.py",
    ):
        mode = os.stat(ROOT / rel).st_mode
        assert mode & stat.S_IXUSR, f"{rel} must be executable"


def test_token_discovery_precedence(monkeypatch):
    for key in (
        "IP_POOL_BACKBONE_TOKEN",
        "IP_POOL_API_TOKEN",
        "IP_POOL_ADMIN_TOKEN",
        "IP_POOL_SERVICE_TOKENS",
    ):
        monkeypatch.delenv(key, raising=False)

    assert latency_prober.resolve_token() == ""
    assert render_policy.resolve_token() == ""

    monkeypatch.setenv("IP_POOL_SERVICE_TOKENS", "other=aaa,backbone=svc-tok")
    assert latency_prober.resolve_token() == "svc-tok"
    assert render_policy.resolve_token() == "svc-tok"

    monkeypatch.setenv("IP_POOL_ADMIN_TOKEN", "adm-tok")
    assert latency_prober.resolve_token() == "adm-tok"

    monkeypatch.setenv("IP_POOL_API_TOKEN", "api-tok")
    assert latency_prober.resolve_token() == "api-tok"

    monkeypatch.setenv("IP_POOL_BACKBONE_TOKEN", "bb-tok")
    assert latency_prober.resolve_token() == "bb-tok"
    assert render_policy.resolve_token() == "bb-tok"


def test_probe_tcp_rtt_open_and_closed():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    port = srv.getsockname()[1]
    try:
        rtt_ms, success_rate = latency_prober.probe_tcp_rtt(
            "127.0.0.1", port, timeout=1.0, samples=2
        )
        assert rtt_ms >= 0.0
        assert success_rate == 1.0
    finally:
        srv.close()

    dead_rtt, dead_rate = latency_prober.probe_tcp_rtt(
        "127.0.0.1", _closed_port(), timeout=0.2, samples=2
    )
    assert dead_rate == 0.0
    assert dead_rtt >= 200.0


def test_latency_prober_dry_run_skips_loopback_and_never_prints_token(monkeypatch, capsys):
    secret = "super-secret-bb-token-999"
    monkeypatch.setenv("IP_POOL_BACKBONE_TOKEN", secret)
    posted = []

    def fake_request(url, token, timeout, payload=None):
        assert token == secret
        if payload is not None:
            posted.append((url, payload))
            return {}
        if "/v1/entries" in url:
            return [
                {"entry_id": "hk-1", "enabled": True},
                {"entry_id": "jp-off", "enabled": False},
            ]
        if "/v1/nodes" in url:
            return [
                {"name": "loopback-v4", "host": "127.0.0.1", "port": 1080},
                {"name": "loopback-v6", "host": "::1", "port": 1080},
                {"name": "loopback-name", "host": "localhost", "port": 1080},
                {"name": "exit-a", "host": "203.0.113.10", "port": 1080},
            ]
        raise AssertionError(f"unexpected url: {url}")

    monkeypatch.setattr(latency_prober, "_request", fake_request)
    monkeypatch.setattr(latency_prober, "probe_tcp_rtt", lambda h, p, t, s=1: (12.5, 1.0))

    rc = latency_prober.main(["--dry-run", "--probe-samples", "2"])
    assert rc == 0
    assert posted == []
    captured = capsys.readouterr()
    assert secret not in captured.out
    assert secret not in captured.err
    data = json.loads(captured.out)
    assert data["dry_run"] is True
    assert data["samples"] == [
        {
            "entry_id": "hk-1",
            "exit_node": "exit-a",
            "rtt_ms": 12.5,
            "success_rate": 1.0,
        }
    ]


def test_latency_prober_batches_up_to_500(monkeypatch):
    monkeypatch.setenv("IP_POOL_API_TOKEN", "tok")
    batches = []

    nodes = [
        {"name": f"exit-{i:04d}", "host": f"198.51.100.{(i % 200) + 1}", "port": 1080}
        for i in range(502)
    ]

    def fake_request(url, token, timeout, payload=None):
        if payload is not None:
            batches.append((url, len(payload["samples"])))
            return {"ok": True}
        if "/v1/nodes" in url:
            return nodes
        raise AssertionError(url)

    monkeypatch.setattr(latency_prober, "_request", fake_request)
    monkeypatch.setattr(latency_prober, "probe_tcp_rtt", lambda h, p, t, s=1: (5.0, 1.0))

    rc = latency_prober.main(["--entry-id", "hk-1", "--limit", "600", "--workers", "4"])
    assert rc == 0
    assert batches == [
        ("http://127.0.0.1:9100/v1/backbone/latency", 500),
        ("http://127.0.0.1:9100/v1/backbone/latency", 2),
    ]


def test_render_ingress_policy_yaml_and_stdlib_fallback(monkeypatch):
    candidates = [
        {
            "name": "exit-hk-01",
            "route_via": "direct",
            "dialer_hint": "socks5",
            "effective_rtt_ms": 18.4,
        },
        {
            "name": "exit-jp-02",
            "route_via": "relay-sg",
            "dialer_hint": "chained",
            "effective_rtt_ms": 42.0,
        },
    ]

    with_pyyaml = render_policy.render_policy_yaml(
        "hk-1", "premium", candidates, target_region="jp", target_service="openai"
    )
    monkeypatch.setattr(render_policy, "yaml", None)
    without_pyyaml = render_policy.render_policy_yaml(
        "hk-1", "premium", candidates, target_region="jp", target_service="openai"
    )

    for text in (with_pyyaml, without_pyyaml):
        assert "route_via=direct" in text
        assert "dialer_hint=socks5" in text
        assert "effective_rtt_ms=18.4" in text
        parsed = yaml.safe_load(text)
        assert parsed == {
            "proxy-groups": [
                {
                    "name": "backbone-hk-1-premium",
                    "type": "fallback",
                    "url": "https://www.gstatic.com/generate_204",
                    "interval": 300,
                    "proxies": ["exit-hk-01", "exit-jp-02"],
                }
            ]
        }


def test_render_ingress_policy_atomic_write_and_mihomo_validation(tmp_path):
    received_queries = []
    secret = "policy-secret-token"

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_GET(self):
            assert self.headers.get("Authorization") == f"Bearer {secret}"
            received_queries.append(self.path)
            body = json.dumps(
                {
                    "entry_id": "hk-1",
                    "entry_region": "hk",
                    "user_tier": "standard",
                    "target_region": "sg",
                    "target_service": None,
                    "generated_at": "2026-12-08T07:00:00Z",
                    "candidates": [
                        {
                            "node_name": "clash-317-pigeonw-17",
                            "host": "10.0.0.17",
                            "port": 1080,
                            "region": "sg",
                            "egress_type": "residential",
                            "tier": "standard",
                            "route_via": "mesh",
                            "dialer_hint": "EasyTier-mesh-socks",
                            "effective_rtt_ms": 775.9,
                            "quality_score": 92.0,
                            "score": 88.5,
                            "reasons": ["tier_match"],
                        },
                        {
                            "node_name": "exit-sg-2",
                            "host": "203.0.113.2",
                            "port": 1080,
                            "region": "sg",
                            "egress_type": "datacenter",
                            "tier": "standard",
                            "route_via": "direct",
                            "dialer_hint": "direct-socks",
                            "effective_rtt_ms": 31.2,
                            "quality_score": 85.0,
                            "score": 82.0,
                            "reasons": [],
                        },
                    ],
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()

    ok_mihomo = tmp_path / "mihomo_ok.sh"
    ok_mihomo.write_text("#!/bin/sh\necho 'configuration file test is successful'\nexit 0\n")
    ok_mihomo.chmod(0o755)

    bad_mihomo = tmp_path / "mihomo_bad.sh"
    bad_mihomo.write_text("#!/bin/sh\necho 'invalid proxy-group' >&2\nexit 1\n")
    bad_mihomo.chmod(0o755)

    out_file = tmp_path / "sub" / "policy.yaml"
    env = os.environ.copy()
    env["IP_POOL_BACKBONE_API_BASE"] = f"http://127.0.0.1:{port}"
    env["IP_POOL_BACKBONE_TOKEN"] = secret

    try:
        # 1. Failing mihomo validation must refuse to write --output
        res_bad = subprocess.run(
            [
                "/usr/bin/python3",
                str(ROOT / "scripts" / "backbone" / "render_ingress_policy.py"),
                "--entry-id",
                "hk-1",
                "--user-tier",
                "standard",
                "--target-region",
                "sg",
                "--limit",
                "5",
                "--validate-mihomo",
                str(bad_mihomo),
                "--output",
                str(out_file),
            ],
            env=env,
            capture_output=True,
            text=True,
        )
        assert res_bad.returncode == 1
        assert not out_file.exists()

        # 2. Passing mihomo validation on /usr/bin/python3 writes atomically
        res_ok = subprocess.run(
            [
                "/usr/bin/python3",
                str(ROOT / "scripts" / "backbone" / "render_ingress_policy.py"),
                "--entry-id",
                "hk-1",
                "--user-tier",
                "standard",
                "--target-region",
                "sg",
                "--limit",
                "5",
                "--validate-mihomo",
                str(ok_mihomo),
                "--output",
                str(out_file),
            ],
            env=env,
            capture_output=True,
            text=True,
        )
        assert res_ok.returncode == 0, res_ok.stderr
        assert out_file.exists()
        assert secret not in res_ok.stdout + res_ok.stderr
        leftovers = [p for p in out_file.parent.iterdir() if p.name.startswith(".render_policy_")]
        assert leftovers == []
        content = out_file.read_text(encoding="utf-8")
        assert "clash-317-pigeonw-17: route_via=mesh dialer_hint=EasyTier-mesh-socks effective_rtt_ms=775.9" in content
        assert "exit-sg-2: route_via=direct dialer_hint=direct-socks effective_rtt_ms=31.2" in content
        parsed = yaml.safe_load(content)
        assert parsed["proxy-groups"][0]["name"] == "backbone-hk-1-standard"
        assert parsed["proxy-groups"][0]["proxies"] == ["clash-317-pigeonw-17", "exit-sg-2"]
        assert any("entry_id=hk-1" in q and "target_region=sg" in q for q in received_queries)

        # 3. Also verify latency_prober runs cleanly under /usr/bin/python3
        res_help = subprocess.run(
            ["/usr/bin/python3", str(ROOT / "scripts" / "backbone" / "latency_prober.py"), "--help"],
            capture_output=True,
            text=True,
        )
        assert res_help.returncode == 0
    finally:
        srv.shutdown()
        srv.server_close()


def test_extract_candidates_policy_decision_response_shape():
    payload = {
        "entry_id": "hk-1",
        "entry_region": "hk",
        "user_tier": "premium",
        "target_region": "us",
        "target_service": "openai",
        "generated_at": "2026-12-08T07:00:00Z",
        "candidates": [
            {
                "node_name": "clash-317-pigeonw-17",
                "host": "10.0.0.17",
                "port": 1080,
                "region": "us",
                "egress_type": "residential",
                "tier": "premium",
                "route_via": "mesh",
                "dialer_hint": "EasyTier-mesh-socks",
                "effective_rtt_ms": 775.9,
                "quality_score": 95.0,
                "score": 91.2,
                "reasons": ["low_rtt", "tier_match"],
            },
            {
                "node_name": "us-native-01",
                "host": "198.51.100.1",
                "port": 1080,
                "region": "us",
                "egress_type": "native_ipv4",
                "tier": "premium",
                "route_via": "direct",
                "dialer_hint": "direct-socks",
                "effective_rtt_ms": None,
                "quality_score": 90.0,
                "score": 84.0,
                "reasons": [],
            },
        ],
    }
    candidates = render_policy._extract_candidates(payload)
    assert candidates == [
        {
            "name": "clash-317-pigeonw-17",
            "route_via": "mesh",
            "dialer_hint": "EasyTier-mesh-socks",
            "effective_rtt_ms": 775.9,
        },
        {
            "name": "us-native-01",
            "route_via": "direct",
            "dialer_hint": "direct-socks",
            "effective_rtt_ms": "-",
        },
    ]
    rendered = render_policy.render_policy_yaml(
        "hk-1", "premium", candidates, target_region="us", target_service="openai"
    )
    assert "clash-317-pigeonw-17: route_via=mesh dialer_hint=EasyTier-mesh-socks effective_rtt_ms=775.9" in rendered
    assert "us-native-01: route_via=direct dialer_hint=direct-socks effective_rtt_ms=-" in rendered
    parsed = yaml.safe_load(rendered)
    assert parsed["proxy-groups"][0]["proxies"] == ["clash-317-pigeonw-17", "us-native-01"]
