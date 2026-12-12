"""Regression coverage for reloadable settings and Prometheus label safety."""

from types import SimpleNamespace

import pytest

from api.lifecycle import apply_config_settings
from core.metrics import MetricsCollector
from core.prober import Prober


@pytest.fixture
def settings_state():
    return SimpleNamespace(
        DEFAULT_PROBE_TIMEOUT=12.0,
        PROBE_INTERVAL_SECONDS=300,
        PROBE_CONCURRENCY=50,
        PROBE_HISTORY_KEEP_DAYS=7,
        prober=SimpleNamespace(timeout=12.0),
    )


def test_settings_reload_uses_new_yaml_values_without_environment_pollution(monkeypatch, settings_state):
    env_keys = (
        "IP_POOL_PROBE_INTERVAL",
        "IP_POOL_PROBE_TIMEOUT",
        "IP_POOL_PROBE_CONCURRENCY",
        "IP_POOL_PROBE_HISTORY_KEEP_DAYS",
    )
    for key in env_keys:
        monkeypatch.delenv(key, raising=False)

    apply_config_settings(settings_state, {"settings": {
        "probe_interval_seconds": 120,
        "probe_timeout_seconds": 0.25,
        "probe_concurrency": 8,
        "probe_history_keep_days": 3,
    }})
    assert settings_state.PROBE_INTERVAL_SECONDS == 120
    assert settings_state.prober.timeout == 0.25
    assert settings_state.PROBE_CONCURRENCY == 8
    assert settings_state.PROBE_HISTORY_KEEP_DAYS == 3
    assert all(key not in __import__("os").environ for key in env_keys)

    # A second YAML snapshot takes effect; it is not shadowed by values from
    # the first application, and omitted settings return to defaults.
    apply_config_settings(settings_state, {"settings": {"probe_timeout_seconds": 1.75}})
    assert settings_state.PROBE_INTERVAL_SECONDS == 300
    assert settings_state.prober.timeout == 1.75
    assert settings_state.PROBE_CONCURRENCY == 50
    assert settings_state.PROBE_HISTORY_KEEP_DAYS == 7


def test_settings_explicit_environment_precedence_and_removed_yaml_reset(monkeypatch, settings_state):
    monkeypatch.setenv("IP_POOL_PROBE_INTERVAL", "42")
    monkeypatch.setenv("IP_POOL_PROBE_TIMEOUT", "0.75")
    monkeypatch.setenv("IP_POOL_PROBE_CONCURRENCY", "6")
    monkeypatch.setenv("IP_POOL_PROBE_HISTORY_KEEP_DAYS", "11")

    apply_config_settings(settings_state, {"settings": {
        "probe_interval_seconds": 900,
        "probe_timeout_seconds": 2.5,
        "probe_concurrency": 99,
        "probe_history_keep_days": 1,
    }})
    assert settings_state.PROBE_INTERVAL_SECONDS == 42
    assert settings_state.prober.timeout == 0.75
    assert settings_state.PROBE_CONCURRENCY == 6
    assert settings_state.PROBE_HISTORY_KEEP_DAYS == 11

    # Once YAML entries disappear, environment values remain authoritative.
    apply_config_settings(settings_state, {})
    assert settings_state.PROBE_INTERVAL_SECONDS == 42
    assert settings_state.prober.timeout == 0.75
    assert settings_state.PROBE_CONCURRENCY == 6
    assert settings_state.PROBE_HISTORY_KEEP_DAYS == 11


def test_settings_invalid_yaml_values_fall_back_and_timeout_accepts_fraction(monkeypatch, settings_state):
    for key in (
        "IP_POOL_PROBE_INTERVAL",
        "IP_POOL_PROBE_TIMEOUT",
        "IP_POOL_PROBE_CONCURRENCY",
        "IP_POOL_PROBE_HISTORY_KEEP_DAYS",
    ):
        monkeypatch.delenv(key, raising=False)

    apply_config_settings(settings_state, {"settings": {
        "probe_interval_seconds": "bad",
        "probe_timeout_seconds": 0.125,
        "probe_concurrency": 0,
        "probe_history_keep_days": None,
    }})
    assert settings_state.PROBE_INTERVAL_SECONDS == 300
    assert settings_state.prober.timeout == pytest.approx(0.125)
    assert settings_state.PROBE_CONCURRENCY == 50
    assert settings_state.PROBE_HISTORY_KEEP_DAYS == 7


@pytest.mark.asyncio
async def test_prober_timeout_change_uses_distinct_cached_client_and_keeps_old_client():
    prober = Prober.__new__(Prober)
    url = "socks5h://127.0.0.1:1080"
    first = prober._get_client(url, timeout=12.0, follow_redirects=True)
    second = prober._get_client(url, timeout=0.5, follow_redirects=True)
    assert second is not first
    assert len(prober._clients) == 2
    await prober.close_clients()


class _MetricsStorage:
    def get_metrics_node_distribution(self):
        return [{"region": 'reg"ion\\\nnext', "egress_type": "e\\gress", "status": "healthy\nnext", "tier": 'tier"x', "count": 1}]

    def get_metrics_bindings_distribution(self):
        return [{"region": 'bind"\\\nnext', "egress_type": "eg\\ress", "tier": "tier\nnext", "count": 2}]

    def get_metrics_probe_latencies(self):
        return [{"region": 'lat"\\\nnext', "egress_type": "eg\\ress", "avg_latency": 10.0, "max_latency": 20.0}]

    def get_metrics_circuit_transitions(self):
        return [{"region": 'circ"\\\nnext', "from_state": "from\nstate", "to_state": 'to"state', "count": 3}]

    def get_runtime_metrics(self):
        return [
            {"name": "ip_pool_gateway_attempts_per_request_bucket", "labels": {"le": "0.5"}, "value": 4},
            {"name": "ip_pool_gateway_attempts_per_request_bucket", "labels": {"le": '1"\\\nnext'}, "value": 5},
        ]

    def get_active_quarantines(self):
        return []

    def get_backbone_metrics_summary(self):
        return {}


def test_all_static_prometheus_labels_are_escaped():
    text = MetricsCollector(_MetricsStorage()).generate_metrics()
    assert 'region="reg\\"ion\\\\\\nnext"' in text
    assert 'egress_type="e\\\\gress"' in text
    assert 'status="healthy\\nnext"' in text
    assert 'tier="tier\\"x"' in text
    assert 'region="bind\\"\\\\\\nnext"' in text
    assert 'tier="tier\\nnext"' in text
    assert 'region="lat\\"\\\\\\nnext"' in text
    assert 'region="circ\\"\\\\\\nnext"' in text
    assert 'from_state="from\\nstate"' in text
    assert 'to_state="to\\"state"' in text
    assert 'le="0.5"' in text
    # Hostile values are escaped in labels rather than emitting an extra line.
    assert 'tier="tier\\nnext"} 2' in text
    assert 'le="1\\"\\\\\\nnext"} 5' in text
    assert '\nnext"' not in text
