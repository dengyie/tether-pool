"""Public showcase and admin-only HTTP routes for the IP-Pool routes & BFF."""

from __future__ import annotations

import json
import re
import time
from typing import Optional
from urllib.parse import parse_qs, quote, urlsplit

import pool_admin

_SUB_SLOT_ACTION_RE = re.compile(r"^/ippool/api/subscriptions/(\d+)/(probe|update|delete)$")
_ADMIN_IPPOOL_TABS = frozenset(
    {"users", "overview", "subscriptions", "automation", "share", "diagnostics", "showcase"}
)


def _resolve_admin_redirect_target(raw_path: str) -> str:
    """Resolve safe `/admin` tab redirect target from `/ippool` or `/admin/pool` query."""
    query = parse_qs(urlsplit(raw_path or "").query)
    tab = (query.get("tab") or [""])[0].strip().lower()
    if tab == "ippool":
        tab = "overview"
    if tab == "users":
        return "/admin"
    if tab in _ADMIN_IPPOOL_TABS:
        return f"/admin?tab={tab}"
    return "/admin?tab=overview"


class IpPoolRoutesMixin:
    """Route handlers mounted under `/ippool` (role-aware), `/admin/pool`, and `/ippool/api/*`."""

    def _serve_admin_pool_redirect(self) -> None:
        user = self._current_user()
        if user is None:
            self._redirect("/login")
            return
        if user.get("role") != "admin":
            self._redirect("/dashboard?err=" + quote("仅管理员可访问 IP-Pool 控制台"))
            return
        self._redirect(_resolve_admin_redirect_target(self.path))

    def _serve_ippool(self) -> None:
        user = self._current_user()
        if user is not None and user.get("role") == "admin":
            self._redirect(_resolve_admin_redirect_target(self.path))
            return
        showcase = pool_admin.fetch_public_pool_showcase(self._ctx.state)
        if user is not None:
            tok, setc = self._csrf_pair()
            html_body = self._ctx.pages.ippool_public_page(
                showcase, role="user", logout_csrf=tok
            )
            self._send_authed_html(html_body, user, setc)
            return
        html_body = self._ctx.pages.ippool_public_page(
            showcase, role="anon", logout_csrf=""
        )
        self._send(
            200,
            html_body.encode("utf-8"),
            ctype="text/html; charset=utf-8",
            headers=self._page_headers(),
        )

    def _send_json_no_store(self, status: int, payload: dict) -> None:
        self._send(
            int(status),
            json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            ctype="application/json; charset=utf-8",
            headers=[("Cache-Control", "no-store")],
        )

    def _send_json_public(
        self,
        status: int,
        payload: dict,
        *,
        cacheable: Optional[bool] = None,
    ) -> None:
        is_ok = (int(status) == 200) if cacheable is None else (int(status) == 200 and bool(cacheable))
        cc = "public, max-age=30" if is_ok else "no-store"
        self._send(
            int(status),
            json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8"),
            ctype="application/json; charset=utf-8",
            headers=[("Cache-Control", cc)],
        )

    def _serve_ippool_public_overview(self) -> None:
        showcase = pool_admin.fetch_public_pool_showcase(self._ctx.state)
        self._send_json_public(
            200,
            showcase,
            cacheable=bool(showcase.get("pool_reachable")),
        )

    def _serve_ippool_public_trends(self) -> None:
        q = parse_qs(urlsplit(self.path).query)
        try:
            hours = int((q.get("hours") or ["24"])[0])
        except ValueError:
            hours = 24
        code, payload = pool_admin.fetch_public_trends(hours=hours)
        self._send_json_public(code, payload)

    def _serve_ippool_overview(self) -> None:
        admin = self._require_admin_api()
        if admin is None:
            return
        uptime_s = max(0, int(time.time() - self._ctx.started_at))
        self._send_json_no_store(
            200,
            pool_admin.fetch_overview(self._ctx.state, uptime_s=uptime_s),
        )

    def _serve_ippool_nodes(self) -> None:
        admin = self._require_admin_api()
        if admin is None:
            return
        q = parse_qs(urlsplit(self.path).query)
        try:
            page = int((q.get("page") or ["1"])[0])
            page_size = int((q.get("page_size") or ["25"])[0])
        except ValueError:
            page, page_size = 1, 25
        code, payload = pool_admin.fetch_nodes(
            q=(q.get("q") or [""])[0],
            region=(q.get("region") or [""])[0],
            status=(q.get("status") or [""])[0],
            policy=(q.get("policy") or [""])[0],
            source=(q.get("source") or [""])[0],
            preset=(q.get("preset") or [""])[0],
            sort=(q.get("sort") or ["policy"])[0],
            page=page,
            page_size=page_size,
        )
        self._send_json_no_store(code, payload)

    def _serve_ippool_trends(self) -> None:
        admin = self._require_admin_api()
        if admin is None:
            return
        q = parse_qs(urlsplit(self.path).query)
        try:
            hours = int((q.get("hours") or ["24"])[0])
        except ValueError:
            hours = 24
        try:
            bucket_minutes = int((q.get("bucket_minutes") or ["60"])[0])
        except ValueError:
            bucket_minutes = 60
        code, payload = pool_admin.fetch_trends(hours=hours, bucket_minutes=bucket_minutes)
        self._send_json_no_store(code, payload)

    def _serve_ippool_jobs(self) -> None:
        admin = self._require_admin_api()
        if admin is None:
            return
        code, payload = pool_admin.fetch_jobs()
        self._send_json_no_store(code, payload)

    def _serve_ippool_quarantines(self) -> None:
        admin = self._require_admin_api()
        if admin is None:
            return
        q = parse_qs(urlsplit(self.path).query)
        service = (q.get("service") or [""])[0]
        code, payload = pool_admin.fetch_quarantines(service=service)
        self._send_json_no_store(code, payload)

    def _post_ippool_api(self, path: str, raw: bytes) -> None:
        admin = self._require_admin_api()
        if admin is None:
            return
        body: dict = {}
        if raw.strip():
            try:
                parsed = json.loads(raw.decode("utf-8", "replace"))
                if not isinstance(parsed, dict):
                    raise ValueError("expected JSON object")
                body = parsed
            except ValueError as exc:
                self._send_json_no_store(400, {"error": f"bad json: {exc}"})
                return
        if not self._csrf_header_ok(body):
            self._send_json_no_store(403, {"error": "csrf validation failed"})
            return

        actor = str(admin.get("username") or "admin")

        if path == "/ippool/api/subscriptions/preflight":
            code, payload = pool_admin.preflight_subscription(body)
            self._send_json_no_store(code, payload)
            return

        if path == "/ippool/api/subscriptions/probe-all":
            code, payload = pool_admin.probe_all_subscriptions(body)
            if code == 200:
                self._audit(
                    actor,
                    "ippool.sub.probe_all",
                    probed=int(payload.get("probed") or 0),
                    failed=int(payload.get("failed_count") or 0),
                    auto_disabled=payload.get("auto_disabled_slots") or [],
                )
            self._send_json_no_store(code, payload)
            return

        if path == "/ippool/api/subscriptions":
            code, payload = pool_admin.create_subscription(body)
            if code in (200, 201):
                src = payload.get("source") or {}
                self._audit(
                    actor,
                    "ippool.sub.create",
                    target=str(src.get("env_key") or ""),
                    url_masked=str(src.get("url_masked") or ""),
                    label=str(src.get("label") or ""),
                )
            self._send_json_no_store(code, payload)
            return

        if path == "/ippool/api/subscriptions/refresh":
            code, payload = pool_admin.trigger_refresh(body)
            if code in (200, 202):
                job = payload.get("job") or {}
                slots = job.get("slots") if isinstance(job, dict) else None
                if slots is None:
                    slots = body.get("slots")
                audit_kw = {
                    "target": str(job.get("target") or body.get("target") or "sub"),
                    "job_id": str(job.get("id") or ""),
                }
                if isinstance(slots, list) and slots:
                    audit_kw["slots"] = slots
                self._audit(actor, "ippool.sub.refresh", **audit_kw)
            self._send_json_no_store(code, payload)
            return

        if path == "/ippool/api/subscriptions/hygiene":
            code, payload = pool_admin.run_subscription_hygiene(body)
            if code == 200 and not bool(body.get("dry_run", True)):
                disabled_slots = payload.get("disabled_slots") or payload.get("disabled") or []
                if not disabled_slots and isinstance(payload.get("candidates"), list):
                    disabled_slots = [
                        c.get("slot")
                        for c in payload["candidates"]
                        if isinstance(c, dict) and c.get("action") in ("disabled", "soft_disabled")
                    ]
                self._audit(
                    actor,
                    "ippool.sub.hygiene",
                    disabled_slots=disabled_slots,
                    disabled_count=int(payload.get("disabled_count") or len(disabled_slots)),
                )
            self._send_json_no_store(code, payload)
            return

        if path == "/ippool/api/pool/probe":
            force = bool(body.get("force", False))
            code, payload = pool_admin.trigger_pool_probe(force=force)
            if code == 200:
                self._audit(actor, "ippool.pool.probe", force=force)
            self._send_json_no_store(code, payload)
            return

        if path == "/ippool/api/nodes/share-policy":
            name = str(body.get("name") or "").strip()
            policy = str(body.get("policy") or "").strip().lower()
            if not name:
                self._send_json_no_store(422, {"error": "node name is required"})
                return
            code, payload = pool_admin.set_node_share_policy(name, policy)
            if code == 200:
                sync_status = {}
                if hasattr(self._ctx.state, "invalidate_pool_feed_cache"):
                    sync_status = self._ctx.state.invalidate_pool_feed_cache(refresh=True)
                payload["pool_feed"] = sync_status
                self._audit(actor, "ippool.node.share_policy", target=name, policy=policy)
            self._send_json_no_store(code, payload)
            return

        if path == "/ippool/api/nodes/share-policy/batch":
            items = body.get("items")
            if items is None and isinstance(body.get("names"), list):
                pol = str(body.get("policy") or "").strip().lower()
                items = [{"name": str(n or "").strip(), "policy": pol} for n in body["names"]]
            if not isinstance(items, list) or not items:
                self._send_json_no_store(422, {"error": "items or names+policy is required"})
                return
            code, payload = pool_admin.set_nodes_share_policy_batch(items)
            if code == 200:
                sync_status = {}
                if hasattr(self._ctx.state, "invalidate_pool_feed_cache"):
                    sync_status = self._ctx.state.invalidate_pool_feed_cache(refresh=True)
                payload["pool_feed"] = sync_status
                self._audit(
                    actor,
                    "ippool.node.share_policy_batch",
                    requested=len(items),
                    updated=int(payload.get("updated_count") or 0),
                    policies=sorted({
                        str(i.get("policy") or "").strip().lower()
                        for i in items
                        if isinstance(i, dict) and i.get("policy")
                    }),
                )
            self._send_json_no_store(code, payload)
            return

        if path == "/ippool/api/nodes/probe":
            name = str(body.get("name") or body.get("node_name") or "").strip()
            if not name:
                self._send_json_no_store(422, {"error": "node name is required"})
                return
            code, payload = pool_admin.probe_single_node(name)
            if code == 200:
                self._audit(
                    actor,
                    "ippool.node.probe",
                    target=name,
                    success=bool(payload.get("success")),
                    latency_ms=payload.get("latency_ms"),
                )
            self._send_json_no_store(code, payload)
            return

        if path == "/ippool/api/nodes/reset-circuit":
            name = str(body.get("name") or body.get("node_name") or "").strip()
            if not name:
                self._send_json_no_store(422, {"error": "node name is required"})
                return
            code, payload = pool_admin.reset_node_circuit(name)
            if code == 200:
                self._audit(actor, "ippool.node.reset_circuit", target=name)
            self._send_json_no_store(code, payload)
            return

        if path == "/ippool/api/nodes/probe-target":
            name = str(body.get("name") or body.get("node_name") or "").strip()
            target_url = str(body.get("target_url") or "").strip()
            if not name:
                self._send_json_no_store(422, {"error": "node name is required"})
                return
            if not target_url:
                self._send_json_no_store(422, {"error": "target_url is required"})
                return
            code, payload = pool_admin.probe_node_target(name, target_url)
            if code == 200:
                self._audit(
                    actor,
                    "ippool.node.probe_target",
                    target=name,
                    target_url=target_url,
                    success=bool(payload.get("success")),
                    latency_ms=payload.get("latency_ms"),
                )
            self._send_json_no_store(code, payload)
            return

        if path == "/ippool/api/nodes/toggle":
            name = str(body.get("name") or body.get("node_name") or "").strip()
            enabled_raw = body.get("enabled")
            if not name:
                self._send_json_no_store(422, {"error": "node name is required"})
                return
            if not isinstance(enabled_raw, bool):
                self._send_json_no_store(422, {"error": "enabled must be a boolean"})
                return
            code, payload = pool_admin.set_node_enabled(name, enabled_raw)
            if code == 200:
                sync_status = {}
                if hasattr(self._ctx.state, "invalidate_pool_feed_cache"):
                    sync_status = self._ctx.state.invalidate_pool_feed_cache(refresh=True)
                payload["pool_feed"] = sync_status
                self._audit(
                    actor,
                    "ippool.node.enable" if enabled_raw else "ippool.node.disable",
                    target=name,
                )
            self._send_json_no_store(code, payload)
            return

        if path == "/ippool/api/nodes/rehome":
            name = str(body.get("name") or body.get("node_name") or "").strip()
            if not name:
                self._send_json_no_store(422, {"error": "node name is required"})
                return
            code, payload = pool_admin.rehome_node_leases(name)
            if code == 200:
                self._audit(
                    actor,
                    "ippool.node.rehome",
                    target=name,
                    rehomed_count=int(payload.get("rehomed_count") or 0),
                    blocked_count=int(payload.get("rehome_blocked_count") or 0),
                )
            self._send_json_no_store(code, payload)
            return

        if path == "/ippool/api/nodes/revive":
            name = str(body.get("name") or body.get("node_name") or "").strip()
            if not name:
                self._send_json_no_store(422, {"error": "node name is required"})
                return
            code, payload = pool_admin.revive_tombstoned_node(name)
            if code == 200:
                self._audit(actor, "ippool.node.revive", target=name)
            self._send_json_no_store(code, payload)
            return

        if path == "/ippool/api/quarantines/release":
            service = str(body.get("service") or "").strip()
            node_id = str(body.get("node_id") or body.get("node_name") or "").strip()
            if not service or not node_id:
                self._send_json_no_store(422, {"error": "service and node_id are required"})
                return
            code, payload = pool_admin.release_quarantine(service, node_id)
            if code == 200:
                self._audit(
                    actor,
                    "ippool.quarantine.release",
                    service=service,
                    target=node_id,
                    released=int(payload.get("released") or 0),
                )
            self._send_json_no_store(code, payload)
            return

        if path == "/ippool/api/pool-feed/sync":
            sync_status = {}
            if hasattr(self._ctx.state, "invalidate_pool_feed_cache"):
                sync_status = self._ctx.state.invalidate_pool_feed_cache(refresh=True)
            self._audit(actor, "ippool.feed.sync", count=int(sync_status.get("count") or 0))
            self._send_json_no_store(200, {"ok": True, "pool_feed": sync_status})
            return

        m = _SUB_SLOT_ACTION_RE.match(path)
        if m:
            slot = int(m.group(1))
            action = m.group(2)
            if action == "probe":
                code, payload = pool_admin.probe_subscription_slot(slot)
                if code == 200:
                    self._audit(actor, "ippool.sub.probe", target=f"SUB{slot}")
                self._send_json_no_store(code, payload)
                return
            if action == "update":
                code, payload = pool_admin.update_subscription(slot, body)
                if code == 200:
                    changed = sorted(k for k in body if k in ("label", "notes", "relay", "region_override", "enabled"))
                    if "url" in body and body.get("url"):
                        changed.append("url_rotated")
                    self._audit(actor, "ippool.sub.update", target=f"SUB{slot}", fields=changed)
                self._send_json_no_store(code, payload)
                return
            if action == "delete":
                purge = bool(body.get("purge", False))
                code, payload = pool_admin.delete_subscription(slot, purge=purge)
                if code == 200:
                    self._audit(actor, "ippool.sub.delete", target=f"SUB{slot}", purge=purge)
                self._send_json_no_store(code, payload)
                return

        self._send_json_no_store(404, {"error": "not found"})
