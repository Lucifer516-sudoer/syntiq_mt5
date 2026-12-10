"""Zero-dependency MT5 bridge server for remote execution.

Runs on the Windows/Wine host (or Windows VPS) alongside the MetaTrader 5
terminal.  Uses only the Python standard library plus ``MetaTrader5`` — no
third-party packages inside Wine/Windows.

Endpoints:

* ``GET /health`` -> ``200 {"status": "ok"}`` (readiness, unauthenticated).
* ``POST /call`` -> validates the Bearer token, validates the operation
  against the strict ``ALLOWED_OPS`` allowlist, decodes args/kwargs, executes
  ``backend.op(*args, **kwargs)`` + ``backend.last_error()`` atomically under
  a single :class:`threading.RLock`, and returns
  ``200 {"value": <encoded>, "error": {"code": int, "message": str}}``.

Every handler failure is answered with a structured JSON error
(``400``/``401``/``500``); the server thread never crashes.

Usage::

    from syntiq_mt5.bridge import create_bridge_server

    server = create_bridge_server("127.0.0.1", 8765, token="secret")
    server.serve_forever()

CLI::

    SYNTIQ_BRIDGE_TOKEN=secret syntiq-mt5-bridge
"""

from __future__ import annotations

import hmac
import json
import math
import threading
from collections.abc import Mapping
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import import_module
from typing import Any, cast
from urllib.parse import parse_qs, urlsplit

from syntiq_mt5._internal.codec import decode, encode
from syntiq_mt5._internal.idempotency import (
    BeginKind,
    IdempotencyCache,
    request_fingerprint,
    validate_idempotency_key,
)

DEFAULT_LOCK_TIMEOUT = 5.0
"""Seconds a request waits for the terminal lock before returning ``503``."""

DEFAULT_IDEMPOTENCY_TTL = 600.0
"""Seconds a completed keyed ``order_send`` response replays. ``0`` disables."""

DEFAULT_IDEMPOTENCY_MAX_ENTRIES = 1024
"""Maximum live entries in the bridge idempotency cache."""

_CONNECTION_TIMEOUT = 30.0
"""Per-connection socket timeout; stalled clients cannot pin a thread forever."""

_DEEP_HEALTH_TIMEOUT = 1.0
"""Upper bound on the deep health probe's wait for the terminal lock."""

__all__ = ["ALLOWED_OPS", "create_bridge_server", "main"]

# Strict allowlist of MT5 operations the bridge is permitted to execute.
# ``login`` is included because ``SyntiqMT5.login()`` calls it unconditionally.
# ``last_error`` is included for debugging completeness.
ALLOWED_OPS = frozenset(
    {
        "initialize",
        "shutdown",
        "version",
        "login",
        "account_info",
        "terminal_info",
        "positions_get",
        "positions_total",
        "symbols_get",
        "symbols_total",
        "symbol_select",
        "symbol_info",
        "symbol_info_tick",
        "copy_rates_from",
        "copy_rates_from_pos",
        "copy_rates_range",
        "copy_ticks_from",
        "copy_ticks_range",
        "market_book_add",
        "market_book_get",
        "market_book_release",
        "orders_get",
        "orders_total",
        "order_check",
        "order_send",
        "order_calc_margin",
        "order_calc_profit",
        "history_orders_get",
        "history_deals_get",
        "history_orders_total",
        "history_deals_total",
        "last_error",
    }
)


class _BridgeServer(ThreadingHTTPServer):
    """ThreadingHTTPServer with typed bridge state shared with the handler."""

    daemon_threads = True
    allow_reuse_address = True

    token: str
    backend: Any
    lock: threading.RLock
    lock_timeout: float
    # Idempotency cache with its OWN lock, separate from the backend lock:
    # duplicate in-flight keys must 409 immediately, never block behind the
    # terminal call. ``None`` disables the feature (TTL 0).
    idempotency_cache: IdempotencyCache | None


