"""Bridge idempotency-cache and remote timeout-recovery tests.

Contracts: the cache is claimed under its own lock before the backend
RLock (in-flight duplicates get an immediate 409), completed responses
replay byte-for-byte, conflicts/full/invalid keys map to the documented
HTTP errors, and a timed-out keyed ``order_send`` can be safely retried
with the same key without executing twice.
"""

import json
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager

from syntiq_mt5 import (
    MT5TransportError,
    OrderType,
    SyntiqMT5,
    TradeAction,
    TradeRequest,
)
from syntiq_mt5._internal.idempotency import BeginKind, IdempotencyCache
from syntiq_mt5.bridge import create_bridge_server
from syntiq_mt5.remote import RemoteMT5Adapter

TOKEN = "test-secret"


class CountingBackend:
    def __init__(
        self,
        *,
        gate: threading.Event | None = None,
        delay: float = 0.0,
        fail: bool = False,
    ) -> None:
        self.order_send_calls = 0
        self._gate = gate
        self._delay = delay
        self._fail = fail
        self.entered = threading.Event()
        self._lock = threading.Lock()

    def initialize(self, *args, **kwargs) -> bool:
        return True

    def shutdown(self, *args, **kwargs) -> bool:
        return True

    def account_info(self) -> dict:
        return {"login": 1}

    def order_send(self, request) -> dict:
        with self._lock:
            self.order_send_calls += 1
        self.entered.set()
        if self._gate is not None:
            self._gate.wait(timeout=10)
        if self._delay:
            time.sleep(self._delay)
        if self._fail:
            raise RuntimeError("backend exploded")
        return {
            "retcode": 10009,
            "deal": 1,
            "order": 2,
            "volume": 0.1,
            "price": 1.1,
            "bid": 1.1,
            "ask": 1.1002,
            "comment": "",
            "request_id": 1,
            "retcode_external": 0,
            "request": None,
        }

    def last_error(self) -> tuple[int, str]:
        return (0, "ok")


def _payload(volume: float = 0.1) -> dict:
    return {
        "operation": "order_send",
        "args": [
            {
                "action": 1,
                "magic": 0,
                "order": 0,
                "symbol": "EURUSD",
                "volume": volume,
                "price": 1.1,
                "stoplimit": 0.0,
                "sl": 0.0,
                "tp": 0.0,
                "deviation": 20,
                "type": 0,
                "type_filling": 0,
                "type_time": 0,
                "expiration": 0,
                "comment": "~testkey0000",
                "position": 0,
                "position_by": 0,
            }
        ],
        "kwargs": {},
    }


def _post(port: int, payload: dict, *, key: str | None = "k1", token: str = TOKEN):
    body = json.dumps(payload).encode()
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/call", data=body, method="POST"
    )
    req.add_header("Content-Type", "application/json")
    req.add_header("Authorization", f"Bearer {token}")
    if key is not None:
        req.add_header("Idempotency-Key", key)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            headers = {k.lower(): v for k, v in resp.headers.items()}
            return resp.status, headers, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        headers = {k.lower(): v for k, v in (exc.headers or {}).items()}
        return exc.code, headers, json.loads(exc.read() or b"{}")


def _wait_health(port: int) -> None:
    deadline = time.time() + 5
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/health", timeout=2
            ) as resp:
                if resp.status == 200:
                    return
        except Exception:  # server not up yet
            time.sleep(0.02)
    raise AssertionError("bridge did not become healthy")


@contextmanager
def _running(backend: CountingBackend, **kwargs) -> Iterator[int]:
    server = create_bridge_server(
        "127.0.0.1", 0, token=TOKEN, backend=backend, **kwargs
    )
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    _wait_health(port)
    try:
        yield port
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _request(volume: float = 0.1) -> TradeRequest:
    return TradeRequest(
        action=TradeAction.DEAL,
        symbol="EURUSD",
        volume=volume,
        price=1.1,
        type=OrderType.BUY,
        comment="entry",
    )


# -- cache unit tests (fake monotonic clock) -----------------------------------


def test_cache_replay_and_conflict() -> None:
    cache = IdempotencyCache(ttl=60, max_entries=4, clock=lambda: 1000.0)
    assert cache.begin("k", "fp1").kind is BeginKind.RUN
    cache.complete("k", "fp1", 200, '{"ok": true}')
    replay = cache.begin("k", "fp1")
    assert replay.kind is BeginKind.REPLAY
    assert replay.body == '{"ok": true}'
    assert cache.begin("k", "fp2").kind is BeginKind.CONFLICT


def test_cache_in_flight_same_fingerprint() -> None:
    cache = IdempotencyCache(ttl=60, max_entries=4, clock=lambda: 1000.0)
    assert cache.begin("k", "fp1").kind is BeginKind.RUN
    assert cache.begin("k", "fp1").kind is BeginKind.IN_FLIGHT


def test_cache_expired_entry_runs_again() -> None:
    now = [1000.0]
    cache = IdempotencyCache(ttl=10, max_entries=4, clock=lambda: now[0])
    cache.begin("k", "fp1")
    cache.complete("k", "fp1", 200, "{}")
    now[0] += 11
    assert cache.begin("k", "fp1").kind is BeginKind.RUN


