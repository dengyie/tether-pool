#!/usr/bin/env python3
"""gateway/mesh_chain_proxy.py - SOCKS5-to-SOCKS5 gateway for mesh-node probing.

Why this exists (2026-11-27 root fix):
  tebi has no route to 10.144.144.0/24 (no_tun=true, no tun device), so the
  IP-Pool prober cannot TCP-connect to mesh-node SOCKS5 ports directly.
  The EasyTier SOCKS5 on 127.0.0.1:11080 CAN reach mesh IPs, but httpx only
  supports a single SOCKS5 hop. This gateway bridges the two hops:

    httpx --SOCKS5(user=node-name)--> 127.0.0.1:11081 --SOCKS5-->
        127.0.0.1:11080 (easytier) --SOCKS5--> mesh node host:port
        --SOCKS5--> probe target (e.g. cloudflare.com:443)

  The node is selected by the SOCKS5 username (httpcore sends it when the
  proxy URL carries userinfo, e.g. socks5h://aws-oregon-warp-02@127.0.0.1:11081).
  No-auth clients fall back to MESH_CHAIN_DEFAULT_NODE (health checks).
  The node name -> host:port map is read from nodes.yaml (reloaded on change).

  httpx then does TLS/HTTP itself, so all probe semantics stay in httpx.
  (v1 bug: this proxy used to forward the client's CONNECT verbatim through
  the EasyTier SOCKS5, so probes never touched the mesh node at all and
  every warp node "exited" via 39.98.85.65. v2 chains through the node.)
"""

import asyncio
import gc
import os
import socket
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gateway.transport import socks5_handshake_on_stream  # noqa: E402

LISTEN_HOST = os.environ.get("MESH_CHAIN_LISTEN_HOST", "127.0.0.1")
LISTEN_PORT = int(os.environ.get("MESH_CHAIN_LISTEN_PORT", "11081"))
UPSTREAM_HOST = os.environ.get("MESH_CHAIN_UPSTREAM_HOST", "127.0.0.1")
UPSTREAM_PORT = int(os.environ.get("MESH_CHAIN_UPSTREAM_PORT", "11080"))
NODES_FILE = os.environ.get("MESH_CHAIN_NODES_FILE", "/opt/ip-pool/config/nodes.yaml")
DEFAULT_NODE = os.environ.get("MESH_CHAIN_DEFAULT_NODE", "aws-oregon-warp-02")
HOP_TIMEOUT = float(os.environ.get("MESH_CHAIN_HOP_TIMEOUT", "10"))
BUFFER_SIZE = int(os.environ.get("MESH_CHAIN_BUFFER_SIZE", "32768"))
IDLE_TIMEOUT = float(os.environ.get("MESH_CHAIN_IDLE_TIMEOUT", "120"))
HALF_CLOSE_GRACE = float(os.environ.get("MESH_CHAIN_HALF_CLOSE_GRACE", "5"))
DEBUG = os.environ.get("MESH_CHAIN_DEBUG", "0") == "1"

# SOCKS5 reply codes
REP_SUCCESS = 0x00
REP_GENERAL_FAILURE = 0x01
REP_CONNECTION_NOT_ALLOWED = 0x02
REP_NETWORK_UNREACHABLE = 0x03
REP_HOST_UNREACHABLE = 0x04
REP_CONNECTION_REFUSED = 0x05
REP_TTL_EXPIRED = 0x06
REP_COMMAND_NOT_SUPPORTED = 0x07
REP_ADDRESS_NOT_SUPPORTED = 0x08

_node_map: dict = {}
_node_map_mtime: float = 0.0
_node_map_reload_lock: asyncio.Lock | None = None
_node_map_reload_loop: asyncio.AbstractEventLoop | None = None


def log(*args):
    if DEBUG:
        print("[mesh-chain]", *args, flush=True)


def _strip_yaml_inline_comment(text: str) -> str:
    """Strip an unquoted YAML `# ...` comment while preserving `#` inside quotes."""
    in_single = False
    in_double = False
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\" and in_double:
            i += 2
            continue
        if ch == "'" and not in_double:
            if in_single and i + 1 < n and text[i + 1] == "'":
                i += 2
                continue
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            if i == 0 or text[i - 1].isspace():
                return text[:i].rstrip()
        i += 1
    return text.rstrip()


def _unquote_yaml_scalar(val: str) -> str | None:
    s = val.strip()
    if not s:
        return None
    if len(s) >= 2 and s[0] == "'" and s[-1] == "'":
        return s[1:-1].replace("''", "'")
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        inner = s[1:-1]
        out = []
        i = 0
        n = len(inner)
        while i < n:
            if inner[i] == "\\" and i + 1 < n:
                nxt = inner[i + 1]
                if nxt in ('"', "\\", "/"):
                    out.append(nxt)
                elif nxt == "n":
                    out.append("\n")
                elif nxt == "t":
                    out.append("\t")
                elif nxt == "r":
                    out.append("\r")
                else:
                    out.append("\\" + nxt)
                i += 2
            else:
                out.append(inner[i])
                i += 1
        return "".join(out)
    if s in ("null", "Null", "NULL", "~"):
        return None
    return s


