"""api/server.py ↔ core/storage 契约测试（2026-12-06 review 新增）。

背景：2026-12-05 深度审查出现「api 壳先行、storage 芯没提交」——本地仓库
api/server.py 调用 ``storage.upsert_nodes`` / ``storage.freeze_node`` 等方法，
但 core/store_nodes.py 停在旧版（生产 tebi 已领先），parity 检查只比对 git
脏文件而漏掉「本地未改动但远端领先」的文件。本测试在 import 期用反射遍历
api/server.py 引用的全部 ``storage.<attr>``，断言其存在于 Storage 实例——
仓库缺芯时在 pytest 阶段即红，不再等部署冒烟才发现 AttributeError。
"""

import inspect
import re

import api.server
from core.storage import Storage

_STORAGE_REF = re.compile(r"\bstorage\.([A-Za-z_][A-Za-z0-9_]*)")


def _referenced_storage_attrs():
    src = inspect.getsource(api.server)
    return sorted(set(_STORAGE_REF.findall(src)))


def test_api_server_storage_contract():
    """api/server.py 引用的每个 storage.* 方法都必须存在于 Storage 上。"""
    storage = Storage()
    missing = [
        attr
        for attr in _referenced_storage_attrs()
        if not hasattr(storage, attr) or not callable(getattr(storage, attr))
    ]
    assert not missing, (
        "api/server.py 引用了 Storage 上不存在的方法（仓库缺芯/版本漂移）: "
        f"{missing}"
    )


def test_storage_contract_covers_critical_methods():
    """契约面不能退化成空集：关键方法必须在引用清单里（防 regex 失效静默通过）。"""
    refs = _referenced_storage_attrs()
    for critical in ("upsert_nodes", "list_frozen_due", "record_circuit_event"):
        assert critical in refs, f"storage.{critical} 应被 api/server.py 引用"