def test_cache_evicts_oldest_completed() -> None:
    cache = IdempotencyCache(ttl=60, max_entries=2, clock=lambda: 1000.0)
    cache.begin("a", "fpa")
    cache.complete("a", "fpa", 200, "{}")
    cache.begin("b", "fpb")
    cache.complete("b", "fpb", 200, "{}")
    assert cache.begin("c", "fpc").kind is BeginKind.RUN  # evicts a
    cache.complete("c", "fpc", 200, "{}")
    assert cache.begin("b", "fpb").kind is BeginKind.REPLAY
    assert cache.begin("a", "fpa").kind is BeginKind.RUN


def test_cache_full_when_everything_in_flight() -> None:
    cache = IdempotencyCache(ttl=60, max_entries=1, clock=lambda: 1000.0)
    assert cache.begin("a", "fpa").kind is BeginKind.RUN
    assert cache.begin("b", "fpb").kind is BeginKind.FULL


def test_cache_abort_allows_rerun() -> None:
    cache = IdempotencyCache(ttl=60, max_entries=4, clock=lambda: 1000.0)
    assert cache.begin("k", "fp1").kind is BeginKind.RUN
    cache.abort("k")
    assert cache.begin("k", "fp1").kind is BeginKind.RUN


# -- HTTP bridge behaviour ------------------------------------------------------


def test_bridge_replays_completed_response() -> None:
    backend = CountingBackend()
    with _running(backend) as port:
        status1, _, body1 = _post(port, _payload())
        status2, headers2, body2 = _post(port, _payload())
    assert status1 == 200
    assert status2 == 200
    assert headers2.get("idempotent-replay") == "true"
    assert body1 == body2
    assert backend.order_send_calls == 1


def test_bridge_in_flight_duplicate_gets_immediate_409() -> None:
    gate = threading.Event()
    backend = CountingBackend(gate=gate)
    results: list = []
    with _running(backend) as port:
        thread = threading.Thread(
            target=lambda: results.append(_post(port, _payload())),
            daemon=True,
        )
        thread.start()
        assert backend.entered.wait(timeout=5)
        status, headers, body = _post(port, _payload())
        assert status == 409
        assert body["error"]["code"] == "idempotency_in_progress"
        assert headers.get("retry-after") == "1"
        gate.set()
        thread.join(timeout=5)
    assert results[0][0] == 200
    assert backend.order_send_calls == 1


def test_bridge_conflict_on_different_payload() -> None:
    backend = CountingBackend()
    with _running(backend) as port:
        assert _post(port, _payload())[0] == 200
        status, _, body = _post(port, _payload(volume=0.2))
    assert status == 409
    assert body["error"]["code"] == "idempotency_conflict"
    assert backend.order_send_calls == 1


def test_bridge_key_on_non_order_send_rejected() -> None:
    backend = CountingBackend()
    payload = {"operation": "account_info", "args": [], "kwargs": {}}
    with _running(backend) as port:
        status, _, body = _post(port, payload)
    assert status == 400
    assert body["error"]["code"] == "idempotency_not_supported"


def test_bridge_invalid_key_rejected() -> None:
    backend = CountingBackend()
    with _running(backend) as port:
        status, _, body = _post(port, _payload(), key="bad key")
    assert status == 400
    assert body["error"]["code"] == "invalid_idempotency_key"
    assert backend.order_send_calls == 0


def test_bridge_ttl_zero_disables_keyed_calls() -> None:
    backend = CountingBackend()
    with _running(backend, idempotency_ttl=0.0) as port:
        status, _, body = _post(port, _payload())
    assert status == 400
    assert body["error"]["code"] == "idempotency_not_supported"
    assert backend.order_send_calls == 0


def test_bridge_backend_exception_response_is_cached() -> None:
    backend = CountingBackend(fail=True)
    with _running(backend) as port:
        status1, _, _ = _post(port, _payload())
        status2, headers2, _ = _post(port, _payload())
    assert status1 == 500
    assert status2 == 500
    assert headers2.get("idempotent-replay") == "true"
    assert backend.order_send_calls == 1


# -- RemoteMT5Adapter + session integration ------------------------------------


def test_timed_out_keyed_send_retries_safely_with_same_key() -> None:
    backend = CountingBackend(delay=0.6)
    with _running(backend) as port:
        adapter = RemoteMT5Adapter(f"http://127.0.0.1:{port}", token=TOKEN, timeout=0.1)
        with SyntiqMT5(adapter=adapter) as mt5:
            try:
                mt5.order_send(_request(), idempotency_key="k1")
                raise AssertionError("expected MT5TransportError")
            except MT5TransportError as exc:
                assert exc.code == -32000
                assert exc.idempotency_key == "k1"
            # Let the bridge finish the first (timed-out) execution.
            assert backend.entered.wait(timeout=5)
            time.sleep(0.9)
            result = mt5.order_send(_request(), idempotency_key="k1")
            assert result.retcode == 10009
    assert backend.order_send_calls == 1


def test_conflicting_key_surfaces_transport_error_with_key() -> None:
    backend = CountingBackend()
    with _running(backend) as port:
        adapter = RemoteMT5Adapter(f"http://127.0.0.1:{port}", token=TOKEN)
        with SyntiqMT5(adapter=adapter) as mt5:
            mt5.order_send(_request(volume=0.1), idempotency_key="kc")
            try:
                mt5.order_send(_request(volume=0.2), idempotency_key="kc")
                raise AssertionError("expected MT5TransportError")
            except MT5TransportError as exc:
                assert exc.code == -32010
                assert exc.idempotency_key == "kc"
    assert backend.order_send_calls == 1