def _parse_nodes_yaml_streaming(path: str) -> dict[str, tuple[str, int]]:
    """Stream-parse block YAML under top-level `nodes:` without importing PyYAML."""
    mapping: dict[str, tuple[str, int]] = {}
    in_nodes = False
    list_indent: int | None = None
    item_key_indent: int | None = None
    cur_name: str | None = None
    cur_host: str | None = None
    cur_port: str | None = None

    def _flush() -> None:
        nonlocal cur_name, cur_host, cur_port
        if cur_name and cur_host and cur_port is not None:
            port_val = int(cur_port)
            if port_val:
                mapping[cur_name] = (cur_host, port_val)
        cur_name = None
        cur_host = None
        cur_port = None

    def _assign_kv(key_raw: str, val_raw: str) -> None:
        nonlocal cur_name, cur_host, cur_port
        key = _unquote_yaml_scalar(key_raw)
        if key not in ("name", "host", "port"):
            return
        val = _unquote_yaml_scalar(val_raw)
        if key == "name":
            cur_name = val
        elif key == "host":
            cur_host = val
        elif key == "port":
            cur_port = val

    with open(path, "r", encoding="utf-8") as f:
        for line_idx, raw in enumerate(f):
            line = raw.rstrip("\r\n")
            if line_idx == 0:
                line = line.lstrip("\ufeff")
            cleaned = _strip_yaml_inline_comment(line)
            if not cleaned or not cleaned.strip():
                continue
            indent = len(cleaned) - len(cleaned.lstrip(" "))
            stripped = cleaned.lstrip(" ")

            if not in_nodes:
                if indent == 0 and stripped == "nodes:":
                    in_nodes = True
                continue

            if indent == 0 and not stripped.startswith("-"):
                if stripped == "---":
                    continue
                _flush()
                in_nodes = False
                list_indent = None
                item_key_indent = None
                if stripped == "nodes:":
                    in_nodes = True
                continue

            if stripped == "-" or stripped.startswith("- "):
                if list_indent is None or indent == list_indent:
                    list_indent = indent
                    _flush()
                    item_key_indent = None
                    after_dash = stripped[1:]
                    rest = after_dash.lstrip(" ")
                    if not rest:
                        continue
                    item_key_indent = indent + 1 + (len(after_dash) - len(rest))
                    if ":" in rest:
                        k, _, v = rest.partition(":")
                        if not v or v[0].isspace():
                            _assign_kv(k, v)
                    continue
                if indent > list_indent:
                    continue

            if item_key_indent is None:
                if list_indent is not None and indent > list_indent:
                    item_key_indent = indent
                else:
                    continue

            if indent == item_key_indent and ":" in stripped:
                k, _, v = stripped.partition(":")
                if not v or v[0].isspace():
                    _assign_kv(k, v)

    if in_nodes:
        _flush()
    return mapping


def load_node_map() -> dict:
    """nodes.yaml -> {name: (host, port)}; reloads only when the file changes."""
    global _node_map, _node_map_mtime
    try:
        mtime = os.path.getmtime(NODES_FILE)
    except OSError:
        return _node_map
    if mtime == _node_map_mtime and _node_map:
        return _node_map
    try:
        mapping = _parse_nodes_yaml_streaming(NODES_FILE)
        if not mapping and os.path.getsize(NODES_FILE) > 0:
            from core.yaml_util import yaml_safe_load

            with open(NODES_FILE, "r", encoding="utf-8") as f:
                data = yaml_safe_load(f) or {}
            for item in data.get("nodes", []) or []:
                name = item.get("name")
                host = item.get("host")
                port = item.get("port")
                if name and host and port:
                    mapping[name] = (str(host), int(port))
            del data
            gc.collect()
        _node_map = mapping
        _node_map_mtime = mtime
        print(f"[mesh-chain] node map loaded: {len(mapping)} nodes from {NODES_FILE}", flush=True)
    except Exception as exc:  # noqa: BLE001 - keep serving the last good map
        print(f"[mesh-chain] node map reload failed ({exc}); keeping {len(_node_map)} nodes", flush=True)
    return _node_map


