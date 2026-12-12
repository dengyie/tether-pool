from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_systemd_python_units_use_tracked_keeper_and_loopback_core():
    core = (ROOT / "deploy/systemd/ip-pool-core.service").read_text()
    mesh = (ROOT / "deploy/systemd/ip-pool-mesh-chain.service").read_text()
    keeper = ROOT / "scripts/service_keeper.sh"
    assert keeper.exists()
    assert "supervise-run.sh" not in core
    assert "supervise-run.sh" not in mesh
    assert "service_keeper.sh api" in core
    assert "service_keeper.sh mesh-chain" in mesh
    assert "--host 127.0.0.1" in core
    assert "EnvironmentFile=/etc/ip-pool-secrets.env" in core
    assert "EnvironmentFile=-/etc/ip-pool-secrets.env" not in core
    assert "ExecStartPre=/opt/ip-pool/scripts/require_gateway_password.sh" in core
    assert "GATEWAY_PASSWORD=" not in core
    assert "GATEWAY_HOST=0.0.0.0" in core


def test_gateway_password_guard_rejects_blank_values(tmp_path):
    import os
    import subprocess

    guard = ROOT / "scripts/require_gateway_password.sh"
    assert guard.exists()
    env = os.environ.copy()
    env["GATEWAY_PASSWORD"] = "   \t"
    result = subprocess.run(["bash", str(guard)], env=env, capture_output=True, text=True)
    assert result.returncode != 0
    env["GATEWAY_PASSWORD"] = "configured-secret"
    result = subprocess.run(["bash", str(guard)], env=env, capture_output=True, text=True)
    assert result.returncode == 0


def test_service_keeper_loads_secrets_and_guards_embedded_gateway():
    keeper = (ROOT / "scripts/service_keeper.sh").read_text()
    assert "/etc/ip-pool-secrets.env" in keeper
    assert "GATEWAY_PASSWORD must be set and non-blank" in keeper
    assert "IP_POOL_EMBED_GATEWAY" in keeper


def test_systemd_bridge_units_use_tracked_bridge_keeper():
    for name in ("ip-pool-dynamic-sub-bridge.service", "ip-pool-static-standalone-bridge.service"):
        text = (ROOT / "deploy/systemd" / name).read_text()
        assert "scripts/bridge_keeper.sh" in text
