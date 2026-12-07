"""Tests for the remote bridge transport layer.

T1: MT5TransportError exists, subclasses MT5Error, and is exported from
syntiq_mt5 top-level namespace.
T2: _internal.codec encode/decode round-trips.
"""

import json
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import namedtuple
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

import syntiq_mt5
from syntiq_mt5 import MT5Error, MT5TransportError


class TestMT5TransportError:
    def test_is_subclass_of_mt5_error(self):
        assert issubclass(MT5TransportError, MT5Error)

    def test_construction_sets_attributes(self):
        exc = MT5TransportError("order_send", 401, "unauthorized")
        assert exc.operation == "order_send"
        assert exc.code == 401
        assert exc.message == "unauthorized"

    def test_str_contains_operation_code_message(self):
        exc = MT5TransportError("order_send", 401, "unauthorized")
        text = str(exc)
        assert "order_send" in text
        assert "401" in text
        assert "unauthorized" in text

    def test_importable_from_top_level(self):
        assert hasattr(syntiq_mt5, "MT5TransportError")
        assert syntiq_mt5.MT5TransportError is MT5TransportError

    def test_listed_in_all(self):
        assert "MT5TransportError" in syntiq_mt5.__all__


class TestCodec:
    """T2: encode/decode wire codec (red phase — codec.py does not exist yet)."""

    # --- import (each test imports inside so T1 tests stay collectible) ---

    def test_import_codec(self):
        from syntiq_mt5._internal.codec import decode, encode  # noqa: F401

    # --- round trips ---

    def test_datetime_round_trip(self):
        from syntiq_mt5._internal.codec import decode, encode

        aware = datetime(2026, 12, 7, 10, 30, 0, tzinfo=UTC)
        encoded = encode(aware)
        assert encoded == {"__mt5_dt__": aware.isoformat()}
        decoded = decode(encoded)
        assert isinstance(decoded, datetime)
        assert decoded.isoformat() == aware.isoformat()

    def test_namedtuple_round_trip(self):
        from syntiq_mt5._internal.codec import decode, encode

        Point = namedtuple("Point", ["x", "y"])
        point = Point(x=1, y=2)
        encoded = encode(point)
        assert encoded == {"__mt5_struct__": {"x": 1, "y": 2}}
        decoded = decode(encoded)
        assert isinstance(decoded, SimpleNamespace)
        assert decoded.x == 1
        assert decoded.y == 2
        # _mapping compatibility: struct -> object with __dict__
        assert hasattr(decoded, "__dict__")

    def test_tuple_round_trip(self):
        from syntiq_mt5._internal.codec import decode, encode

        value = (1, 2, 3)
        encoded = encode(value)
        assert encoded == {"__mt5_tuple__": [1, 2, 3]}
        decoded = decode(encoded)
        # _mapping compatibility: tuple -> tuple
        assert isinstance(decoded, tuple)
        assert decoded == (1, 2, 3)

    def test_list_dict_nesting_preserved(self):
        from syntiq_mt5._internal.codec import decode, encode

        value = {"a": [1, {"b": (2, 3), "c": None}], "d": "e"}
        encoded = encode(value)
        decoded = decode(encoded)
        assert decoded == value

    def test_primitives_passthrough(self):
        from syntiq_mt5._internal.codec import decode, encode

        for value in [None, "str", 1, 1.5, True, False]:
            assert encode(value) == value
            assert decode(value) == value

    def test_unencodable_raises_type_error(self):
        from syntiq_mt5._internal.codec import encode

        with pytest.raises(TypeError):
            encode(object())

    def test_decode_single_tag_dicts(self):
        from syntiq_mt5._internal.codec import decode

        dt = datetime(2026, 12, 7, 10, 30, 0, tzinfo=UTC)
        assert decode({"__mt5_dt__": dt.isoformat()}).isoformat() == dt.isoformat()
        assert isinstance(decode({"__mt5_struct__": {"x": 1}}), SimpleNamespace)
        assert decode({"__mt5_tuple__": [1, 2]}) == (1, 2)
        assert decode({"__mt5_array__": {"cols": ["a"], "rows": [[1]]}}) == [{"a": 1}]

    def test_numpy_structured_array_simulation(self):
        from syntiq_mt5._internal.codec import decode, encode

        class Cell:
            def __init__(self, value):
                self._value = value

            def item(self):
                return self._value

        class Row:
            def __init__(self, values):
                self._values = values

            def __getitem__(self, index):
                return self._values[index]

            def __len__(self):
                return len(self._values)

        class FakeArray:
            def __init__(self, names, rows):
                self.dtype = SimpleNamespace(names=names)
                self._rows = [Row(r) for r in rows]

            def __iter__(self):
                return iter(self._rows)

            def __len__(self):
                return len(self._rows)

        arr = FakeArray(
            ("time", "open"),
            [
                [Cell("2026-01-01"), Cell(1.1)],
                [Cell("2026-01-02"), Cell(2.2)],
            ],
        )

        encoded = encode(arr)
        assert encoded == {
            "__mt5_array__": {
                "cols": ["time", "open"],
                "rows": [["2026-01-01", 1.1], ["2026-01-02", 2.2]],
            }
        }
        decoded = decode(encoded)
        # _mapping compatibility: array -> list of dicts
        assert isinstance(decoded, list)
        assert all(isinstance(row, dict) for row in decoded)
        assert decoded == [
            {"time": "2026-01-01", "open": 1.1},
            {"time": "2026-01-02", "open": 2.2},
        ]