class _BridgeHandler(BaseHTTPRequestHandler):
    """HTTP handler for the bridge.

    Server attributes: ``token``, ``backend``, ``lock``, ``lock_timeout``.
    """

    protocol_version = "HTTP/1.1"

    # ``StreamRequestHandler`` applies this as the accepted-socket timeout, so
    # a half-open or stalled client is dropped instead of holding a thread.
    timeout = _CONNECTION_TIMEOUT

    def log_message(self, format: str, *args: object) -> None:
        """Silence default request logging (noise reduction + slight security)."""

    # -- low-level response helpers -------------------------------------

    def _send_json(
        self,
        status: int,
        body: dict[str, object],
        headers: Mapping[str, str] | None = None,
    ) -> None:
        """Write a JSON response, swallowing disconnects.

        A client that times out or resets mid-response must never produce a
        ``BrokenPipeError`` traceback (Windows reports it as ``WinError 10054``)
        or kill the handler thread.
        """
        self._send_body(status, json.dumps(body).encode("utf-8"), headers)

    def _send_raw(
        self,
        status: int,
        payload: str,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        """Replay an exact cached JSON body byte-for-byte."""
        self._send_body(status, payload.encode("utf-8"), headers)

    def _send_body(
        self,
        status: int,
        payload: bytes,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError, OSError):
            return

    def _idempotency_error(
        self,
        status: int,
        code_name: str,
        message: str,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        """Send a structured idempotency error the remote adapter maps to -3201x."""
        self._send_json(
            status, {"error": {"code": code_name, "message": message}}, headers
        )

    def _read_body(self) -> bytes:
        length = int(self.headers.get("Content-Length", 0) or 0)
        return self.rfile.read(length) if length else b""

    def _error(self, status: int, code: int, message: str) -> None:
        self._send_json(status, {"error": {"code": code, "message": message}})

    def _authenticate(self) -> bool:
        """Return True if the bearer token matches via hmac.compare_digest."""
        server = cast(_BridgeServer, self.server)
        auth = self.headers.get("Authorization", "")
        prefix = "Bearer "
        if not auth.startswith(prefix):
            return False
        provided = auth[len(prefix) :]
        # compare_digest avoids timing leakage; both sides coerced to str.
        return hmac.compare_digest(provided, str(server.token))

    # -- routes ----------------------------------------------------------

    def do_GET(self) -> None:
        parsed = urlsplit(self.path)
        if parsed.path != "/health":
            self._error(400, 400, f"unknown route: {self.path}")
            return
        params = parse_qs(parsed.query)
        deep = params.get("deep", ["0"])[0].lower() in {"1", "true", "yes"}
        if not deep:
            self._send_json(200, {"status": "ok"})
            return
        self._send_json(
            200, {"status": "ok", "terminal_connected": self._terminal_connected()}
        )

    def _terminal_connected(self) -> bool:
        """Probe ``terminal_info()`` under a short, bounded lock wait."""
        server = cast(_BridgeServer, self.server)
        wait = min(server.lock_timeout, _DEEP_HEALTH_TIMEOUT)
        if not server.lock.acquire(timeout=wait):
            return False
        try:
            info = server.backend.terminal_info()
        except Exception:
            return False
        finally:
            server.lock.release()
        return _is_connected(info)

    def do_POST(self) -> None:
        if self.path != "/call":
            self._error(400, 400, f"unknown route: {self.path}")
            return

        # 1. parse body
        try:
            body = json.loads(self._read_body())
        except (json.JSONDecodeError, ValueError):
            self._error(400, 400, "malformed JSON request body")
            return
        if not isinstance(body, dict):
            self._error(400, 400, "request body must be a JSON object")
            return

        # 2. authenticate
        if not self._authenticate():
            self._error(401, 401, "invalid or missing bearer token")
            return

        operation = body.get("operation")
        if not isinstance(operation, str):
            self._error(400, 400, "operation must be a string")
            return

        # 3. allowlist
        if operation not in ALLOWED_OPS:
            self._error(400, 400, f"operation not allowed: {operation}")
            return

        args = body.get("args", [])
        kwargs = body.get("kwargs", {})
        if not isinstance(args, list) or not isinstance(kwargs, dict):
            self._error(400, 400, "args must be a list and kwargs an object")
            return

        try:
            decoded_args = [decode(arg) for arg in args]
            decoded_kwargs = {key: decode(val) for key, val in kwargs.items()}
        except Exception as exc:
            self._error(400, 400, f"failed to decode arguments: {exc}")
            return

        server = cast(_BridgeServer, self.server)
        backend: Any = server.backend
        lock: threading.RLock = server.lock
        lock_timeout: float = server.lock_timeout
        cache = server.idempotency_cache

        # Idempotency claim BEFORE the backend lock: the cache has its own
        # lock, so a duplicate of an in-flight key is answered 409 at once
        # instead of queueing behind the terminal call.
        pending_key: str | None = None
        pending_fingerprint = ""
        idempotency_key = self.headers.get("Idempotency-Key")
        if idempotency_key is not None:
            if operation != "order_send":
                self._idempotency_error(
                    400,
                    "idempotency_not_supported",
                    "Idempotency-Key is only accepted for order_send",
                )
                return
            if cache is None:
                self._idempotency_error(
                    400,
                    "idempotency_not_supported",
                    "idempotency is disabled on this bridge (TTL 0)",
                )
                return
            try:
                validate_idempotency_key(idempotency_key)
                fingerprint = request_fingerprint(
                    operation, decoded_args, decoded_kwargs
                )
            except (TypeError, ValueError) as exc:
                self._idempotency_error(
                    400, "invalid_idempotency_key", f"invalid Idempotency-Key: {exc}"
                )
                return
            decision = cache.begin(idempotency_key, fingerprint)
            if decision.kind is BeginKind.REPLAY:
                self._send_raw(
                    decision.status, decision.body, {"Idempotent-Replay": "true"}
                )
                return
            if decision.kind is BeginKind.IN_FLIGHT:
                self._idempotency_error(
                    409,
                    "idempotency_in_progress",
                    f"request with key {idempotency_key!r} is still executing",
                    {"Retry-After": "1"},
                )
                return
            if decision.kind is BeginKind.CONFLICT:
                self._idempotency_error(
                    409,
                    "idempotency_conflict",
                    f"key {idempotency_key!r} was already used with a different payload",
                )
                return
            if decision.kind is BeginKind.FULL:
                self._idempotency_error(
                    503, "idempotency_cache_full", "idempotency cache is full"
                )
                return
            pending_key = idempotency_key
            pending_fingerprint = fingerprint

        # Bounded backpressure: never queue an operation behind a slow one.
        # Rejecting before the backend runs avoids stale "zombie" executions
        # (for example a delayed ``order_send``) landing after the client gave
        # up, and keeps the caller's retry policy in charge.
        if not lock.acquire(timeout=lock_timeout):
            if pending_key is not None and cache is not None:
                cache.abort(pending_key)
            self._send_json(503, {"error": "bridge_busy"})
            return
        try:
            function = getattr(backend, operation)
            result = function(*decoded_args, **decoded_kwargs)
            code, message = backend.last_error()
        except Exception as exc:
            error_body: dict[str, object] = {
                "error": {
                    "code": 500,
                    "message": f"backend {operation} raised {type(exc).__name__}: {exc}",
                }
            }
            if pending_key is not None and cache is not None:
                cache.complete(
                    pending_key,
                    pending_fingerprint,
                    500,
                    json.dumps(error_body),
                )
            self._send_json(500, error_body)
            return
        finally:
            lock.release()

        success_body: dict[str, object] = {
            "value": encode(result),
            "error": {"code": int(code), "message": str(message)},
        }
        payload = json.dumps(success_body)
        if pending_key is not None and cache is not None:
            cache.complete(pending_key, pending_fingerprint, 200, payload)
        self._send_raw(200, payload)


def _is_connected(info: object) -> bool:
    """Read the ``connected`` flag from a terminal-info record, tolerantly."""
    if info is None:
        return False
    if isinstance(info, dict):
        return bool(info.get("connected", False))
    if hasattr(info, "connected"):
        return bool(cast(Any, info).connected)
    as_dict = getattr(info, "_asdict", None)
    if callable(as_dict):
        return bool(cast(Mapping[str, object], as_dict()).get("connected", False))
    return False


def create_bridge_server(
    host: str,
    port: int,
    *,
    token: str,
    backend: Any | None = None,
    lock_timeout: float = DEFAULT_LOCK_TIMEOUT,
    idempotency_ttl: float = DEFAULT_IDEMPOTENCY_TTL,
    idempotency_max_entries: int = DEFAULT_IDEMPOTENCY_MAX_ENTRIES,
) -> ThreadingHTTPServer:
    """Create (but do not start) a bridge server bound to ``host:port``.

    Args:
        host: Bind address (default ``127.0.0.1``).
        port: TCP port (use ``0`` for an ephemeral port in tests).
        token: Bearer token required on every ``/call``.
        backend: Optional MT5-compatible module. Defaults to the real
            ``MetaTrader5`` module, resolved lazily inside this factory (never
            at module import) so the bridge imports on any platform.
        lock_timeout: Seconds a request waits for the terminal lock before
            answering ``503 {"error": "bridge_busy"}``. Rejection happens
            before the backend is invoked, so no operation runs after the
            client has given up.
        idempotency_ttl: Seconds a completed keyed ``order_send`` response
            replays for same-key retries. ``0`` disables idempotency (keyed
            requests are rejected with 400). The cache is in-memory only:
            a bridge restart loses it and callers must reconcile.
        idempotency_max_entries: Maximum live cache entries.

    Returns:
        A configured :class:`_BridgeServer`. Call ``serve_forever()``
        to start accepting connections.

    Raises:
        ValueError: If ``idempotency_ttl`` is negative/non-finite or
            ``idempotency_max_entries`` is not positive.
    """
    if not math.isfinite(idempotency_ttl) or idempotency_ttl < 0:
        raise ValueError(
            f"idempotency_ttl must be a finite non-negative number, got {idempotency_ttl!r}"
        )
    if idempotency_max_entries <= 0:
        raise ValueError(
            f"idempotency_max_entries must be positive, got {idempotency_max_entries!r}"
        )
    if backend is None:
        backend = import_module("MetaTrader5")

    server = _BridgeServer((host, port), _BridgeHandler)
    server.token = token
    server.backend = backend
    server.lock = threading.RLock()
    server.lock_timeout = lock_timeout
    server.idempotency_cache = (
        None
        if idempotency_ttl == 0
        else IdempotencyCache(ttl=idempotency_ttl, max_entries=idempotency_max_entries)
    )
    return server


def main() -> None:
    """CLI entry point for ``syntiq-mt5-bridge``.

    Reads ``SYNTIQ_BRIDGE_HOST`` (default ``127.0.0.1``),
    ``SYNTIQ_BRIDGE_PORT`` (default ``8765``),
    ``SYNTIQ_BRIDGE_LOCK_TIMEOUT`` (default ``5.0`` seconds),
    ``SYNTIQ_BRIDGE_IDEMPOTENCY_TTL`` (default ``600`` seconds; ``0`` disables),
    ``SYNTIQ_BRIDGE_IDEMPOTENCY_MAX`` (default ``1024`` entries), and
    ``SYNTIQ_BRIDGE_TOKEN`` (required).  Fails fast on startup if the token is
    missing or empty, before binding any port.
    """
    import os
    import sys

    host = os.environ.get("SYNTIQ_BRIDGE_HOST", "127.0.0.1")
    try:
        port = int(os.environ.get("SYNTIQ_BRIDGE_PORT", "8765"))
        lock_timeout = float(
            os.environ.get("SYNTIQ_BRIDGE_LOCK_TIMEOUT", str(DEFAULT_LOCK_TIMEOUT))
        )
        idempotency_ttl = float(
            os.environ.get(
                "SYNTIQ_BRIDGE_IDEMPOTENCY_TTL", str(DEFAULT_IDEMPOTENCY_TTL)
            )
        )
        idempotency_max_entries = int(
            os.environ.get(
                "SYNTIQ_BRIDGE_IDEMPOTENCY_MAX", str(DEFAULT_IDEMPOTENCY_MAX_ENTRIES)
            )
        )
    except ValueError as exc:
        sys.stderr.write(f"error: invalid numeric bridge configuration: {exc}\n")
        raise SystemExit(1) from exc
    token = os.environ.get("SYNTIQ_BRIDGE_TOKEN", "")

    if not token:
        sys.stderr.write(
            "error: SYNTIQ_BRIDGE_TOKEN is required and must not be empty\n"
        )
        raise SystemExit(1)

    server = create_bridge_server(
        host,
        port,
        token=token,
        lock_timeout=lock_timeout,
        idempotency_ttl=idempotency_ttl,
        idempotency_max_entries=idempotency_max_entries,
    )
    print(
        f"syntiq-mt5-bridge listening on {host}:{port} (token configured)",
        file=sys.stderr,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
