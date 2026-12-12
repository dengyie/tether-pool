"""tests/test_gateway_exit_metering.py - Exit byte/connection metering & flush tests."""

import asyncio
import sqlite3
from types import SimpleNamespace

import pytest

from gateway.metrics_collector import GatewayMetricsCollector, _EXIT_USAGE_BUFFER_CAP
from gateway.relay import pump_streams
from gateway.server import ForwardProxyGateway


class _FakeStorageNoExitMethod:
    def incr_metrics(self, entries):
        return None


class _RecordingStorage:
    def __init__(self, fail_times=0, error_factory=None):
        self.metrics_calls = []
        self.exit_calls = []
        self._fail_times = fail_times
        self._error_factory = error_factory or (lambda: RuntimeError("db down"))

    def incr_metrics(self, entries):
        self.metrics_calls.append(list(entries))

    def record_gateway_exit_usage(self, rows, date_utc=None):
        if self._fail_times > 0:
            self._fail_times -= 1
            raise self._error_factory()
        self.exit_calls.append(list(rows))
        return len(rows)


def test_pump_streams_loopback_byte_counters():
    """Real asyncio TCP loopback relay measures exact bytes_out (idx 0) and bytes_in (idx 1)."""
    c2u_payload = b"GET /hello HTTP/1.1\r\nHost: example.com\r\n\r\n" + (b"A" * 4096)
    u2c_payload = b"HTTP/1.1 200 OK\r\nContent-Length: 8192\r\n\r\n" + (b"B" * 8192)

    async def _run():
        upstream_received = bytearray()
        client_received = bytearray()

        async def handle_upstream(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
            try:
                while True:
                    chunk = await reader.read(1024)
                    if not chunk:
                        break
                    upstream_received.extend(chunk)
                writer.write(u2c_payload)
                await writer.drain()
                if writer.can_write_eof():
                    writer.write_eof()
            finally:
                writer.close()
                await writer.wait_closed()

        upstream_srv = await asyncio.start_server(handle_upstream, "127.0.0.1", 0)
        u_port = upstream_srv.sockets[0].getsockname()[1]

        relay_done = asyncio.Event()
        counters = [0, 0]
        outcome_holder = {}

        async def handle_gateway_client(c_reader: asyncio.StreamReader, c_writer: asyncio.StreamWriter):
            r_reader, r_writer = await asyncio.open_connection("127.0.0.1", u_port)
            try:
                outcome_holder["outcome"] = await pump_streams(
                    c_reader, c_writer, r_reader, r_writer, byte_counters=counters
                )
            finally:
                r_writer.close()
                relay_done.set()

        gw_srv = await asyncio.start_server(handle_gateway_client, "127.0.0.1", 0)
        g_port = gw_srv.sockets[0].getsockname()[1]

        try:
            c_reader, c_writer = await asyncio.open_connection("127.0.0.1", g_port)
            c_writer.write(c2u_payload)
            await c_writer.drain()
            if c_writer.can_write_eof():
                c_writer.write_eof()

            while True:
                chunk = await c_reader.read(2048)
                if not chunk:
                    break
                client_received.extend(chunk)
            c_writer.close()
            await c_writer.wait_closed()
            await asyncio.wait_for(relay_done.wait(), timeout=5.0)
        finally:
            gw_srv.close()
            await gw_srv.wait_closed()
            upstream_srv.close()
            await upstream_srv.wait_closed()

        assert bytes(upstream_received) == c2u_payload
        assert bytes(client_received) == u2c_payload
        assert counters[0] == len(c2u_payload)
        assert counters[1] == len(u2c_payload)
        assert outcome_holder["outcome"] == "client_first"

    asyncio.run(_run())


def test_relay_and_monitor_records_exit_usage_on_loopback_and_cancel(monkeypatch):
    """_relay_and_monitor records bytes_in, bytes_out, and connection count even on cancellation."""
    async def _run():
        gw = ForwardProxyGateway.__new__(ForwardProxyGateway)
        gw.storage = _RecordingStorage()
        gw._metrics_buffer = []
        gw._exit_usage_buffer = {}
        gw._metrics_collector = GatewayMetricsCollector(gw)

        # Case 1: normal relay via loopback
        c2u = b"upload-12345"
        u2c = b"download-67890-abcdef"

        async def handle_upstream(reader, writer):
            data = await reader.readexactly(len(c2u))
            assert data == c2u
            writer.write(u2c)
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        upstream_srv = await asyncio.start_server(handle_upstream, "127.0.0.1", 0)
        u_port = upstream_srv.sockets[0].getsockname()[1]

        done = asyncio.Event()

        async def handle_gw(c_reader, c_writer):
            r_reader, r_writer = await asyncio.open_connection("127.0.0.1", u_port)
            await gw._relay_and_monitor(
                c_reader, c_writer, SimpleNamespace(name="exit-hk-1"), r_reader, r_writer
            )
            done.set()

        gw_srv = await asyncio.start_server(handle_gw, "127.0.0.1", 0)
        g_port = gw_srv.sockets[0].getsockname()[1]
        try:
            cr, cw = await asyncio.open_connection("127.0.0.1", g_port)
            cw.write(c2u)
            await cw.drain()
            cw.write_eof()
            got = await cr.read()
            assert got == u2c
            cw.close()
            await cw.wait_closed()
            await asyncio.wait_for(done.wait(), timeout=5.0)
        finally:
            gw_srv.close()
            await gw_srv.wait_closed()
            upstream_srv.close()
            await upstream_srv.wait_closed()

        assert gw._exit_usage_buffer["exit-hk-1"] == [len(u2c), len(c2u), 1]

        # Case 2: CancelledError mid-stream still records transferred bytes + connection
        async def fake_pump_cancel(r1, w1, r2, w2, *, byte_counters=None):
            if byte_counters is not None:
                byte_counters[0] += 111
                byte_counters[1] += 222
            raise asyncio.CancelledError()

        monkeypatch.setattr("gateway.server.pump_streams", fake_pump_cancel)
        dummy_writer = SimpleNamespace(close=lambda: None)
        with pytest.raises(asyncio.CancelledError):
            await gw._relay_and_monitor(
                None, None, SimpleNamespace(name="exit-hk-1"), None, dummy_writer
            )
        assert gw._exit_usage_buffer["exit-hk-1"] == [len(u2c) + 222, len(c2u) + 111, 2]

    asyncio.run(_run())


def test_metrics_collector_flush_aggregates_and_handles_missing_storage_method():
    storage = _RecordingStorage()
    gw = SimpleNamespace(storage=storage, _metrics_buffer=[], _exit_usage_buffer={})
    collector = GatewayMetricsCollector(gw)

    collector.record_exit_usage("node-a", 100, 50, 1)
    collector.record_exit_usage("node-a", 200, 75, 1)
    collector.record_exit_usage("node-b", 10, 20, 2)
    collector.record_exit_usage("", 999, 999, 1)  # empty node ignored

    assert gw._exit_usage_buffer == {
        "node-a": [300, 125, 2],
        "node-b": [10, 20, 2],
    }

    # Flush even when _metrics_buffer is empty
    asyncio.run(collector.flush())
    assert gw._exit_usage_buffer == {}
    assert len(storage.exit_calls) == 1
    assert sorted(storage.exit_calls[0]) == [
        ("node-a", 300, 125, 2),
        ("node-b", 10, 20, 2),
    ]

    # Bare mock storage without record_gateway_exit_usage returns cleanly
    gw_no_method = SimpleNamespace(storage=_FakeStorageNoExitMethod(), _metrics_buffer=[])
    c_no_method = GatewayMetricsCollector(gw_no_method)
    c_no_method.record_exit_usage("node-x", 50, 60, 1)
    asyncio.run(c_no_method.flush())
    assert gw_no_method._exit_usage_buffer == {}


def test_metrics_collector_requeue_on_failure_and_lock_retry(monkeypatch):
    monkeypatch.setattr("gateway.metrics_collector._DB_LOCK_RETRY_BASE_DELAY", 0.001)

    # 1. Transient SQLite lock error retries and succeeds
    lock_storage = _RecordingStorage(
        fail_times=2,
        error_factory=lambda: sqlite3.OperationalError("database is locked"),
    )
    gw1 = SimpleNamespace(storage=lock_storage, _metrics_buffer=[], _exit_usage_buffer={})
    c1 = GatewayMetricsCollector(gw1)
    c1.record_exit_usage("node-lock", 40, 60, 1)
    asyncio.run(c1.flush())
    assert gw1._exit_usage_buffer == {}
    assert lock_storage.exit_calls == [[("node-lock", 40, 60, 1)]]

    # 2. Persistent DB failure requeues boundedly and merges with new arrivals
    err_storage = _RecordingStorage(fail_times=5, error_factory=lambda: RuntimeError("boom"))
    gw2 = SimpleNamespace(storage=err_storage, _metrics_buffer=[], _exit_usage_buffer={})
    c2 = GatewayMetricsCollector(gw2)
    c2.record_exit_usage("node-1", 100, 200, 1)

    # Fill buffer up to cap to also check bound enforcement
    for idx in range(_EXIT_USAGE_BUFFER_CAP + 25):
        c2.record_exit_usage(f"cap-{idx}", 1, 2, 1)
    assert len(gw2._exit_usage_buffer) == _EXIT_USAGE_BUFFER_CAP

    asyncio.run(c2.flush())
    assert len(gw2._exit_usage_buffer) == _EXIT_USAGE_BUFFER_CAP
    assert gw2._exit_usage_buffer["node-1"] == [100, 200, 1]
