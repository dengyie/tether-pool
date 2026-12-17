"""
core/storage.py - SQLite storage engine for IP Pool System with Circuit Breaker support
"""

import sqlite3
import json
import os
import logging
import sys
import threading
import time
from pathlib import Path
from typing import Optional
from datetime import datetime
from contextlib import contextmanager
from core.models import ProxyNode, RelayMode, Tier

DB_PATH = os.environ.get("IP_POOL_DB", os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "ip_pool.db"))


def derive_telemetry_db_path(db_path: str) -> str:
    """Derive sibling cold telemetry SQLite path for probe_history & circuit_events."""
    env_path = os.environ.get("IP_POOL_TELEMETRY_DB", "").strip()
    if env_path and os.path.abspath(db_path) == os.path.abspath(DB_PATH):
        return env_path
    if db_path == ":memory:":
        return ":memory:"
    stem, ext = os.path.splitext(db_path)
    return f"{stem}.telemetry{ext or '.db'}"



_SENTINEL_COUNTRY_CODES = frozenset({
    "aa", "xx", "zz", "t1",
    "xa", "xb", "xc", "xd", "xe", "xf", "xg", "xh", "xi", "xj",
    "xl", "xm", "xn", "xo", "xp", "xq", "xr", "xs", "xt", "xu",
    "xv", "xw", "xy", "xz",
})


def region_from_country(cc: Optional[str]) -> Optional[str]:
    """出口国家码 -> 池内 region 约定值 (与 sub_pool_refresh.region_of 同语义):
    us -> us-west (区域桶名), 其他国家 -> 小写 ISO 码 (de/ca/nl/...)。
    输入为空/非法或非 ISO 哨兵码 (如 Cloudflare trace 的 XX/T1/ZZ) 时返回 None
    (调用方据此跳过纠偏, 宁缺勿错)。
    """
    if not cc or not isinstance(cc, str):
        return None
    c = cc.strip().lower()
    if len(c) != 2 or not c.isalpha() or c in _SENTINEL_COUNTRY_CODES:
        return None
    return "us-west" if c == "us" else c


# 池内并存两套 region 词表 (2026-12-10 取证): `core/clash_importer.py` 按机场
# 标签写长名 (hongkong/tokyo/singapore/...), 探活真值纠偏与 sub 解析写 ISO
# (hk/jp/sg/...)。同一个国家因此有两个合法写法 —— 任何「字符串相等即同一区域」
# 的判断都要先归一, 否则会把 `singapore` 承诺在 `sg` 节点上误判成漂移, 或按
# region 过滤时把同一国家的两半池子劈开 (rehome_blocked 的隐藏来源之一)。
REGION_ALIASES = {
    "hongkong": "hk", "hong-kong": "hk", "hong_kong": "hk",
    "tokyo": "jp", "osaka": "jp", "japan": "jp",
    "singapore": "sg",
    "germany": "de",
    "netherlands": "nl", "amsterdam": "nl",
    "india": "in",
    "france": "fr",
    "italy": "it",
    "taiwan": "tw",
    "china": "cn",
    "russia": "ru",
    "australia": "au",
    "united-kingdom": "gb", "united_kingdom": "gb", "uk": "gb", "britain": "gb",
    "korea": "kr", "south-korea": "kr", "south_korea": "kr",
    "vietnam": "vn",
    "switzerland": "ch",
    "norway": "no",
    "canada": "ca",
    "brazil": "br",
    "mexico": "mx",
    "turkey": "tr",
    "poland": "pl",
    "sweden": "se",
    "finland": "fi",
    "spain": "es",
    "malaysia": "my",
    "thailand": "th",
    "indonesia": "id",
    "philippines": "ph",
    "romania": "ro",
    "ukraine": "ua",
    "ireland": "ie",
    "austria": "at",
    "belgium": "be",
    "denmark": "dk",
    "czech": "cz",
    "israel": "il",
    "argentina": "ar",
    "chile": "cl",
    "colombia": "co",
    "peru": "pe",
    "south-africa": "za",
    "uae": "ae",
    "united-states": "us", "united_states": "us", "usa": "us",
    "bangladesh": "bd", "kazakhstan": "kz", "guatemala": "gt",
    "paraguay": "py", "ecuador": "ec", "croatia": "hr", "libya": "ly",
    "pakistan": "pk", "kenya": "ke", "venezuela": "ve", "latvia": "lv",
    "lithuania": "lt", "slovakia": "sk", "hungary": "hu", "albania": "al",
    "greece": "gr", "bulgaria": "bg", "estonia": "ee", "slovenia": "si",
    "serbia": "rs", "luxembourg": "lu", "iceland": "is", "moldova": "md",
    "new-zealand": "nz", "new_zealand": "nz", "portugal": "pt",
    "saudi": "sa", "egypt": "eg", "nigeria": "ng", "morocco": "ma",
    "cameroon": "cm", "macau": "mo", "macao": "mo", "cambodia": "kh",
    "myanmar": "mm", "laos": "la", "sri-lanka": "lk", "nepal": "np",
    "panama": "pa", "uruguay": "uy", "costa-rica": "cr",
}