async def get_node_map_async() -> dict:
    """Fast-path mtime check; offloads blocking YAML parse to a worker thread."""
    global _node_map_reload_lock, _node_map_reload_loop
    try:
        mtime = os.path.getmtime(NODES_FILE)
    except OSError:
        return _node_map
    if mtime == _node_map_mtime and _node_map:
        return _node_map
    loop = asyncio.get_running_loop()
    if _node_map_reload_lock is None or _node_map_reload_loop is not loop:
        _node_map_reload_lock = asyncio.Lock()
        _node_map_reload_loop = loop
    async with _node_map_reload_lock:
        try:
            mtime = os.path.getmtime(NODES_FILE)
        except OSError:
            return _node_map
        if mtime == _node_map_mtime and _node_map:
            return _node_map
        return await asyncio.to_thread(load_node_map)


def _reply(writer: asyncio.StreamWriter, rep: int) -> None:
    writer.write(bytes([0x05, rep, 0x00, 0x01, 0, 0, 0, 0, 0, 0]))


async def _reply_quietly(writer: asyncio.StreamWriter, rep: int) -> None:
    """Send a SOCKS5 error reply without masking cleanup if the client already closed."""
    try:
        _reply(writer, rep)
        await asyncio.wait_for(writer.drain(), timeout=2.0)
    except Exception:
        pass


async def _close_writer_quietly(writer: asyncio.StreamWriter) -> None:
    try:
        writer.close()
        await asyncio.wait_for(writer.wait_closed(), timeout=2.0)
    except Exception:
        pass


async def _relay(
    src: asyncio.StreamReader,
    dst: asyncio.StreamWriter,
    last_active: list[float] | None = None,
) -> None:
    if last_active is None:
        last_active = [time.monotonic()]
    slice_timeout = max(0.01, min(IDLE_TIMEOUT, 30.0))
    try:
        while True:
            try:
                data = await asyncio.wait_for(src.read(BUFFER_SIZE), timeout=slice_timeout)
            except asyncio.TimeoutError:
                # Only time out when BOTH directions have been silent for IDLE_TIMEOUT;
                # active unidirectional streams (e.g. long SSE responses) keep refreshing it.
                if time.monotonic() - last_active[0] >= IDLE_TIMEOUT:
                    break
                continue
            if not data:
                break
            last_active[0] = time.monotonic()
            dst.write(data)
            await dst.drain()
            last_active[0] = time.monotonic()
    except (asyncio.CancelledError, ConnectionResetError, BrokenPipeError):
        pass
    except Exception as exc:  # noqa: BLE001 - relay errors just end the pipe
        log("relay error:", exc)
    finally:
        try:
            if dst.can_write_eof():
                dst.write_eof()
        except (NotImplementedError, RuntimeError, OSError):
            pass


async def _pump_pair(
    client_reader: asyncio.StreamReader,
    client_writer: asyncio.StreamWriter,
    up_reader: asyncio.StreamReader,
    up_writer: asyncio.StreamWriter,
) -> None:
    """Bidirectional pump with shared idle timer and half-close grace."""
    last_active = [time.monotonic()]
    t1 = asyncio.create_task(_relay(client_reader, up_writer, last_active))
    t2 = asyncio.create_task(_relay(up_reader, client_writer, last_active))
    try:
        _done, pending = await asyncio.wait({t1, t2}, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=HALF_CLOSE_GRACE)
            except (asyncio.TimeoutError, Exception):
                pass
    finally:
        for task in (t1, t2):
            if not task.done():
                task.cancel()
        await asyncio.gather(t1, t2, return_exceptions=True)


