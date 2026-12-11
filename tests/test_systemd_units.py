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


def test_systemd_bridge_units_use_tracked_bridge_keeper():
    for name in ("ip-pool-dynamic-sub-bridge.service", "ip-pool-static-standalone-bridge.service"):
        text = (ROOT / "deploy/systemd" / name).read_text()
        assert "scripts/bridge_keeper.sh" in text