def canonical_region(value: Optional[str]) -> str:
    """region 词表归一 (长名 -> ISO; 已是 ISO 的原样小写返回)。"""
    v = (value or "").strip().lower()
    return REGION_ALIASES.get(v, v)


_US_SUBREGIONS = frozenset({"us", "us-west", "us-east", "us-central"})


def regions_match(requested: Optional[str], actual: Optional[str]) -> bool:
    """Compare requested region against node/actual region.

    Generic ``us`` / ``united-states`` / ``usa`` matches any US bucket
    (``us``, ``us-west``, ``us-east``, ``us-central``), while explicit
    sub-regions remain distinct from one another.
    """
    req = canonical_region(requested)
    act = canonical_region(actual)
    if not req or not act:
        return req == act
    if req == act:
        return True
    if req == "us" and act in _US_SUBREGIONS:
        return True
    return False


# The monorepo test and development paths expose ``shared/`` directly.  A
# deployed pool release still contains only the historical ``pool/`` tree, so
# retain these definitions as a compatibility fallback until the deploy
# receiver ships the shared package alongside the service.  When the shared
# package is available it is authoritative, and these names remain exported
# from ``core.storage_base`` for existing pool callers.
_shared_root = Path(__file__).resolve().parents[2] / "shared"
_deploy_root = Path(__file__).resolve().parents[1]
for _cand in (_shared_root, _deploy_root):
    if _cand.is_dir() and str(_cand) not in sys.path:
        sys.path.insert(0, str(_cand))
try:
    from mango_shared.region import (  # type: ignore[no-redef]
        REGION_ALIASES as _SHARED_REGION_ALIASES,
        canonical_region as _shared_canonical_region,
        regions_match as _shared_regions_match,
    )
except ImportError:
    pass
else:
    REGION_ALIASES = _SHARED_REGION_ALIASES
    canonical_region = _shared_canonical_region
    regions_match = _shared_regions_match

