"""
core/storage.py - SQLite storage engine for IP Pool System with Circuit Breaker support
"""

import sqlite3
import json
import os
import logging
import threading
from typing import List, Optional, Dict, Tuple, Any, Set
from datetime import datetime, timedelta
from contextlib import contextmanager
from core.models import (
    ProxyNode, ProbeResult, LeaseInfo, PoolStats, HealthStatus,
    CircuitEvent, RelayMode, IpCooldownRecord, BatteryEventReport,
    Tier, BindingChangeRecord, BanRecord
)
from core.circuit import CircuitBreaker
from core.storage_base import region_from_country, regions_match
from core.quality import IPQualityEvaluator


class BindingStore:
    """绑定域: account_allocations 权威表 / epoch 与变更流 (legacy leases 仅保留启动一次性迁移)."""

    def batch_save_allocations(
        self,
        records: List[Tuple[str, str, str, str]],
        reason: str = "bind",
        constraints_by_account: Optional[Dict[Tuple[str, str], Dict[str, Any]]] = None
    ):
        """
        Atomically upserts account allocations: List of (service, account_id, node_name, allocated_at).
        When a binding's node changes, its rebind counter is incremented,
        the service binding epoch is advanced and a change-log row is
        appended — all in the same transaction so rehomes are all-or-nothing and a
        downstream reconciler can never observe a half-migrated binding (R2/R3/R5).

        `reason` labels transitions (`bind`, `auto_rehome`, `domain_rehome`, ...) so the
        incremental export can report why accounts moved.

        `constraints_by_account` optionally carries the credential's constraint set
        (region / region_strict / egress_type / tier / tier_policy) keyed by
        (service, account_id); rows it covers get those bound_* columns written, all
        other rows PRESERVE their existing bound_* values (rehome sweeps must never
        rewrite the constraints an account was pinned with).
        """
        if not records:
            return
        now_str = datetime.now().isoformat()
        constraints_by_account = constraints_by_account or {}
        desired_records: Dict[Tuple[str, str], Tuple[str, str, str, str]] = {}
        for record in records:
            desired_records[(record[0], record[1])] = record
        records = list(desired_records.values())

        def _c(key: Tuple[str, str]) -> Tuple[int, str, int, str, str, str]:
            c = constraints_by_account.get(key)
            if not c:
                return (0, "", 0, "", "", "")
            return (
                1,
                c.get("region") or "",
                1 if c.get("region_strict") else 0,
                c.get("egress_type") or "",
                c.get("tier") or "",
                c.get("tier_policy") or "",
            )

        # Keep chunk-sized pre-image lookups and executemany calls, but hold one
        # IMMEDIATE transaction across all chunks so a late chunk failure rolls back
        # every earlier chunk. Epochs still advance once per changed chunk.
        CH = 500
        with self._get_conn() as conn:
            with self._immediate_txn(conn):
                for i in range(0, len(records), CH):
                    recs = records[i:i + CH]
                    sub_desired = {(s, a): (node, allocated_at)
                                   for s, a, node, allocated_at in recs}
                    pre_images: Dict[Tuple[str, str], Optional[str]] = {}
                    keys = list(sub_desired)
                    # Keep the lookup inside BEGIN IMMEDIATE for a fresh pre-image,
                    # while batching it to avoid one SQLite round-trip per account.
                    for start in range(0, len(keys), 900):
                        key_slice = keys[start:start + 900]
                        by_service: Dict[str, List[str]] = {}
                        for service, account_id in key_slice:
                            by_service.setdefault(service, []).append(account_id)
                        for service, account_ids in by_service.items():
                            placeholders = ",".join("?" for _ in account_ids)
                            rows = conn.execute(
                                "SELECT account_id, node_name FROM account_allocations "
                                f"WHERE service = ? AND account_id IN ({placeholders})",
                                [service, *account_ids],
                            ).fetchall()
                            for row in rows:
                                pre_images[(service, row["account_id"])] = row["node_name"]
                    for key in keys:
                        pre_images.setdefault(key, None)

                    conn.executemany("""
                        INSERT INTO account_allocations (
                            service, account_id, node_name, allocated_at,
                            bound_region, bound_region_strict, bound_egress_type, bound_tier, bound_tier_policy
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(service, account_id) DO UPDATE SET
                            node_name = excluded.node_name,
                            allocated_at = excluded.allocated_at,
                            rebind_count = CASE WHEN account_allocations.node_name != excluded.node_name
                                                THEN account_allocations.rebind_count + 1
                                                ELSE account_allocations.rebind_count END,
                            last_rebind_reason = CASE WHEN account_allocations.node_name != excluded.node_name
                                                      THEN ?
                                                      ELSE account_allocations.last_rebind_reason END,
                            bound_region = CASE WHEN ?=1 THEN ? ELSE account_allocations.bound_region END,
                            bound_region_strict = CASE WHEN ?=1 THEN ? ELSE account_allocations.bound_region_strict END,
                            bound_egress_type = CASE WHEN ?=1 THEN ? ELSE account_allocations.bound_egress_type END,
                            bound_tier = CASE WHEN ?=1 THEN ? ELSE account_allocations.bound_tier END,
                            bound_tier_policy = CASE WHEN ?=1 THEN ? ELSE account_allocations.bound_tier_policy END
                    """, [
                        (
                            service, account_id, node_name, allocated_at,
                            _c((service, account_id))[1], _c((service, account_id))[2],
                            _c((service, account_id))[3], _c((service, account_id))[4], _c((service, account_id))[5],
                            reason,
                            _c((service, account_id))[0], _c((service, account_id))[1],
                            _c((service, account_id))[0], _c((service, account_id))[2],
                            _c((service, account_id))[0], _c((service, account_id))[3],
                            _c((service, account_id))[0], _c((service, account_id))[4],
                            _c((service, account_id))[0], _c((service, account_id))[5],
                        )
                        for (service, account_id), (node_name, allocated_at) in sub_desired.items()
                    ])

                    changed = [
                        (service, account_id, pre_images[(service, account_id)], node_name)
                        for (service, account_id), (node_name, _) in sub_desired.items()
                        if pre_images[(service, account_id)] != node_name
                    ]
                    if not changed:
                        continue

                    epochs = self._advance_binding_epochs(
                        conn, {service for service, _, _, _ in changed}, now_str
                    )
                    conn.executemany("""
                        INSERT INTO binding_changes (service, epoch, account_id, from_node, to_node, reason, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                    """, [
                        (service, epochs[service], account_id, old, new, reason, now_str)
                        for service, account_id, old, new in changed
                    ])




    def find_allocation_by_account(self, account_id: str, service: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """
        Finds active allocation for an account, optionally scoped by service.
        The bound_* columns carry the constraint set the credential declared at bind
        time; auto_rehome reads them to keep the binding inside its promised region.
        """
        query = """
            SELECT a.service, a.account_id, a.node_name, a.allocated_at,
                   a.bound_region, a.bound_region_strict, a.bound_egress_type,
                   a.bound_tier, a.bound_tier_policy,
                   n.host, n.port, n.protocol, n.region, n.egress_type, n.exit_ip, n.status
            FROM account_allocations a
            JOIN nodes n ON a.node_name = n.name
            WHERE a.account_id = ?
        """
        params = [account_id]
        if service:
            query += " AND a.service = ?"
            params.append(service)
        query += " ORDER BY a.allocated_at DESC LIMIT 1"

        with self._get_conn() as conn:
            row = conn.execute(query, params).fetchone()
            return dict(row) if row else None

    def update_allocation_constraints(self, service: str, account_id: str, constraints: Dict[str, Any]) -> bool:
        """
        Overwrites the bound_* constraint set of one allocation (called by the router when
        a constrained request detects that the stored set differs from the current call).
        Unconstrained values are written as '' / 0; the ROUTER decides whether an update
        is worth a write — this method itself is a plain overwrite.
        """
        with self._get_conn() as conn:
            cur = conn.execute("""
                UPDATE account_allocations SET
                    bound_region = ?,
                    bound_region_strict = ?,
                    bound_egress_type = ?,
                    bound_tier = ?,
                    bound_tier_policy = ?
                WHERE service = ? AND account_id = ?
            """, (
                constraints.get("region") or "",
                1 if constraints.get("region_strict") else 0,
                constraints.get("egress_type") or "",
                constraints.get("tier") or "",
                constraints.get("tier_policy") or "",
                service, account_id
            ))
            return cur.rowcount > 0

    def update_allocation_node(self, service: str, account_id: str, new_node_name: str) -> bool:
        now_str = datetime.now().isoformat()
        with self._get_conn() as conn:
            cur = conn.execute("""
                UPDATE account_allocations
                SET node_name = ?, allocated_at = ?
                WHERE service = ? AND account_id = ?
            """, (new_node_name, now_str, service, account_id))
            return cur.rowcount > 0

    def get_allocation(self, service: str, account_id: str) -> Optional[Dict[str, Any]]:
        with self._get_conn() as conn:
            row = conn.execute("""
                SELECT a.service, a.account_id, a.node_name, a.allocated_at,
                       n.host, n.port, n.protocol, n.region, n.egress_type, n.exit_ip, n.status
                FROM account_allocations a
                JOIN nodes n ON a.node_name = n.name
                WHERE a.service = ? AND a.account_id = ?
            """, (service, account_id)).fetchone()
            return dict(row) if row else None

    def list_allocations_by_service(self, service: str) -> List[Dict[str, Any]]:
        with self._get_conn() as conn:
            rows = conn.execute("""
                SELECT a.service, a.account_id, a.node_name, a.allocated_at,
                       n.host, n.port, n.protocol, n.region, n.egress_type, n.exit_ip, n.status
                FROM account_allocations a
                JOIN nodes n ON a.node_name = n.name
                WHERE a.service = ?
                ORDER BY a.account_id ASC
            """, (service,)).fetchall()
            return [dict(r) for r in rows]

    def delete_allocation(self, service: str, account_id: str) -> bool:
        """
        Unbinds an account from a service.

        The legacy `leases` table is a mirror of the `default` namespace, so it must be
        cleared in the same transaction once the account has no bindings left anywhere.
        Otherwise `acquire_for_account` would resurrect the released lease and the
        account would silently remain bound while no longer counting against capacity.

        2026-11-15 review P1: 删除也是绑定变更 —— epoch 不推进的话下游
        (grok2api /v1/bindings/epoch 轮询) 永远看不到这次释放, 继续拨已解绑
        的出口。to_node=NULL 即 "绑定已消失" 的 change 语义。
        """
        now_str = datetime.now().isoformat()
        with self._get_conn() as conn:
            with self._immediate_txn(conn):
                prev = conn.execute(
                    "SELECT node_name FROM account_allocations WHERE service = ? AND account_id = ?",
                    (service, account_id)
                ).fetchone()
                if not prev:
                    return False
                cur = conn.execute("""
                    DELETE FROM account_allocations
                    WHERE service = ? AND account_id = ?
                """, (service, account_id))

                epoch = self._advance_binding_epochs(conn, {service}, now_str)[service]
                conn.execute("""
                    INSERT INTO binding_changes (service, epoch, account_id, from_node, to_node, reason, created_at)
                    VALUES (?, ?, ?, ?, NULL, 'allocation_deleted', ?)
                """, (service, epoch, account_id, prev["node_name"], now_str))
                return cur.rowcount > 0

    def migrate_legacy_leases(self, service: str = "default") -> int:
        """
        Backfills `account_allocations` from a legacy `leases` table if present. Idempotent.
        """
        with self._get_conn() as conn:
            has_leases = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='leases'"
            ).fetchone() is not None
            if not has_leases:
                return 0
            rows = conn.execute("""
                SELECT l.account_id, l.node_name, l.assigned_at
                FROM leases l
                WHERE NOT EXISTS (
                    SELECT 1 FROM account_allocations a
                    WHERE a.service = ? AND a.account_id = l.account_id
                )
            """, (service,)).fetchall()
            if not rows:
                return 0
            conn.executemany("""
                INSERT INTO account_allocations (service, account_id, node_name, allocated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(service, account_id) DO NOTHING
            """, [(service, r["account_id"], r["node_name"], r["assigned_at"]) for r in rows])
            return len(rows)

    def get_allocations_overview(self) -> Dict[str, Any]:
        """
        Returns statistical overview of account distribution across nodes.
        """
        with self._get_conn() as conn:
            total_allocations = conn.execute("SELECT COUNT(*) FROM account_allocations").fetchone()[0]

            services = {}
            for row in conn.execute("SELECT service, COUNT(*) as c FROM account_allocations GROUP BY service").fetchall():
                services[row["service"]] = row["c"]

            node_rows = conn.execute("""
                SELECT n.name as node_name, n.region, n.egress_type, n.exit_ip, COUNT(a.account_id) as account_count
                FROM nodes n
                LEFT JOIN account_allocations a ON n.name = a.node_name
                GROUP BY n.name, n.region, n.egress_type, n.exit_ip
                HAVING account_count > 0
                ORDER BY account_count DESC
            """).fetchall()

            return {
                "total_allocations": total_allocations,
                "service_distribution": services,
                "node_stats": [dict(r) for r in node_rows]
            }

    def count_allocations_per_node(self, service: str) -> Dict[str, int]:
        """O(1)-query occupancy map: {node_name: account_count} for a service."""
        with self._get_conn() as conn:
            rows = conn.execute("""
                SELECT node_name, COUNT(*) AS cnt
                FROM account_allocations
                WHERE service = ?
                GROUP BY node_name
            """, (service,)).fetchall()
            return {r["node_name"]: r["cnt"] for r in rows}

    def count_all_allocations_by_node(self) -> Dict[str, int]:
        """Return {node_name: allocation_count} aggregated across all services."""
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT node_name, COUNT(*) AS cnt FROM account_allocations GROUP BY node_name"
            ).fetchall()
            return {str(r["node_name"]): int(r["cnt"]) for r in rows if r["node_name"]}

    def count_all_allocations_by_service(self) -> Dict[str, int]:
        """Return {service: allocation_count} ordered by count DESC, service ASC."""
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT service, COUNT(*) AS cnt FROM account_allocations "
                "GROUP BY service ORDER BY COUNT(*) DESC, service ASC"
            ).fetchall()
            return {str(r["service"]): int(r["cnt"]) for r in rows if r["service"]}

    def list_bound_node_names(self) -> Set[str]:
        """DISTINCT node_name 集合 (target 探活定向用, 2026-12-05):
        目标类 steer 只对"实际承载账号"的节点有意义 —— 全池 1311 healthy ×
        3 canary 的轮长 318~461s > 120s 间隔, 探活常驻饱和且绝大多数为噪声。
        绑定点位 565 个, 定向后探测面砍 ~57%。"""
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT DISTINCT node_name FROM account_allocations "
                "WHERE node_name IS NOT NULL AND node_name != ''"
            ).fetchall()
        return {r["node_name"] for r in rows}

    def count_allocations_per_exit(self, service: str) -> Dict[str, int]:
        """
        Occupancy keyed by real exit identity: exit_ip when probed, else 'node:<name>'.
        Nodes that have not been probed yet cannot be proven to share an exit, so they
        fall back to their node name.
        """
        with self._get_conn() as conn:
            rows = conn.execute("""
                SELECT COALESCE(NULLIF(n.exit_ip, ''), 'node:' || n.name) AS exit_key,
                       COUNT(*) AS cnt
                FROM account_allocations a
                JOIN nodes n ON a.node_name = n.name
                WHERE a.service = ?
                GROUP BY exit_key
            """, (service,)).fetchall()
            return {r["exit_key"]: r["cnt"] for r in rows}

    def get_allocations_for_node(self, node_name: str) -> List[Dict[str, Any]]:
        """All service/account bindings currently pointing at a node (with their bound constraint set)."""
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT service, account_id, node_name, bound_region, bound_region_strict, "
                "bound_egress_type, bound_tier, bound_tier_policy "
                "FROM account_allocations WHERE node_name = ?",
                (node_name,)
            ).fetchall()
            return [dict(r) for r in rows]

    def release_stale_region_promises(self) -> List[Dict[str, Any]]:
        """释放「已不成立」的非 strict region 承诺 (2026-12-10 bound_region 对账).

        背景: bound_region 只记录凭证**当时真正兑现**的区域 —— 绑定落库时
        `_honoured_constraints` 已把节点兑现不了的区域丢掉, 所以"有 bound_region"
        等价于"那一刻节点 region 对得上"。之后 `store_nodes` 会把探活真值修正进
        `nodes.region` (ip_pool_region_drift_fixed_total), 于是账号还坐在一个已不
        属于承诺区的节点上: 承诺既没兑现, 又按 `_find_rehome_candidates` 的
        「region 是硬约束」规则把该账号的 rehome 永久钉在一个它不在的区域
        (rehome_blocked 常驻, 2026-12-10 实测 22 行)。

        non-strict 承诺本来就是 best-effort(调用方明确允许跨区), 既然已不成立,
        继续保留就是把偏好写成谎话; 清空后 rehome 回到正常阶梯, 下一次带 region
        的 acquire 会重新建立真承诺。**strict 承诺不动**: 它必须在 rehome 时硬性
        兑现, 释放等于擅自撕掉调用方的硬约束。

        之所以不反过来把这些账号搬回承诺区: 它们当前健康、正在服务, 为一个已被
        声明为 best-effort 的偏好制造 IP 位移, 正是 §109/§110 明确要止住的换手。
        """
        with self._get_conn() as conn:
            with self._immediate_txn(conn):
                rows = conn.execute("""
                    SELECT a.service, a.account_id, a.node_name,
                           a.bound_region AS bound_region, n.region AS node_region,
                           n.status AS node_status
                    FROM account_allocations a
                    JOIN nodes n ON n.name = a.node_name
                    WHERE a.bound_region <> ''
                      AND COALESCE(a.bound_region_strict, 0) = 0
                """).fetchall()
                # 词表归一后再比: 池内长名(hongkong/tokyo/singapore…)与 ISO(hk/jp/sg…)
                # 并存, 同一国家两种写法不算漂移 (否则会误释放仍然成立的承诺)。
                stale = [r for r in rows
                         if not regions_match(r["bound_region"], r["node_region"])]
                if not stale:
                    return []
                conn.executemany("""
                    UPDATE account_allocations
                       SET bound_region = '', bound_region_strict = 0
                     WHERE service = ? AND account_id = ?
                """, [(r["service"], r["account_id"]) for r in stale])
        released = [dict(r) for r in stale]
        by_service: Dict[str, int] = {}
        for row in released:
            svc = row["service"]
            by_service[svc] = by_service.get(svc, 0) + 1
        for svc, count in by_service.items():
            try:
                self.incr_metric(
                    "ip_pool_bound_region_promise_released_total",
                    {"service": svc},
                    float(count),
                )
            except Exception as e:  # 计量失败不得回滚已经落库的释放
                logging.getLogger("tetherpool.storage").warning(
                    "bound_region release metric failed: %s", e)
        return released

    def _advance_binding_epochs(self, conn, services: set, now_str: str) -> Dict[str, int]:
        """
        Advances the global monotonic binding epoch for each service inside the caller's
        transaction. Kept private: epoch bumps MUST happen in the same transaction as the
        binding write that triggered them, otherwise a downstream reconciler could read a
        half-migrated state.
        """
        epochs: Dict[str, int] = {}
        for service in sorted(services):
            conn.execute("""
                INSERT INTO binding_epoch_state (service, epoch, changed_at)
                VALUES (?, 1, ?)
                ON CONFLICT(service) DO UPDATE SET
                    epoch = binding_epoch_state.epoch + 1,
                    changed_at = excluded.changed_at
            """, (service, now_str))
            row = conn.execute(
                "SELECT epoch FROM binding_epoch_state WHERE service = ?", (service,)
            ).fetchone()
            epochs[service] = row["epoch"] if row else 0
        return epochs

    def get_binding_epoch(self, service: str) -> Optional[Dict[str, Any]]:
        """Returns the current binding epoch for a service (or None when never written)."""
        with self._get_conn() as conn:
            row = conn.execute(
                "SELECT epoch, changed_at FROM binding_epoch_state WHERE service = ?",
                (service,)
            ).fetchone()
            if not row:
                return None
            info: Dict[str, Any] = {"service": service, "epoch": row["epoch"], "changed_at": row["changed_at"]}
            last = conn.execute(
                "SELECT reason FROM binding_changes WHERE service = ? ORDER BY id DESC LIMIT 1",
                (service,)
            ).fetchone()
            info["last_change_reason"] = last["reason"] if last else None
            return info

    def list_binding_changes_since(self, service: str, epoch: int) -> List[BindingChangeRecord]:
        """Incremental binding diff since an epoch, for downstream reconcile pulls (R5b)."""
        with self._get_conn() as conn:
            rows = conn.execute("""
                SELECT id, service, epoch, account_id, from_node, to_node, reason, created_at
                FROM binding_changes
                WHERE service = ? AND epoch > ?
                ORDER BY id ASC
            """, (service, epoch)).fetchall()
            return [BindingChangeRecord(**dict(r)) for r in rows]

    def get_binding_delta_snapshot(
        self, service: str, since_epoch: int, limit: int
    ) -> Dict[str, Any]:
        """Read a binding delta and its current rows from one SQLite snapshot.

        Epochs are the cursor unit: a batch may append several rows with the same
        epoch, so a capped response only advances through complete epochs.
        """
        with self._get_conn() as conn:
            conn.execute("BEGIN")
            try:
                current_row = conn.execute(
                    "SELECT epoch, changed_at FROM binding_epoch_state WHERE service = ?",
                    (service,),
                ).fetchone()
                current_epoch = current_row["epoch"] if current_row else 0
                current_changed_at = current_row["changed_at"] if current_row else None
                retained_epoch_count = conn.execute(
                    "SELECT COUNT(DISTINCT epoch) FROM binding_changes "
                    "WHERE service = ? AND epoch > ? AND epoch <= ?",
                    (service, since_epoch, current_epoch),
                ).fetchone()[0]
                rows = conn.execute("""
                    SELECT id, service, epoch, account_id, from_node, to_node, reason, created_at
                    FROM binding_changes
                    WHERE service = ? AND epoch > ?
                    ORDER BY epoch ASC, id ASC
                    LIMIT ?
                """, (service, since_epoch, limit + 1)).fetchall()
                truncated = len(rows) > limit
                if truncated:
                    cutoff_epoch = rows[limit - 1]["epoch"]
                    rows = conn.execute("""
                        SELECT id, service, epoch, account_id, from_node, to_node, reason, created_at
                        FROM binding_changes
                        WHERE service = ? AND epoch > ? AND epoch <= ?
                        ORDER BY epoch ASC, id ASC
                    """, (service, since_epoch, cutoff_epoch)).fetchall()
                    applied_epoch = cutoff_epoch
                else:
                    applied_epoch = current_epoch if not rows else rows[-1]["epoch"]

                has_more = bool(conn.execute("""
                    SELECT 1 FROM binding_changes
                    WHERE service = ? AND epoch > ? AND epoch <= ?
                    LIMIT 1
                """, (service, applied_epoch, current_epoch)).fetchone())
                changes = [BindingChangeRecord(**dict(row)) for row in rows]
                account_ids = sorted({change.account_id for change in changes})
                allocations: Dict[str, Dict[str, Any]] = {}
                nodes: Dict[str, ProxyNode] = {}
                if account_ids:
                    placeholders = ",".join("?" for _ in account_ids)
                    alloc_rows = conn.execute(f"""
                        SELECT a.account_id, a.node_name, a.allocated_at,
                               n.host, n.port, n.protocol, n.region, n.egress_type, n.exit_ip
                        FROM account_allocations a
                        JOIN nodes n ON a.node_name = n.name
                        WHERE a.service = ? AND a.account_id IN ({placeholders})
                    """, [service, *account_ids]).fetchall()
                    for row in alloc_rows:
                        allocations[row["account_id"]] = dict(row)
                        nodes[row["node_name"]] = ProxyNode(
                            name=row["node_name"], host=row["host"], port=row["port"],
                            protocol=row["protocol"], region=row["region"],
                            egress_type=row["egress_type"], exit_ip=row["exit_ip"],
                        )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
        # 四轮 review S3: since_epoch 落在保留窗之外 (消费方离线 > prune 保留期)
        # 时 changes 为空但 applied_epoch 会直接跳到 current_epoch —— 下游把这个
        # 空 delta 当「无变更」推进游标, 保留窗内的全部变更被静默吞掉, 镜像从此
        # 永久漂移 (路由指向早已换绑/删绑的节点)。gap=true 时下游必须走全量
        # 冷启动导出重建镜像, 而不是信任空 delta。
        expected_epoch_count = max(0, current_epoch - since_epoch)
        retention_gap = since_epoch < current_epoch and (
            retained_epoch_count != expected_epoch_count
        )
        return {
            "changes": changes,
            "allocations": allocations,
            "nodes": nodes,
            "epoch": applied_epoch,
            "current_epoch": current_epoch,
            "changed_at": current_changed_at,
            "truncated": truncated,
            "has_more": has_more,
            "gap": retention_gap,
        }

    def move_account_binding(
        self,
        service: str,
        account_id: str,
        new_node_name: str,
        reason: str = "auto_rehome",
        cross_region_rebind: bool = False
    ) -> Dict[str, Any]:
        """Atomically rewrite one account binding and its compatible mirror."""
        now_str = datetime.now().isoformat()
        with self._get_conn() as conn:
            # 读改写原子化 (2026-11-15 review storage#3): prev 读取与全部写入
            # 同一 IMMEDIATE 快照 —— 并发 move 下两个事务都读到 prev=A 会把
            # binding_changes 的 from_node 写错
            with self._immediate_txn(conn):
                prev = conn.execute(
                    "SELECT node_name FROM account_allocations WHERE service = ? AND account_id = ?",
                    (service, account_id)
                ).fetchone()
                prev_node = prev["node_name"] if prev else None
                if prev_node == new_node_name:
                    return {
                        "moved": False, "already_on_target": True, "account_id": account_id,
                        "service": service, "from_node": prev_node, "to_node": new_node_name
                    }

                conn.execute("""
                    INSERT INTO account_allocations (service, account_id, node_name, allocated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(service, account_id) DO UPDATE SET
                        node_name = excluded.node_name,
                        allocated_at = excluded.allocated_at,
                        rebind_count = account_allocations.rebind_count + 1,
                        last_rebind_reason = ?
                """, (service, account_id, new_node_name, now_str, reason))

                epoch = self._advance_binding_epochs(conn, {service}, now_str)[service]
                conn.execute("""
                    INSERT INTO binding_changes (service, epoch, account_id, from_node, to_node, reason, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                """, (service, epoch, account_id, prev_node, new_node_name, reason, now_str))

        return {
            "moved": True,
            "account_id": account_id,
            "service": service,
            "from_node": prev_node,
            "to_node": new_node_name,
            "epoch": epoch,
            "reason": reason,
            "cross_region_rebind": cross_region_rebind
        }

    def prune_binding_changes(self, keep_days: int = 7) -> int:
        """
        Deletes binding_changes rows older than keep_days. Without this the incremental
        reconciliation log (one row per rebind, 511+ rows per host outage) would grow
        unbounded. Downstreams whose `since_epoch` predates the retention window must do a
        full cold-start export instead of trusting an empty delta.
        """
        cutoff = (datetime.now() - timedelta(days=keep_days)).isoformat()
        return self._chunked_prune("binding_changes", "created_at", cutoff)

    def get_allocations_for_domain(self, fault_domain: str) -> List[Dict[str, Any]]:
        """All service/account bindings pointing at any node inside a failure domain."""
        with self._get_conn() as conn:
            rows = conn.execute("""
                SELECT a.service, a.account_id, a.node_name, n.host, n.fault_domain, n.region, n.egress_type
                FROM account_allocations a
                JOIN nodes n ON a.node_name = n.name
                WHERE n.fault_domain = ? OR (n.fault_domain = '' AND n.host = ?)
                ORDER BY a.service ASC, a.account_id ASC
            """, (fault_domain, fault_domain)).fetchall()
            return [dict(r) for r in rows]
