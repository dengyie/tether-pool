"""
tests/conftest.py - Pytest fixtures and test environment isolation
"""

import atexit
import os
import shutil
import tempfile

# api.server creates its module-level Storage() at import time, before any pytest
# fixture can swap it. Pin that import-time handle to a throwaway DB so a test
# run never creates or opens data/ip_pool.db inside the checkout — or the live
# /opt/ip-pool/data on a production host. The autouse fixture below still
# overrides IP_POOL_DB per test.
_BOOT_DB_DIR = tempfile.mkdtemp(prefix="ip-pool-pytest-boot-")
os.environ["IP_POOL_DB"] = os.path.join(_BOOT_DB_DIR, "boot.db")
atexit.register(shutil.rmtree, _BOOT_DB_DIR, True)

import pytest
from core.storage import Storage
from core.router import Router
from core.prober import Prober
from core.metrics import MetricsCollector
from core.allocator import AllocationEngine
import api.server


def cleanup_sqlite_artifacts(db_path: str) -> None:
    """Remove a temp SQLite DB plus its -wal/-shm sidecars.

    2026-11-17 生产取证: /tmp (987M tmpfs) 被撑爆——历次在生产机跑 pytest 的
    fixture 只 os.remove 主 db, Storage 关闭后残留的 40M 级 -wal 副产物累计
    1048 个 811M。各 fixture 的清理统一走这里。"""
    import os as _os
    stem, ext = _os.path.splitext(db_path)
    tel_path = f"{stem}.telemetry{ext or '.db'}"
    for base in (db_path, tel_path):
        for suffix in ("", "-wal", "-shm", ".quick_check"):
            try:
                os.remove(base + suffix)
            except FileNotFoundError:
                pass


@pytest.fixture(autouse=True)
def isolate_api_storage(tmp_path, monkeypatch):
    """
    Guarantees test isolation: replaces global storage, router, prober, metrics_collector
    in api.server with temporary instances backed by an isolated SQLite file.
    Prevents tests from mutating production data/ip_pool.db.
    """
    test_db = str(tmp_path / "test_isolated.db")
    monkeypatch.setenv("IP_POOL_DB", test_db)

    from core.circuit import CircuitBreaker
    CircuitBreaker.reset_flap_tracker()
    isolated_storage = Storage(db_path=test_db)
    isolated_router = Router(isolated_storage)
    isolated_prober = Prober(isolated_storage, router=isolated_router)
    isolated_metrics = MetricsCollector(isolated_storage)
    isolated_allocator = AllocationEngine(isolated_storage)

    monkeypatch.setattr(api.server, "storage", isolated_storage)
    monkeypatch.setattr(api.server, "router", isolated_router)
    monkeypatch.setattr(api.server, "prober", isolated_prober)
    monkeypatch.setattr(api.server, "allocator", isolated_allocator)
    monkeypatch.setattr(api.server, "metrics_collector", isolated_metrics)
    # /v1/export/clash serves a per-sweep generation cache (2026-12-10 §108). The
    # cache outlives a per-test storage swap, so reset it here or a later test
    # would read members selected from an earlier test's (now deleted) DB.
    monkeypatch.setattr(api.server, "_clash_export_cache", {})
    monkeypatch.setattr(api.server, "_clash_export_generation", 0)

    # Prevent accidental subprocess calls from disturbing live daemons during tests
    try:
        import scripts.node_pipeline as np
        monkeypatch.setattr(np, "restart_tetherpool", lambda: True)
        monkeypatch.setattr(np, "restart_verge_app", lambda *a, **k: None)
    except ImportError:
        # 仅忽略模块导入失败 (node_pipeline 的可选系统依赖); 其他异常必须穿透,
        # 局部 except 掩盖真回归会延迟问题暴露。
        pass

    try:
        yield isolated_storage
    finally:
        isolated_storage.close()
        cleanup_sqlite_artifacts(test_db)


@pytest.fixture
def storage(isolate_api_storage):
    return isolate_api_storage


@pytest.fixture
def router(storage):
    return Router(storage)

@pytest.fixture(autouse=True)
def _reset_circuit_flap_tracker():
    from core.circuit import CircuitBreaker
    CircuitBreaker.reset_flap_tracker()
    yield
    CircuitBreaker.reset_flap_tracker()
