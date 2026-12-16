#!/usr/bin/env python3
"""Public subscription server & entrypoint for mango-share."""

from __future__ import annotations

import os
import re
import signal
import sys
import threading
import time
import traceback
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, Optional
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import clients
import gateway_probe
import ingress
import pages  # noqa: F401 - re-exported for tests & dynamic handler lookup
import share_constants as const
import usage_outbox
from share_state import ShareState
from web import (
    AdminRoutesMixin,
    AppContext,
    BaseShareHandler,
    IpPoolRoutesMixin,
    MemberRoutesMixin,
    SubRoutesMixin,
    _csv_cell,  # noqa: F401 - re-exported for tests
    _html_security_headers,  # noqa: F401 - re-exported for tests
)


_normalize_gateway_proxies = gateway_probe.normalize_gateway_proxies
_POOL_MANAGED: Dict[str, Any] = {'ts': 0.0, 'names': None}

STATE = ShareState()
CLIENTS = clients.ManifestCache(
    os.environ.get('SHARE_CLIENTS_MANIFEST_URL', ''),
    const.state_dir() / 'clients-manifest.json',
)
PER_USER_YAML = os.environ.get('SHARE_PER_USER_YAML', '') == '1'
_STARTED_AT = time.time()


def constant_delay() -> None:
    time.sleep(0.5)


def pool_tick(now: Optional[float] = None) -> list:
    return gateway_probe.pool_tick(STATE, now, managed_cache=_POOL_MANAGED)


def start_pool_worker() -> None:
    gateway_probe.start_pool_worker(lambda: STATE)


def _clients_loop() -> None:
    while True:
        try:
            CLIENTS.refresh()
        except Exception:
            traceback.print_exc()
        time.sleep(CLIENTS.ttl)


def start_clients_worker() -> None:
    if CLIENTS.enabled:
        threading.Thread(target=_clients_loop, name='clients-manifest', daemon=True).start()


def _usage_outbox_loop() -> None:
    cfg = usage_outbox.config(const.state_dir())
    while True:
        try:
            result = usage_outbox.flush(cfg)
            print(
                'mango-share usage outbox '
                f'outbox_pending={result.pending} '
                f'bridge_skipped_duplicate={result.skipped}',
                flush=True,
            )
        except Exception as exc:  # noqa: BLE001 - retry on next interval
            print(f'mango-share WARN usage outbox worker failed: {exc!r}', flush=True)
        time.sleep(max(5.0, float(os.environ.get('SHARE_USAGE_OUTBOX_INTERVAL', '30'))))


def start_usage_outbox_worker() -> None:
    if usage_outbox.enabled():
        threading.Thread(target=_usage_outbox_loop, name='usage-outbox', daemon=True).start()


def probe_manifest_at_startup() -> None:
    """Best-effort one-time manifest probe; never blocks service startup."""
    cfg = ingress.load_config()
    if not cfg.share_backbone_ingress:
        return
    try:
        cfg.share_backbone_state_dir = STATE.paths['state'] / 'backbone'
        entries, status, reason = ingress.fetch_manifest(cfg)
        version = cfg.last_contract_version or 'missing'
        if status == 'unavailable':
            print(
                f'mango-share WARN backbone manifest startup probe failed '
                f'({reason}); continuing without ingress entries',
                flush=True,
            )
        else:
            print(
                f'mango-share backbone manifest startup probe: '
                f'{len(entries)} entries status={status} contract={version}',
                flush=True,
            )
    except Exception as exc:  # noqa: BLE001 - startup must remain available
        print(f'mango-share WARN backbone manifest startup probe error: {exc!r}', flush=True)


def start_manifest_probe() -> None:
    """Launch the one-time probe without delaying socket bind or health checks."""
    if not ingress.load_config().share_backbone_ingress:
        return
    threading.Thread(
        target=probe_manifest_at_startup,
        name='backbone-manifest-startup-probe',
        daemon=True,
    ).start()


def probe_pool_feed_at_startup() -> None:
    """Best-effort initial pool_feed warm-up; never blocks service startup."""
    if not STATE.pool_feed_enabled():
        return
    try:
        proxies, _ = STATE._pool_feed_proxies()
        snap = STATE.pool_feed_status()
        print(
            f'mango-share pool feed startup probe: '
            f'{len(proxies or [])} nodes status={snap.get("status")} '
            f'contract={snap.get("contract") or "missing"}',
            flush=True,
        )
    except Exception as exc:  # noqa: BLE001 - startup must remain available
        print(f'mango-share WARN pool feed startup probe error: {exc!r}', flush=True)