# ---------------------------------------------------------------------------
# T3: bridge server (red phase — syntiq_mt5.bridge does not exist yet).
#
# Every bridge-related import lives *inside* a test function (or the fixture
# below) so the T1/T2 tests above stay collectible even though
# ``syntiq_mt5.bridge`` cannot be imported.
# ---------------------------------------------------------------------------

_AccountInfo = namedtuple("AccountInfo", ["login"])


class FakeBackend:
    """Injectable fake MT5 backend: a mapping of operation name -> callable,
    plus a ``last_error()`` returning ``(code, message)``.

    No real MetaTrader5 is involved and no network outside 127.0.0.1 is used.
    """

    def __init__(self, ops=None, last_error=(1, "Success")):
        self._ops = dict(ops or {})
        self._last_error = last_error
        self.op_flag = False
        self.last_error_saw_op_flag = False

    def __getattr__(self, name):
        if name in self._ops:
            return self._ops[name]
        raise AttributeError(f"no such operation: {name!r}")

    def last_error(self):
        # Called by the bridge right after backend.op(...) inside the same
        # server lock window; record whether op was still "in flight".
        self.last_error_saw_op_flag = self.op_flag
        return self._last_error


def _wait_for_health(port, timeout=5.0):
    url = f"http://127.0.0.1:{port}/health"
    deadline = time.time() + timeout
    last_err = None
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=0.25) as resp:
                if resp.status == 200:
                    return
        except Exception as exc:  # connection refused while coming up
            last_err = exc
        time.sleep(0.02)
    raise AssertionError(f"bridge on port {port} did not become healthy: {last_err}")


def _get(port, path="/health"):
    url = f"http://127.0.0.1:{port}{path}"
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=2) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def _post(port, path="/call", body=None, token=None, raw_body=None):
    url = f"http://127.0.0.1:{port}{path}"
    data = (
        raw_body
        if raw_body is not None
        else (json.dumps(body).encode("utf-8") if body is not None else None)
    )
    req = urllib.request.Request(url, data=data, method="POST")
    if token is not None:
        req.add_header("Authorization", f"Bearer {token}")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=2) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


@pytest.fixture
def bridge():
    """Running bridge on an ephemeral port with a fake backend.

    Yields ``(port, backend)`` and shuts the server down after the test.
    """
    from syntiq_mt5.bridge import create_bridge_server  # runtime only

    backend = FakeBackend()
    server = create_bridge_server("127.0.0.1", 0, token="test-secret", backend=backend)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    _wait_for_health(port)
    try:
        yield port, backend
    finally:
        try:
            server.shutdown()
        finally:
            server.server_close()