async def handle_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    node_stream = None
    try:
        # 1. greeting: VER NMETHODS METHODS
        head = await asyncio.wait_for(reader.readexactly(2), timeout=HOP_TIMEOUT)
        ver, nmethods = head
        if ver != 0x05 or nmethods == 0:
            return
        methods = await asyncio.wait_for(reader.readexactly(nmethods), timeout=HOP_TIMEOUT)

        node_name = None
        if 0x02 in methods:
            # username/password auth: the username selects the mesh node
            writer.write(b"\x05\x02")
            await writer.drain()
            sub = await asyncio.wait_for(reader.readexactly(2), timeout=HOP_TIMEOUT)
            if sub[0] != 0x01:
                return
            ulen = sub[1]
            username = (await asyncio.wait_for(reader.readexactly(ulen), timeout=HOP_TIMEOUT)).decode("utf-8", "replace")
            plen = (await asyncio.wait_for(reader.readexactly(1), timeout=HOP_TIMEOUT))[0]
            await asyncio.wait_for(reader.readexactly(plen), timeout=HOP_TIMEOUT)  # password ignored
            writer.write(b"\x01\x00")
            await writer.drain()
            node_name = username or None
        elif 0x00 in methods:
            writer.write(b"\x05\x00")
            await writer.drain()
            node_name = DEFAULT_NODE
        else:
            writer.write(b"\x05\xff")
            await writer.drain()
            return

        if not node_name:
            _reply(writer, REP_HOST_UNREACHABLE)
            await writer.drain()
            return
        node = (await get_node_map_async()).get(node_name)
        if node is None:
            print(f"[mesh-chain] unknown node {node_name!r}; refusing", flush=True)
            _reply(writer, REP_HOST_UNREACHABLE)
            await writer.drain()
            return
        node_host, node_port = node
        log("node", node_name, "->", node_host, node_port)

        # 2. request: VER CMD RSV ATYP DST.ADDR DST.PORT (final destination)
        req = await asyncio.wait_for(reader.readexactly(4), timeout=HOP_TIMEOUT)
        ver, cmd, _rsv, atyp = req
        if ver != 0x05 or cmd != 0x01:  # only CONNECT
            _reply(writer, REP_COMMAND_NOT_SUPPORTED)
            await writer.drain()
            return
        if atyp == 0x01:  # IPv4
            addr = await asyncio.wait_for(reader.readexactly(4), timeout=HOP_TIMEOUT)
            dest_host = socket.inet_ntoa(addr)
        elif atyp == 0x03:  # domain
            ln = (await asyncio.wait_for(reader.readexactly(1), timeout=HOP_TIMEOUT))[0]
            dest_host = (await asyncio.wait_for(reader.readexactly(ln), timeout=HOP_TIMEOUT)).decode()
        elif atyp == 0x04:  # IPv6
            addr = await asyncio.wait_for(reader.readexactly(16), timeout=HOP_TIMEOUT)
            dest_host = socket.inet_ntop(socket.AF_INET6, addr)
        else:
            _reply(writer, REP_ADDRESS_NOT_SUPPORTED)
            await writer.drain()
            return
        dest_port = int.from_bytes(
            await asyncio.wait_for(reader.readexactly(2), timeout=HOP_TIMEOUT), "big")
        log("dest", dest_host, dest_port, "via node", node_name)

        # 3. hop 1: through the EasyTier SOCKS5 to the mesh node
        try:
            up_reader, up_writer = await asyncio.wait_for(
                asyncio.open_connection(UPSTREAM_HOST, UPSTREAM_PORT, limit=BUFFER_SIZE),
                timeout=HOP_TIMEOUT,
            )
        except (asyncio.TimeoutError, OSError) as exc:
            log("upstream connect failed:", exc)
            await _reply_quietly(writer, REP_CONNECTION_REFUSED)
            return
        # Register upstream ownership immediately so finally closes it even if
        # _reply_quietly, IncompleteReadError, or cancellation aborts a handshake.
        node_stream = (up_reader, up_writer)
        try:
            await socks5_handshake_on_stream(
                up_reader, up_writer, node_host, node_port, timeout=HOP_TIMEOUT)
        except asyncio.TimeoutError:
            log("hop1 handshake timeout:", node_name)
            await _reply_quietly(writer, REP_TTL_EXPIRED)
            return
        except (asyncio.IncompleteReadError, ConnectionError, OSError) as exc:
            log("hop1 handshake failed:", node_name, exc)
            await _reply_quietly(writer, REP_CONNECTION_REFUSED)
            return

        # 4. hop 2: through the mesh node to the final destination
        try:
            await socks5_handshake_on_stream(
                up_reader, up_writer, dest_host, dest_port, timeout=HOP_TIMEOUT)
        except asyncio.TimeoutError:
            log("hop2 handshake timeout:", node_name, dest_host, dest_port)
            await _reply_quietly(writer, REP_TTL_EXPIRED)
            return
        except (asyncio.IncompleteReadError, ConnectionError, OSError) as exc:
            log("hop2 handshake failed:", node_name, dest_host, dest_port, exc)
            await _reply_quietly(writer, REP_CONNECTION_REFUSED)
            return

        # 5. success reply + relay both directions
        _reply(writer, REP_SUCCESS)
        await writer.drain()
        await _pump_pair(reader, writer, up_reader, up_writer)
    except (asyncio.TimeoutError, asyncio.IncompleteReadError, ConnectionResetError):
        return
    except Exception as exc:  # noqa: BLE001 - never kill the server on one client
        log("client handler error:", exc)
    finally:
        await _close_writer_quietly(writer)
        if node_stream is not None:
            await _close_writer_quietly(node_stream[1])


async def main() -> None:
    load_node_map()
    server = await asyncio.start_server(handle_client, LISTEN_HOST, LISTEN_PORT, limit=BUFFER_SIZE)
    print(f"[mesh-chain] listening {LISTEN_HOST}:{LISTEN_PORT} "
          f"-> upstream SOCKS5 {UPSTREAM_HOST}:{UPSTREAM_PORT} "
          f"(default node {DEFAULT_NODE})", flush=True)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
