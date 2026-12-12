from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_systemd_python_units_use_scoped_secrets_loader_and_mesh_bind():
    core = (ROOT / "deploy/systemd/ip-pool-core.service").read_text(encoding="utf-8")
    mesh = (ROOT / "deploy/systemd/ip-pool-mesh-chain.service").read_text(encoding="utf-8")
    assert "supervise-run.sh" not in core
    assert "supervise-run.sh" not in mesh
    assert "service_keeper.sh" not in core
    assert "service_keeper.sh" not in mesh
    assert "EnvironmentFile=" not in core
    assert "EnvironmentFile=" not in mesh
    assert "scripts/secrets_env.py --scope core --check-gateway-password --check-only" in core
    assert "scripts/secrets_env.py --scope core --check-gateway-password -- /opt/ip-pool/.venv/bin/uvicorn api.server:app --host ${IP_POOL_API_HOST} --port 9100 --workers 1 --log-config /opt/ip-pool/config/uvicorn-logging.json" in core
    assert "Environment=IP_POOL_API_HOST=10.144.144.14" in core
    assert "Environment=IP_POOL_EXPORT_RELAY_HOST=10.144.144.14" in core
    assert "GATEWAY_PASSWORD=" not in core
    assert "GATEWAY_HOST=0.0.0.0" in core
    assert "scripts/secrets_env.py --scope mesh-chain -- /opt/ip-pool/.venv/bin/python3 gateway/mesh_chain_proxy.py" in mesh


def test_supervisor_units_use_direct_exec_without_keeper_wrappers():
    core = (ROOT / "deploy/supervisor/ip-pool-core.conf").read_text(encoding="utf-8")
    mesh = (ROOT / "deploy/supervisor/ip-pool-mesh-chain.conf").read_text(encoding="utf-8")
    dyn = (ROOT / "deploy/supervisor/ip-pool-dynamic-sub-bridge.conf").read_text(encoding="utf-8")
    sta = (ROOT / "deploy/supervisor/ip-pool-static-standalone-bridge.conf").read_text(encoding="utf-8")
    for text in (core, mesh, dyn, sta):
        assert "service_keeper.sh" not in text
        assert "bridge_keeper.sh" not in text
        assert "\nminfds=" not in text
        assert b"\r" not in text.encode("utf-8")
    assert "scripts/secrets_env.py --scope core --check-gateway-password -- /opt/ip-pool/.venv/bin/uvicorn api.server:app --host 0.0.0.0 --port 9100 --workers 1 --log-config /opt/ip-pool/config/uvicorn-logging.json" in core
    assert "scripts/secrets_env.py --scope mesh-chain -- /opt/ip-pool/.venv/bin/python3 gateway/mesh_chain_proxy.py" in mesh
    assert "/opt/ip-pool/bin/mihomo -d /opt/ip-pool/config/dynamic-sub-bridge -f /opt/ip-pool/config/dynamic-sub-bridge.yaml" in dyn
    assert "/opt/ip-pool/bin/mihomo -d /opt/ip-pool/config/static-standalone-bridge -f /opt/ip-pool/config/static-standalone-bridge.yaml" in sta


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

    # Also verify IP_POOL_SECRETS_FILE fallback when GATEWAY_PASSWORD is unset in parent env
    sec = tmp_path / "secrets.env"
    sec.write_text("GATEWAY_PASSWORD=from-file-pw\n", encoding="utf-8")
    env2 = {k: v for k, v in os.environ.items() if k != "GATEWAY_PASSWORD"}
    env2["IP_POOL_SECRETS_FILE"] = str(sec)
    res_file = subprocess.run(["bash", str(guard)], env=env2, capture_output=True, text=True)
    assert res_file.returncode == 0


def test_service_keeper_loads_scoped_secrets_and_guards_embedded_gateway():
    keeper = (ROOT / "scripts/service_keeper.sh").read_text(encoding="utf-8")
    assert "secrets_env.py" in keeper
    assert "--scope core" in keeper
    assert "--check-only" in keeper


def test_systemd_bridge_units_run_mihomo_directly():
    for name in ("ip-pool-dynamic-sub-bridge.service", "ip-pool-static-standalone-bridge.service"):
        text = (ROOT / "deploy/systemd" / name).read_text(encoding="utf-8")
        assert "bridge_keeper.sh" not in text
        assert "ExecStart=/opt/ip-pool/bin/mihomo" in text


def test_failover_health_gate_probes_aws_mesh_ip():
    text = (ROOT / "scripts/failover_to_aws.sh").read_text(encoding="utf-8")
    assert "http://${AWSMESH}:9100/health" in text
    assert "http://127.0.0.1:9100/health | grep -q" not in text.split("aws-oregon health gate PASSED")[0]