class TestBridge:
    """T3: bridge server tests (red phase — ``syntiq_mt5.bridge`` missing)."""

    # --- import / allowlist ---

    def test_allowed_ops_contains_login_and_core_ops(self):
        from syntiq_mt5.bridge import ALLOWED_OPS

        assert isinstance(ALLOWED_OPS, frozenset)
        assert "login" in ALLOWED_OPS
        assert "initialize" in ALLOWED_OPS
        assert "order_send" in ALLOWED_OPS
        assert len(ALLOWED_OPS) >= 30

    # --- health ---

    def test_health_endpoint_returns_ok(self, bridge):
        port, _backend = bridge
        status, body = _get(port, "/health")
        assert status == 200
        assert body == {"status": "ok"}

    # --- call round trip (encode/decode through the wire codec) ---

    def test_call_round_trip_encode_decode(self, bridge):
        from syntiq_mt5._internal.codec import decode

        port, backend = bridge
        # MT5 natively returns namedtuples; they encode to __mt5_struct__ and
        # decode back to SimpleNamespace, which is what the session ingests.
        backend._ops["account_info"] = lambda: _AccountInfo(login=123)

        status, body = _post(
            port,
            "/call",
            body={"operation": "account_info", "args": [], "kwargs": {}},
            token="test-secret",
        )
        assert status == 200
        assert body["error"] == {"code": 1, "message": "Success"}
        decoded = decode(body["value"])
        assert isinstance(decoded, SimpleNamespace)
        assert decoded.login == 123

    # --- auth ---

    def test_wrong_bearer_token_returns_401(self, bridge):
        port, _backend = bridge
        status, body = _post(
            port,
            "/call",
            body={"operation": "account_info", "args": [], "kwargs": {}},
            token="wrong-secret",
        )
        assert status == 401
        assert body["error"]["code"] == 401

    # --- allowlist ---

    def test_disallowed_operation_returns_400(self, bridge):
        port, _backend = bridge
        status, body = _post(
            port,
            "/call",
            body={"operation": "mt5_shutdown", "args": [], "kwargs": {}},
            token="test-secret",
        )
        assert status == 400
        assert body["error"]["code"] == 400

    # --- malformed request ---

    def test_malformed_json_returns_400(self, bridge):
        port, _backend = bridge
        status, body = _post(port, "/call", raw_body=b"not json", token="test-secret")
        assert status == 400
        assert body["error"]["code"] == 400

    # --- backend exception / thread survival ---

    def test_backend_exception_returns_500(self, bridge):
        port, backend = bridge

        def failing_op():
            raise ValueError("boom")

        backend._ops["version"] = failing_op

        status, body = _post(
            port,
            "/call",
            body={"operation": "version", "args": [], "kwargs": {}},
            token="test-secret",
        )
        assert status == 500
        assert body["error"]["code"] == 500
        assert "boom" in body["error"]["message"]

        # server thread still alive: /health still works after a 500
        health_status, _ = _get(port, "/health")
        assert health_status == 200

    # --- rlock atomic capture (op + last_error in the same lock window) ---

    def test_call_uses_rlock_atomic(self, bridge):
        port, backend = bridge

        def op():
            backend.op_flag = True
            return _AccountInfo(login=123)

        backend._ops["account_info"] = op
        status, _ = _post(
            port,
            "/call",
            body={"operation": "account_info", "args": [], "kwargs": {}},
            token="test-secret",
        )
        assert status == 200
        assert backend.last_error_saw_op_flag is True

    # --- default bind ---

    def test_server_default_bind_127_0_0_1(self):
        from syntiq_mt5.bridge import create_bridge_server

        server = create_bridge_server(
            "127.0.0.1", 0, token="test-secret", backend=FakeBackend()
        )
        try:
            assert server.server_address[0] == "127.0.0.1"
        finally:
            server.server_close()

    # --- fail-fast on empty token via main() ---

    def test_main_rejects_empty_token(self, monkeypatch):
        from syntiq_mt5.bridge import main

        monkeypatch.setenv("SYNTIQ_BRIDGE_TOKEN", "")
        monkeypatch.setattr(sys, "argv", ["syntiq-mt5-bridge"])
        with pytest.raises(SystemExit) as exc_info:
            main()
        assert exc_info.value.code != 0


# ---------------------------------------------------------------------------
# T4: RemoteMT5Adapter (red phase — ``syntiq_mt5.remote`` does not exist yet).
#
# Every ``from syntiq_mt5.remote import RemoteMT5Adapter`` and
# ``from syntiq_mt5 import MT5TransportError`` lives *inside* a test function
# so the T1/T2/T3 tests above stay collectible while ``remote.py`` is missing.
# These tests spin a real bridge (T3 ``create_bridge_server`` + fake backend)
# on an ephemeral port and connect a real ``RemoteMT5Adapter`` over httpx.
# ---------------------------------------------------------------------------

_ORDER_SEND_SLEEP_SECONDS = 5.0