class StorageBase:
    """存储基座: 连接管理 / IMMEDIATE 事务 / 建表迁移 / 行映射。"""

    def __init__(self, db_path: str = DB_PATH, telemetry_db_path: Optional[str] = None):
        self.db_path = db_path
        self.telemetry_db_path = telemetry_db_path or derive_telemetry_db_path(self.db_path)
        # abspath() keeps bare filenames ("pool.db") from yielding an empty dirname
        if self.db_path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(self.db_path)), exist_ok=True)
        if self.telemetry_db_path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(self.telemetry_db_path)), exist_ok=True)
        # 线程本地连接复用 (数据流优化 2026-11-14): 旧实现每次 _get_conn 都
        # sqlite3.connect+close —— 网关粘性请求一次要开 4 个连接。WAL 模式下
        # 复用同线程连接是安全的 (每操作仍 commit/rollback, 语义不变);
        # sqlite3.connect(timeout=10.0) 自带 busy handler, 与逐次新建一致。
        self._thread_local = threading.local()
        self._init_db()
        self._init_telemetry_db()

    def _quick_check_state_file(self) -> str:
        return self.db_path + ".quick_check"

    def _run_quick_check_fresh(self) -> str:
        """在独立连接上执行 quick_check (不占用线程本地复用连接)。"""
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        try:
            row = conn.execute("PRAGMA quick_check").fetchone()
            return row[0] if row else "unknown"
        finally:
            conn.close()

    def _quick_check_cached(self) -> str:
        """快速完整性体检 (非阻塞版, 2026-12-05):
        345MB DB 上 PRAGMA quick_check 实测 92s, 同步跑在 _init_db 会让
        :9101 晚 ~90s 才 bind —— 每次重启都放大成用户可见断流窗口。
        改为 TTL 戳 + 后台线程: 默认 6h 内只体检一次, 其余启动直接放行;
        戳文件兼作并发声明 (pending), 避免多个进程同时跑 92s 的扫描。
        模式: IP_POOL_DB_QUICK_CHECK=background(默认)|startup|off。
        """
        logger = logging.getLogger("tetherpool.storage")
        mode = os.environ.get("IP_POOL_DB_QUICK_CHECK", "background").strip().lower()
        if mode == "off":
            return "skipped"
        ttl = float(os.environ.get("IP_POOL_QUICK_CHECK_TTL_SEC", "21600"))
        now = time.time()
        state_file = self._quick_check_state_file()
        try:
            with open(state_file, "r", encoding="utf-8") as fh:
                stamp = json.load(fh)
        except (OSError, ValueError):
            stamp = {}
        last_ts = float(stamp.get("checked_at") or 0)
        if stamp.get("result") == "ok" and 0 <= now - last_ts < ttl:
            return "cached-ok"
        if stamp.get("result") == "pending" and 0 <= now - last_ts < 600:
            return "in-progress"

        def _check() -> bool:
            started = time.monotonic()
            try:
                result = self._run_quick_check_fresh()
            except Exception as exc:  # noqa: BLE001 — 体检自身失败不得抛进线程外
                logger.error("SQLite quick_check error at startup: %s", exc)
                result = f"error: {exc}"
            elapsed = time.monotonic() - started
            ok = result == "ok"
            if ok:
                logger.info("SQLite quick_check ok (%.1fs)", elapsed)
            else:
                logger.critical(
                    "SQLite quick_check NOT ok (%.1fs): %s — DB 可能损坏, "
                    "请从 data/snapshots/ 最近快照恢复", elapsed, result)
            try:
                with open(state_file, "w", encoding="utf-8") as fh:
                    json.dump({"checked_at": time.time() if ok else 0,
                               "result": "ok" if ok else "failed",
                               "detail": str(result)[:200],
                               "elapsed_sec": round(elapsed, 1)}, fh)
            except OSError:
                pass
            return ok

        if mode == "startup":
            if not _check():
                raise RuntimeError("DB integrity check failed: see startup log")
            return "checked"
        # 先落 pending 声明再起线程: 并发启动的其它进程/脚本看到后直接放行。
        try:
            with open(state_file, "w", encoding="utf-8") as fh:
                json.dump({"checked_at": now, "result": "pending"}, fh)
        except OSError:
            pass
        threading.Thread(target=_check, name="db-quick-check", daemon=True).start()
        return "background"

    @contextmanager
    def _get_conn(self):
        conn = getattr(self._thread_local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.db_path, timeout=10.0)
            conn.row_factory = sqlite3.Row
            try:
                conn.execute("PRAGMA foreign_keys = ON;")
                conn.execute("PRAGMA synchronous = NORMAL;")
                # WAL 自动 checkpoint 上限 (HA 加固): 默认 1000 页在长事务读者
                # (探活线程池) 存在时可能压不住, WAL 无限增长最终打满磁盘
                # (97% 事故同型)。10000 页 ≈ 40MB, checkpoint 由后续写自然触发。
                conn.execute("PRAGMA wal_autocheckpoint = 1000;")
                conn.execute("PRAGMA cache_size = -1024;")
                # busy_timeout 必须每连接设置 (2026-11-15 review storage#6:
                # init 线程的 5000 pragma 只作用于那一根连接, 其余连接的
                # 实际锁等待由 connect timeout=10.0 决定, pragma 是误导)
                conn.execute("PRAGMA busy_timeout = 10000;")
                # 2026-12-05 性能 (mmap): 主库文件只读内存映射, 页由内核页缓存
                # 共享 —— 免去每次读的 copy_to_user, 也让各线程本地连接不再各自
                # 重复读同一批页。实测 7 天窗口 chronic GROUP BY 1.50s -> 1.09s
                # (-27%)。WAL 页仍走普通读 (mmap 只覆盖主库文件); 映射长度自动
                # 被文件大小封顶, 不会因库大于/小于 256MB 而报错。这里单独 try,
                # 失败只降级为 debug —— 不做性能优化不该阻断建连。
                try:
                    conn.execute("PRAGMA mmap_size = 268435456;")
                except sqlite3.OperationalError as _mmap_exc:
                    logging.getLogger("tetherpool.storage").debug(
                        "mmap_size unavailable on this connection: %s", _mmap_exc)
            except sqlite3.OperationalError as e:
                # 只读连接/磁盘异常时不阻断建连, 但不再无声降级 (2026-11-28 review
                # P2): foreign_keys/wal_autocheckpoint/busy_timeout 任一失败都会
                # 改变运行语义, 至少留痕一次 —— 同线程每根连接只建一次, 噪声可控。
                logging.getLogger("tetherpool.storage").warning(
                    "PRAGMA setup degraded on new connection: %s", e)
            self._thread_local.conn = conn
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    @contextmanager
    def _immediate_txn(self, conn):
        """显式 BEGIN IMMEDIATE 写事务 (2026-11-15 review storage#3):
        python sqlite3 默认延迟开事务, SELECT 在 autocommit 里跑 —— 读改写
        方法的 SELECT 与 UPDATE 不是同一快照, 并发写互相 clobber (熔断计数
        丢失、状态回退、mass-guard 用陈旧比率)。IMMEDIATE 在事务开头就抓
        写锁, 读在锁内, 整段原子。调用方仍处在外层 _get_conn 的 commit 里,
        这里的 COMMIT/RALLBACK 只结束 IMMEDIATE 事务本身。"""
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
            conn.execute("COMMIT")
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.OperationalError:
                pass  # 连接级故障时 rollback 自身不可用, 外层 _get_conn 再兜底
            raise

    @contextmanager
    def _get_telemetry_conn(self):
        conn = getattr(self._thread_local, "telemetry_conn", None)
        if conn is None:
            conn = sqlite3.connect(self.telemetry_db_path, timeout=10.0)
            conn.row_factory = sqlite3.Row
            try:
                # Enable INCREMENTAL auto_vacuum on fresh telemetry DBs before WAL initializes page 1.
                has_tables = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' LIMIT 1"
                ).fetchone() is not None
                if not has_tables:
                    conn.execute("PRAGMA auto_vacuum = INCREMENTAL;")
                conn.execute("PRAGMA journal_mode = WAL;")
                conn.execute("PRAGMA synchronous = NORMAL;")
                conn.execute("PRAGMA wal_autocheckpoint = 1000;")
                conn.execute("PRAGMA cache_size = -512;")
                conn.execute("PRAGMA busy_timeout = 10000;")
                try:
                    conn.execute("PRAGMA mmap_size = 67108864;")
                except sqlite3.OperationalError as _mmap_exc:
                    logging.getLogger("tetherpool.storage").debug(
                        "Telemetry mmap_size unavailable on this connection: %s", _mmap_exc)
            except sqlite3.OperationalError as e:
                logging.getLogger("tetherpool.storage").warning(
                    "Telemetry PRAGMA setup degraded on new connection: %s", e)
            self._thread_local.telemetry_conn = conn
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    def _init_telemetry_db(self):
        with self._get_telemetry_conn() as tconn:
            try:
                has_tables = tconn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' LIMIT 1"
                ).fetchone() is not None
                if not has_tables:
                    tconn.execute("PRAGMA auto_vacuum = INCREMENTAL;")
            except sqlite3.OperationalError:
                pass
            tconn.executescript("""
                CREATE TABLE IF NOT EXISTS probe_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    node_name TEXT NOT NULL,
                    success INTEGER NOT NULL,
                    exit_ip TEXT,
                    latency_ms REAL,
                    error TEXT,
                    probed_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS circuit_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    node_name TEXT NOT NULL,
                    from_state TEXT NOT NULL,
                    to_state TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                DROP INDEX IF EXISTS idx_history_time;
                CREATE INDEX IF NOT EXISTS idx_history_probed_node_success ON probe_history(probed_at, node_name, success);
                CREATE INDEX IF NOT EXISTS idx_circuit_events_time ON circuit_events(created_at);
                CREATE INDEX IF NOT EXISTS idx_circuit_events_created_to ON circuit_events(created_at, to_state);

                CREATE TABLE IF NOT EXISTS backbone_exit_usage (
                    date_utc TEXT NOT NULL,
                    exit_node TEXT NOT NULL,
                    entry_id TEXT NOT NULL,
                    bytes_in INTEGER NOT NULL DEFAULT 0,
                    bytes_out INTEGER NOT NULL DEFAULT 0,
                    connections INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (date_utc, exit_node, entry_id)
                );
                CREATE INDEX IF NOT EXISTS idx_backbone_usage_date_entry
                    ON backbone_exit_usage(date_utc, entry_id);

                CREATE TABLE IF NOT EXISTS backbone_usage_batches (
                    batch_id TEXT PRIMARY KEY,
                    ingested_at TEXT NOT NULL,
                    record_count INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_backbone_batches_at
                    ON backbone_usage_batches(ingested_at);
            """)

    def _bump_table_version(self, conn, table_name: str = "nodes") -> int:
        conn.execute("""
            INSERT INTO table_versions (table_name, version) VALUES (?, 1)
            ON CONFLICT(table_name) DO UPDATE SET version = version + 1
        """, (table_name,))
        row = conn.execute(
            "SELECT version FROM table_versions WHERE table_name = ?",
            (table_name,),
        ).fetchone()
        return int(row[0]) if row else 0

    def _get_table_version(self, table_name: str = "nodes") -> int:
        try:
            with self._get_conn() as conn:
                row = conn.execute(
                    "SELECT version FROM table_versions WHERE table_name = ?",
                    (table_name,),
                ).fetchone()
                return int(row[0]) if row else 0
        except Exception:
            return -1

    def _incr_circuit_transition(self, conn, region: str, from_state: str, to_state: str) -> None:
        conn.execute("""
            INSERT INTO circuit_transition_counters (region, from_state, to_state, cnt)
            VALUES (?, ?, ?, 1)
            ON CONFLICT(region, from_state, to_state) DO UPDATE SET cnt = cnt + 1
        """, (region or "unknown", from_state, to_state))

    def close(self) -> None:
        """Close thread-local hot & cold SQLite connections held by this thread."""
        for attr in ("conn", "telemetry_conn"):
            c = getattr(self._thread_local, attr, None)
            if c is not None:
                try:
                    c.close()
                except Exception:
                    pass
                setattr(self._thread_local, attr, None)

    def _chunked_prune_telemetry(self, table: str, where_col: str, cutoff: str) -> int:
        """Chunked deletion in cold telemetry DB without touching hot state locks."""
        total = 0
        chunk = getattr(self, "_PRUNE_CHUNK_SIZE", 5000)
        with self._get_telemetry_conn() as tconn:
            while True:
                with self._immediate_txn(tconn):
                    cur = tconn.execute(
                        f"DELETE FROM {table} WHERE rowid IN "
                        f"(SELECT rowid FROM {table} WHERE {where_col} < ? "
                        f"LIMIT {chunk})",
                        (cutoff,),
                    )
                    n = cur.rowcount
                total += n
                if n < chunk:
                    return total

    def _init_db(self):
        with self._get_conn() as conn:
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("PRAGMA busy_timeout = 5000;")
            # 启动期完整性快检 (HA 加固, 2026-11-28 review P1; 2026-12-05 改为
            # 戳缓存 + 后台执行): 旧注释称 quick_check "毫秒级" —— 在 345MB /
            # 1300+ 节点的 DB 上实测 1m32s, 且同步阻塞 start_server 的 bind。
            self._quick_check_cached()
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS nodes (
                    name TEXT PRIMARY KEY,
                    host TEXT NOT NULL,
                    port INTEGER NOT NULL,
                    protocol TEXT NOT NULL DEFAULT 'socks5h',
                    region TEXT NOT NULL,
                    egress_type TEXT NOT NULL,
                    tags TEXT NOT NULL DEFAULT '[]',
                    weight INTEGER NOT NULL DEFAULT 100,
                    exit_ip TEXT,
                    latency_ms REAL,
                    status TEXT NOT NULL DEFAULT 'unprobed',
                    fail_count INTEGER NOT NULL DEFAULT 0,
                    last_probed_at TEXT,
                    circuit_state TEXT DEFAULT 'unprobed',
                    consecutive_failures INTEGER DEFAULT 0,
                    consecutive_successes INTEGER DEFAULT 0,
                    next_probe_allowed_at TEXT,
                    relay_mode TEXT DEFAULT 'relay_fallback',
                    relay_hop_node TEXT,
                    tier TEXT DEFAULT 'standard',
                    configured_tier TEXT,
                    quality_score INTEGER DEFAULT 50,
                    fault_domain TEXT DEFAULT '',
                    provider_region TEXT DEFAULT '',
                    probe_url TEXT DEFAULT '',
                    self_reported_at TEXT,
                    last_probe_error TEXT
                );

                CREATE TABLE IF NOT EXISTS table_versions (
                    table_name TEXT PRIMARY KEY,
                    version INTEGER NOT NULL DEFAULT 0
                );
                INSERT OR IGNORE INTO table_versions (table_name, version) VALUES ('nodes', 0);

                CREATE TABLE IF NOT EXISTS circuit_transition_counters (
                    region TEXT NOT NULL,
                    from_state TEXT NOT NULL,
                    to_state TEXT NOT NULL,
                    cnt INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (region, from_state, to_state)
                );

                CREATE TABLE IF NOT EXISTS ip_cooldowns (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    exit_ip TEXT NOT NULL,
                    target_service TEXT NOT NULL,
                    node_name TEXT NOT NULL,
                    cooled_until TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS battery_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    account_id TEXT NOT NULL,
                    node_name TEXT,
                    event_type TEXT NOT NULL,
                    target_service TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS ban_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ban_id TEXT NOT NULL UNIQUE,
                    service TEXT NOT NULL,
                    account TEXT NOT NULL,
                    node_name TEXT NOT NULL,
                    exit_ip TEXT,
                    isp TEXT,
                    reason TEXT NOT NULL,
                    evidence TEXT DEFAULT '{}',
                    quarantined_until TEXT,
                    released_at TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS account_allocations (
                    service TEXT NOT NULL,
                    account_id TEXT NOT NULL,
                    node_name TEXT NOT NULL,
                    allocated_at TEXT NOT NULL,
                    rebind_count INTEGER DEFAULT 0,
                    last_rebind_reason TEXT DEFAULT '',
                    bound_region TEXT DEFAULT '',
                    bound_region_strict INTEGER DEFAULT 0,
                    bound_egress_type TEXT DEFAULT '',
                    bound_tier TEXT DEFAULT '',
                    bound_tier_policy TEXT DEFAULT '',
                    PRIMARY KEY (service, account_id),
                    FOREIGN KEY (node_name) REFERENCES nodes(name)
                );

                CREATE TABLE IF NOT EXISTS binding_epoch_state (
                    service TEXT PRIMARY KEY,
                    epoch INTEGER NOT NULL DEFAULT 0,
                    changed_at TEXT
                );

                CREATE TABLE IF NOT EXISTS binding_changes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    service TEXT NOT NULL,
                    epoch INTEGER NOT NULL,
                    account_id TEXT NOT NULL,
                    from_node TEXT,
                    to_node TEXT,
                    reason TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS runtime_metrics (
                    name TEXT NOT NULL,
                    labels TEXT NOT NULL,
                    value REAL NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (name, labels)
                );

                -- 接入层入口注册表 (Mango Backbone P0, 2026-12-06): 仅公开参数
                -- (server/port/sni/public_key/short_id), 不含 uuid/密码/私钥。
                CREATE TABLE IF NOT EXISTS backbone_entries (
                    entry_id TEXT PRIMARY KEY,
                    region TEXT NOT NULL,
                    mesh_ip TEXT NOT NULL,
                    protocol TEXT NOT NULL,
                    server TEXT NOT NULL,
                    port INTEGER NOT NULL,
                    sni TEXT NOT NULL,
                    public_key TEXT,
                    short_id TEXT,
                    enabled INTEGER NOT NULL DEFAULT 0,
                    health TEXT NOT NULL DEFAULT 'unprobed',
                    health_checked_at TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_nodes_region ON nodes(region);
                CREATE INDEX IF NOT EXISTS idx_nodes_status ON nodes(status);
                CREATE INDEX IF NOT EXISTS idx_nodes_egress ON nodes(egress_type);

                CREATE INDEX IF NOT EXISTS idx_cooldown_lookup ON ip_cooldowns(exit_ip, target_service, cooled_until);
                CREATE INDEX IF NOT EXISTS idx_battery_events_acc ON battery_events(account_id);
                CREATE INDEX IF NOT EXISTS idx_ban_events_lookup ON ban_events(service, node_name, reason, quarantined_until);
                CREATE INDEX IF NOT EXISTS idx_ban_events_active ON ban_events(service, quarantined_until);
                CREATE INDEX IF NOT EXISTS idx_allocations_service ON account_allocations(service);
                CREATE INDEX IF NOT EXISTS idx_allocations_node ON account_allocations(node_name);
                CREATE INDEX IF NOT EXISTS idx_allocations_account ON account_allocations(account_id);
                CREATE INDEX IF NOT EXISTS idx_backbone_entries_region ON backbone_entries(region);
                CREATE INDEX IF NOT EXISTS idx_backbone_entries_publish
                    ON backbone_entries(enabled, health, health_checked_at);

                CREATE TABLE IF NOT EXISTS backbone_latency_matrix (
                    entry_id TEXT NOT NULL,
                    exit_node TEXT NOT NULL,
                    rtt_ms REAL NOT NULL,
                    success_rate REAL NOT NULL,
                    measured_at TEXT NOT NULL,
                    PRIMARY KEY (entry_id, exit_node)
                );
                CREATE INDEX IF NOT EXISTS idx_backbone_latency_entry
                    ON backbone_latency_matrix(entry_id, measured_at);
            """)

            # Migration for existing databases
            existing_cols = [r["name"] for r in conn.execute("PRAGMA table_info(nodes)").fetchall()]
            for col, col_type, default_val in [
                ("circuit_state", "TEXT", "'unprobed'"),
                ("consecutive_failures", "INTEGER", "0"),
                ("consecutive_successes", "INTEGER", "0"),
                ("next_probe_allowed_at", "TEXT", "NULL"),
                ("relay_mode", "TEXT", "'relay_fallback'"),
                ("relay_hop_node", "TEXT", "NULL"),
                ("tier", "TEXT", "'standard'"),
                ("quality_score", "INTEGER", "50"),
                ("configured_tier", "TEXT", "NULL"),
                ("fault_domain", "TEXT", "''"),
                ("provider_region", "TEXT", "''"),
                ("probe_url", "TEXT", "''"),
                ("self_reported_at", "TEXT", "NULL"),
                # 节点生命周期 janitor (2026-11-15): 连续 DEAD 24h -> 冻结
                # (探活降频 + 不进分配), 连续 7d -> 驱逐 (DB 删除 + tombstone
                # 防 yaml 重载复活)。DEAD 落锤时写, 离开 DEAD 时清。
                ("dead_since", "TEXT", "NULL"),
                # 最近探活失败摘要 (2026-11-19 P1-5 skip 语义可见化)
                ("last_probe_error", "TEXT", "NULL"),
                # 平滑延迟 (§110): 存量行 NULL -> 导出侧回退 latency_ms,
                # 累积 1 轮探活后即收敛, 无需回填
                ("latency_ewma", "REAL", "NULL")
            ]:
                if col not in existing_cols:
                    conn.execute(f"ALTER TABLE nodes ADD COLUMN {col} {col_type} DEFAULT {default_val}")

            # 2026-11-15 review P1: 删除类绑定变更 (to_node=NULL, "绑定已消失")
            # 需要可空 to_node —— 存量库按旧 schema 建的表是 NOT NULL, 重建。
            bc_info = conn.execute("PRAGMA table_info(binding_changes)").fetchall()
            to_node_notnull = any(
                r["name"] == "to_node" and r["notnull"] for r in bc_info
            )
            if to_node_notnull:
                conn.execute("ALTER TABLE binding_changes RENAME TO binding_changes_old")
                conn.execute("""
                    CREATE TABLE binding_changes (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        service TEXT NOT NULL,
                        epoch INTEGER NOT NULL,
                        account_id TEXT NOT NULL,
                        from_node TEXT,
                        to_node TEXT,
                        reason TEXT NOT NULL,
                        created_at TEXT NOT NULL
                    )
                """)
                conn.execute("""
                    INSERT INTO binding_changes
                        (id, service, epoch, account_id, from_node, to_node, reason, created_at)
                    SELECT id, service, epoch, account_id, from_node, to_node, reason, created_at
                    FROM binding_changes_old
                """)
                conn.execute("DROP TABLE binding_changes_old")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_binding_changes_epoch ON binding_changes(service, epoch);")
                logging.getLogger("tetherpool.storage").info(
                    "[schema] binding_changes.to_node relaxed to nullable (deletion change rows)")

            # janitor 存量回填 (2026-11-15): 升级前已 DEAD 的节点没有 dead_since
            # 锚点, 续期分支会一直保留 NULL —— 它们永远进不了冻结/驱逐倒计时。
            # 统一补成迁移时刻 (连续 DEAD 从此起算, 24h 后冻结 / 7d 后驱逐)。
            backfilled = conn.execute(
                "UPDATE nodes SET dead_since = ? "
                "WHERE status = 'dead' AND dead_since IS NULL",
                (datetime.now().isoformat(),)).rowcount
            if backfilled:
                print(f"[schema] backfilled dead_since anchor for {backfilled} legacy dead node(s)")

            alloc_cols = [r["name"] for r in conn.execute("PRAGMA table_info(account_allocations)").fetchall()]
            for col, col_type, default_val in [
                ("rebind_count", "INTEGER", "0"),
                ("last_rebind_reason", "TEXT", "''"),
                ("bound_region", "TEXT", "''"),
                ("bound_region_strict", "INTEGER", "0"),
                ("bound_egress_type", "TEXT", "''"),
                ("bound_tier", "TEXT", "''"),
                ("bound_tier_policy", "TEXT", "''"),
            ]:
                if col not in alloc_cols:
                    conn.execute(f"ALTER TABLE account_allocations ADD COLUMN {col} {col_type} DEFAULT {default_val}")

            has_legacy_leases = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='leases'"
            ).fetchone() is not None
            if has_legacy_leases:
                lcols = {r["name"] for r in conn.execute("PRAGMA table_info(leases)").fetchall()}
                opt_cols = [
                    ("rebind_count", "0"),
                    ("last_rebind_reason", "''"),
                    ("bound_region", "''"),
                    ("bound_region_strict", "0"),
                    ("bound_egress_type", "''"),
                    ("bound_tier", "''"),
                    ("bound_tier_policy", "''"),
                ]
                select_exprs = ["l.account_id", "l.node_name", "l.assigned_at"]
                for cname, default_expr in opt_cols:
                    select_exprs.append(
                        f"COALESCE(l.{cname}, {default_expr})" if cname in lcols else default_expr
                    )
                cur = conn.execute(f"""
                    INSERT INTO account_allocations (
                        service, account_id, node_name, allocated_at,
                        rebind_count, last_rebind_reason,
                        bound_region, bound_region_strict, bound_egress_type, bound_tier, bound_tier_policy
                    )
                    SELECT 'default', {', '.join(select_exprs)}
                    FROM leases l
                    JOIN nodes n ON l.node_name = n.name
                    WHERE NOT EXISTS (
                        SELECT 1 FROM account_allocations a
                        WHERE a.service = 'default' AND a.account_id = l.account_id
                    )
                    ON CONFLICT(service, account_id) DO NOTHING
                """)
                migrated_orphans = max(0, cur.rowcount or 0)
                conn.execute("DROP TABLE IF EXISTS leases;")
                print(f"[schema] retired legacy leases table (migrated {migrated_orphans} orphan row(s) into account_allocations)")

            conn.execute("CREATE INDEX IF NOT EXISTS idx_nodes_tier ON nodes(tier);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_nodes_status_tier_region ON nodes(status, tier, region);")
            # Created here (not in the script above) so legacy DBs get the columns migrated
            # first — CREATE INDEX on a yet-unmigrated table would raise
            # "no such column" on databases created before fault domains existed.
            conn.execute("CREATE INDEX IF NOT EXISTS idx_nodes_fault_domain ON nodes(fault_domain, host);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_binding_changes_epoch ON binding_changes(service, epoch);")
            conn.executescript("""
                CREATE TRIGGER IF NOT EXISTS trg_nodes_ver_ins AFTER INSERT ON nodes
                BEGIN
                    UPDATE table_versions SET version = version + 1 WHERE table_name = 'nodes';
                END;
                CREATE TRIGGER IF NOT EXISTS trg_nodes_ver_upd AFTER UPDATE ON nodes
                BEGIN
                    UPDATE table_versions SET version = version + 1 WHERE table_name = 'nodes';
                END;
                CREATE TRIGGER IF NOT EXISTS trg_nodes_ver_del AFTER DELETE ON nodes
                BEGIN
                    UPDATE table_versions SET version = version + 1 WHERE table_name = 'nodes';
                END;
            """)

    def _row_to_node(self, row: sqlite3.Row) -> ProxyNode:
        keys = row.keys()
        return ProxyNode(
            name=row["name"],
            host=row["host"],
            port=row["port"],
            protocol=row["protocol"],
            region=row["region"],
            egress_type=row["egress_type"],
            tags=json.loads(row["tags"]),
            weight=row["weight"],
            exit_ip=row["exit_ip"],
            latency_ms=row["latency_ms"],
            latency_ewma=row["latency_ewma"] if "latency_ewma" in keys else None,
            status=row["status"],
            fail_count=row["fail_count"],
            last_probed_at=row["last_probed_at"],
            circuit_state=row["circuit_state"] if "circuit_state" in keys and row["circuit_state"] else row["status"],
            consecutive_failures=row["consecutive_failures"] if "consecutive_failures" in keys and row["consecutive_failures"] else 0,
            consecutive_successes=row["consecutive_successes"] if "consecutive_successes" in keys and row["consecutive_successes"] else 0,
            next_probe_allowed_at=row["next_probe_allowed_at"] if "next_probe_allowed_at" in keys else None,
            dead_since=row["dead_since"] if "dead_since" in keys else None,
            relay_mode=row["relay_mode"] if "relay_mode" in keys and row["relay_mode"] else RelayMode.RELAY_FALLBACK.value,
            relay_hop_node=row["relay_hop_node"] if "relay_hop_node" in keys else None,
            tier=row["tier"] if "tier" in keys and row["tier"] else Tier.STANDARD.value,
            configured_tier=row["configured_tier"] if "configured_tier" in keys and row["configured_tier"] else None,
            quality_score=row["quality_score"] if "quality_score" in keys and row["quality_score"] is not None else 50,
            fault_domain=row["fault_domain"] if "fault_domain" in keys and row["fault_domain"] else "",
            provider_region=row["provider_region"] if "provider_region" in keys and row["provider_region"] else "",
            probe_url=row["probe_url"] if "probe_url" in keys and row["probe_url"] else "",
            self_reported_at=row["self_reported_at"] if "self_reported_at" in keys else None,
            last_probe_error=row["last_probe_error"] if "last_probe_error" in keys else None
        )