def start_pool_feed_probe() -> None:
    """Launch non-blocking pool_feed cache warm-up at startup."""
    if not STATE.pool_feed_enabled():
        return
    threading.Thread(
        target=probe_pool_feed_at_startup,
        name='pool-feed-startup-probe',
        daemon=True,
    ).start()


class Handler(SubRoutesMixin, MemberRoutesMixin, AdminRoutesMixin, IpPoolRoutesMixin, BaseShareHandler):
    _GET_ROUTES: Dict[str, Callable[['Handler'], None]] = {
        '/': lambda h: h._serve_home(),
        '/index.html': lambda h: h._serve_home(),
        '/brand/mango-connect-mark.png': lambda h: h._serve_brand_asset(),
        '/favicon.ico': lambda h: h._serve_brand_asset(),
        '/health': lambda h: h._serve_health(),
        '/login': lambda h: h._serve_login(),
        '/dashboard': lambda h: h._serve_dashboard(),
        '/dashboard/usage': lambda h: h._serve_dashboard_usage(),
        '/api/usage': lambda h: h._serve_api_usage(),
        '/admin': lambda h: h._serve_admin(),
        '/admin/pool': lambda h: h._serve_admin_pool_redirect(),
        '/ippool': lambda h: h._serve_ippool(),
        '/ippool/api/public/overview': lambda h: h._serve_ippool_public_overview(),
        '/ippool/api/public/trends': lambda h: h._serve_ippool_public_trends(),
        '/ippool/api/overview': lambda h: h._serve_ippool_overview(),
        '/ippool/api/nodes': lambda h: h._serve_ippool_nodes(),
        '/ippool/api/trends': lambda h: h._serve_ippool_trends(),
        '/ippool/api/jobs': lambda h: h._serve_ippool_jobs(),
        '/ippool/api/quarantines': lambda h: h._serve_ippool_quarantines(),
        '/nodes': lambda h: h._serve_nodes(),
        '/docs': lambda h: h._serve_docs(),
        '/clients': lambda h: h._serve_clients(),
        '/nodes/api': lambda h: h._serve_nodes_api(),
        '/admin/audit': lambda h: h._serve_admin_audit(),
        '/admin/audit/export': lambda h: h._serve_admin_audit(export=True),
    }

    _POST_ROUTES: Dict[str, Callable[['Handler', dict], None]] = {
        '/login': lambda h, form: h._post_login(form),
        '/logout': lambda h, form: h._post_logout(form),
        '/dashboard/password': lambda h, form: h._post_dashboard_password(form),
        '/dashboard/regen-token': lambda h, form: h._post_dashboard_regen(form),
        '/admin/users': lambda h, form: h._post_admin_create(form),
    }

    def do_GET(self) -> None:  # noqa: N802
        self.do_HEAD()

    def do_HEAD(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        try:
            if path == '/sub/download':
                self._serve_sub_download()
            elif path == '/sub/export':
                self._serve_sub_export()
            elif path.startswith('/sub/'):
                self._serve_sub()
            elif path.startswith('/info/'):
                self._serve_info()
            elif path.startswith('/static/ui/'):
                self._serve_static_ui(path[len('/static/ui/'):])
            else:
                fn = self._GET_ROUTES.get(path)
                if fn is not None:
                    fn(self)
                else:
                    self._send(404, b'{"error":"not found"}')
        except Exception:  # noqa: BLE001 - last line of defense
            self._internal_error()

    def do_POST(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        try:
            limit = (
                256 * 1024
                if path == '/ingest/traffic'
                else (64 * 1024 if path.startswith('/ippool/api/') else 4096)
            )
            cl_headers = self.headers.get_all('Content-Length') or []
            if len(cl_headers) > 1:
                self.close_connection = True
                self._send(400, b'{"error":"bad content-length"}')
                return
            try:
                length = int(cl_headers[0]) if cl_headers else 0
            except ValueError:
                self.close_connection = True
                self._send(400, b'{"error":"bad content-length"}')
                return
            if self.headers.get('Transfer-Encoding'):
                self.close_connection = True
                self._send(411, b'{"error":"length required"}')
                return
            if length < 0 or length > limit:
                err = (b'{"error":"payload too large"}' if length > limit
                       else b'{"error":"bad content-length"}')
                self.close_connection = True
                self._send(413 if length > limit else 400, err)
                return
            raw = self.rfile.read(length) if length else b''
            if len(raw) != length:
                self.close_connection = True
                self._send(400, b'{"error":"incomplete body"}')
                return
            if path == '/ingest/traffic':
                self._post_ingest(raw)
                return
            if path.startswith('/ippool/api/'):
                self._post_ippool_api(path, raw)
                return
            form = parse_qs(raw.decode('utf-8', 'replace'), keep_blank_values=True)
            fn = self._POST_ROUTES.get(path)
            if fn is not None:
                fn(self, form)
            elif re.match(r'^/admin/users/[^/]+/action$', path):
                uid = path.rstrip('/').rsplit('/', 2)[1]
                self._post_admin_action(uid, form)
            else:
                self._send(404, b'{"error":"not found"}')
        except Exception:  # noqa: BLE001 - last line of defense
            self._internal_error()


class BoundedThreadingHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer bounded by an active-worker semaphore and explicit AppContext."""

    allow_reuse_address = True
    daemon_threads = False
    request_queue_size = 64

    def __init__(
        self,
        server_address: tuple[str, int],
        RequestHandlerClass: Any,
        *,
        max_workers: int = 64,
        app_ctx: Optional[AppContext] = None,
        bind_and_activate: bool = True,
    ) -> None:
        self._max_workers = max(4, int(max_workers))
        self._sem = threading.BoundedSemaphore(self._max_workers)
        self.app_ctx = app_ctx
        super().__init__(
            server_address,
            RequestHandlerClass,
            bind_and_activate=bind_and_activate,
        )

    def process_request(self, request: Any, client_address: Any) -> None:
        if not self._sem.acquire(blocking=False):
            try:
                request.sendall(
                    b'HTTP/1.1 503 Service Unavailable\r\n'
                    b'Content-Type: application/json\r\n'
                    b'Content-Length: 23\r\n'
                    b'Connection: close\r\n\r\n'
                    b'{"error":"server busy"}'
                )
            except OSError:
                pass
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._sem.release()
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._sem.release()


def main() -> int:
    import argparse

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--listen', default=os.environ.get('SHARE_LISTEN', '127.0.0.1'))
    ap.add_argument('--port', type=int, default=int(os.environ.get('SHARE_PORT', '2054')))
    args = ap.parse_args()

    try:
        meta = STATE.ensure_fresh()
        print(f'mango-share ready: {meta.get("node_count")} nodes sha={meta.get("sha256", "")[:12]}', flush=True)
    except Exception as e:
        print(f'mango-share WARN initial render failed: {e}', flush=True)

    start_manifest_probe()
    start_pool_feed_probe()

    if os.environ.get('SHARE_NODE_POOL', '1') != '0':
        start_pool_worker()
    start_clients_worker()
    start_usage_outbox_worker()
    max_workers = max(4, int(os.environ.get('SHARE_MAX_WORKERS', '64')))
    app_ctx = AppContext(
        state=STATE,
        clients=CLIENTS,
        per_user_yaml=PER_USER_YAML,
        started_at=_STARTED_AT,
        pages=pages,
        constant_delay=constant_delay,
    )
    srv = BoundedThreadingHTTPServer(
        (args.listen, args.port),
        Handler,
        max_workers=max_workers,
        app_ctx=app_ctx,
    )

    stop_rfd, stop_wfd = os.pipe()
    os.set_blocking(stop_wfd, False)

    def _shutdown_watcher() -> None:
        try:
            os.read(stop_rfd, 1)
        except OSError:
            return
        srv.shutdown()

    threading.Thread(target=_shutdown_watcher, name='shutdown-watcher', daemon=True).start()

    def _stop(_signum: int, _frame: Any) -> None:
        try:
            os.write(stop_wfd, b'x')
        except OSError:
            pass

    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, _stop)

    print(f'mango-share listening on {args.listen}:{args.port}', flush=True)
    try:
        srv.serve_forever()
    finally:
        for fd in (stop_wfd, stop_rfd):
            try:
                os.close(fd)
            except OSError:
                pass
        srv.server_close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