class TestRemoteAdapter:
    """T4: RemoteMT5Adapter against a real bridge (red phase)."""

    # --- import / packaging -------------------------------------------------

    def test_import_without_httpx(self):
        """Module imports and the adapter is not a top-level export."""
        from syntiq_mt5.remote import RemoteMT5Adapter

        assert RemoteMT5Adapter is not None
        import syntiq_mt5

        assert "RemoteMT5Adapter" not in syntiq_mt5.__all__

    # --- construction -------------------------------------------------------

    def test_constructor_token_explicit(self):
        from syntiq_mt5.remote import RemoteMT5Adapter

        client = RemoteMT5Adapter("http://127.0.0.1:1", token="abc")
        try:
            client.close()
            client.close()  # close() must be idempotent
        finally:
            client.close()

    def test_constructor_token_from_env(self, monkeypatch):
        from syntiq_mt5.remote import RemoteMT5Adapter

        monkeypatch.setenv("SYNTIQ_BRIDGE_TOKEN", "envtok")
        client = RemoteMT5Adapter("http://127.0.0.1:1")
        try:
            client.close()
        finally:
            client.close()

    def test_constructor_no_token_raises_value_error(self, monkeypatch):
        from syntiq_mt5.remote import RemoteMT5Adapter

        monkeypatch.delenv("SYNTIQ_BRIDGE_TOKEN", raising=False)
        with pytest.raises(ValueError):
            RemoteMT5Adapter("http://127.0.0.1:1")

    # --- round trips through a real bridge ----------------------------------

    def test_health_round_trip(self, bridge):
        from syntiq_mt5.remote import RemoteMT5Adapter

        port, _backend = bridge
        client = RemoteMT5Adapter(f"http://127.0.0.1:{port}", token="test-secret")
        try:
            assert client.health() == {"status": "ok"}
        finally:
            client.close()

    def test_call_round_trip_through_bridge(self, bridge):
        from syntiq_mt5.remote import RemoteMT5Adapter

        port, backend = bridge
        backend._ops["account_info"] = lambda: _AccountInfo(login=7)
        client = RemoteMT5Adapter(f"http://127.0.0.1:{port}", token="test-secret")
        try:
            reply = client.call("account_info")
            assert reply.failed is False
            assert reply.error.code == 1
            assert reply.error.message == "Success"
            assert isinstance(reply.data, SimpleNamespace)
            assert reply.data.login == 7
        finally:
            client.close()

    def test_call_wrong_token_raises_transport_error(self, bridge):
        from syntiq_mt5 import MT5TransportError
        from syntiq_mt5.remote import RemoteMT5Adapter

        port, _backend = bridge
        client = RemoteMT5Adapter(f"http://127.0.0.1:{port}", token="wrong-token")
        try:
            with pytest.raises(MT5TransportError) as exc_info:
                client.call("account_info")
            assert exc_info.value.code == 401
        finally:
            client.close()

    def test_call_disallowed_op_raises_transport_error(self, bridge):
        from syntiq_mt5 import MT5TransportError
        from syntiq_mt5.remote import RemoteMT5Adapter

        port, _backend = bridge
        client = RemoteMT5Adapter(f"http://127.0.0.1:{port}", token="test-secret")
        try:
            with pytest.raises(MT5TransportError) as exc_info:
                client.call("mt5_shutdown")
            assert exc_info.value.code == 400
        finally:
            client.close()

    def test_connection_refused_raises_transport_error(self):
        from syntiq_mt5 import MT5TransportError
        from syntiq_mt5.remote import RemoteMT5Adapter

        client = RemoteMT5Adapter(
            "http://127.0.0.1:1", token="test-secret", timeout=2.0
        )
        try:
            with pytest.raises(MT5TransportError) as exc_info:
                client.call("account_info")
            assert exc_info.value.code == -32000
        finally:
            client.close()

    def test_order_send_at_most_once_on_timeout(self, bridge):
        from syntiq_mt5 import MT5TransportError
        from syntiq_mt5.remote import RemoteMT5Adapter

        port, backend = bridge
        calls = {"n": 0}

        def order_send(*args, **kwargs):
            calls["n"] += 1
            time.sleep(_ORDER_SEND_SLEEP_SECONDS)
            return

        backend._ops["order_send"] = order_send
        client = RemoteMT5Adapter(
            f"http://127.0.0.1:{port}", token="test-secret", timeout=0.1
        )
        try:
            with pytest.raises(MT5TransportError) as exc_info:
                client.call("order_send")
            assert exc_info.value.code == -32000
        finally:
            client.close()

        # No retry: the backend op must have run exactly once.
        assert calls["n"] == 1
