"""Tests for share/scripts/sync-from-gateway.sh ETag/304 conditional sync."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit


def _usable_bash() -> str | None:
    cand = shutil.which("bash")
    if not cand:
        return None
    try:
        res = subprocess.run([cand, "-c", "echo ok"], capture_output=True, timeout=5)
        if res.returncode == 0 and b"ok" in res.stdout:
            return cand
    except OSError:
        return None
    return None


class SyncFromGatewayTests(unittest.TestCase):
    def test_etag_conditional_sync_200_304_and_401(self):
        bash_bin = _usable_bash()
        if not bash_bin or not shutil.which("curl"):
            self.skipTest("requires functional bash and curl on PATH")
        script = Path(__file__).resolve().parents[1] / "scripts" / "sync-from-gateway.sh"
        seen_inm = []
        state = {"etag": '"abc123def"', "yaml": "proxies:\n  - name: demo\n"}

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_GET(self):
                parsed = urlsplit(self.path)
                if parsed.path != "/sub/clash":
                    self.send_response(404)
                    self.end_headers()
                    return
                tok = (parse_qs(parsed.query).get("token") or [""])[0]
                if tok != "gw-tok-demo":
                    self.send_response(401)
                    self.end_headers()
                    return
                inm = self.headers.get("If-None-Match", "")
                seen_inm.append(inm)
                if inm == state["etag"]:
                    self.send_response(304)
                    self.send_header("ETag", state["etag"])
                    self.end_headers()
                    return
                body = state["yaml"].encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/yaml; charset=utf-8")
                self.send_header("ETag", state["etag"])
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                tok_file = tmp_path / "client-export.token"
                tok_file.write_text("gw-tok-demo\n", encoding="utf-8")
                etag_file = tmp_path / ".etag"
                dest_file = tmp_path / "airports" / "mango-clash.yaml"

                env = os.environ.copy()
                env.update({
                    "SHARE_STATE_DIR": str(tmp_path),
                    "SHARE_GATEWAY_EXPORT_TOKEN": str(tok_file),
                    "SHARE_GATEWAY_BASE": f"http://127.0.0.1:{srv.server_port}",
                    "SHARE_GATEWAY_ETAG_FILE": str(etag_file),
                    "SHARE_GATEWAY_SYNC_DEST": str(dest_file),
                })

                # 1st sync: 200 writes YAML & saves ETag
                r1 = subprocess.run([bash_bin, str(script)], env=env, capture_output=True, text=True)
                self.assertEqual(r1.returncode, 0, msg=r1.stderr)
                self.assertEqual(dest_file.read_text(encoding="utf-8"), state["yaml"])
                self.assertEqual(etag_file.read_text(encoding="utf-8").strip(), state["etag"])

                # 2nd sync: sends If-None-Match -> 304 no-op
                r2 = subprocess.run([bash_bin, str(script)], env=env, capture_output=True, text=True)
                self.assertEqual(r2.returncode, 0, msg=r2.stderr)
                self.assertEqual(seen_inm, ["", state["etag"]])

                # Bad token -> non-zero exit without clobbering existing YAML
                tok_file.write_text("wrong-tok\n", encoding="utf-8")
                r3 = subprocess.run([bash_bin, str(script)], env=env, capture_output=True, text=True)
                self.assertNotEqual(r3.returncode, 0)
                self.assertEqual(dest_file.read_text(encoding="utf-8"), state["yaml"])
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
