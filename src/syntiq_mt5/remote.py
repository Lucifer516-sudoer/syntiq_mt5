"""Remote transport adapter for the syntiq-mt5 bridge.

``RemoteMT5Adapter`` lets :class:`syntiq_mt5.session.SyntiqMT5` drive a
MetaTrader 5 terminal running on a Windows/Wine host (or Windows VPS) over
HTTP/JSON, without ``pickle``, RPyC, or any third-party dependency inside
Wine/Windows.

The client side depends on ``httpx`` (>=0.27), which is optional: install it
with ``pip install "syntiq-mt5[remote]"``.  Importing this module works
without ``httpx``; constructing :class:`RemoteMT5Adapter` raises
:class:`ImportError` with install instructions when it is missing.

Usage::

    from syntiq_mt5.remote import RemoteMT5Adapter

    adapter = RemoteMT5Adapter("http://127.0.0.1:8765", token="secret")
    with SyntiqMT5(adapter=adapter) as mt5:
        account = mt5.account_info()
"""

from __future__ import annotations

import os
from typing import Any, cast

try:
    import httpx
except ImportError:  # pragma: no cover - optional dependency
    httpx = None  # type: ignore[assignment]

from syntiq_mt5._internal.codec import decode, encode
from syntiq_mt5.adapter import AdapterReply
from syntiq_mt5.errors import ErrorInfo, MT5TransportError

__all__ = ["RemoteMT5Adapter"]

# Transport/protocol error codes (negative, outside the MT5/http range so they
# never collide with a real MT5 retcode or HTTP status).
_ERR_TRANSPORT = -32000  # connect refused / timeout / network / bridge_busy
_ERR_PROTOCOL = -32001  # non-JSON / unexpected response body
_ERR_IDEMPOTENCY_CONFLICT = -32010  # key reused with a different payload
_ERR_IDEMPOTENCY_IN_PROGRESS = -32011  # same key still executing on the bridge
_ERR_IDEMPOTENCY_INVALID = -32012  # invalid key / idempotency unsupported
_ERR_IDEMPOTENCY_CACHE_FULL = -32013  # bridge replay cache at capacity

_BRIDGE_ERROR_CODES = {
    "idempotency_conflict": _ERR_IDEMPOTENCY_CONFLICT,
    "idempotency_in_progress": _ERR_IDEMPOTENCY_IN_PROGRESS,
    "invalid_idempotency_key": _ERR_IDEMPOTENCY_INVALID,
    "idempotency_not_supported": _ERR_IDEMPOTENCY_INVALID,
    "idempotency_cache_full": _ERR_IDEMPOTENCY_CACHE_FULL,
    "bridge_busy": _ERR_TRANSPORT,
}

_INSTALL_HINT = 'pip install "syntiq-mt5[remote]"'


class RemoteMT5Adapter:
    """An :class:`~syntiq_mt5.adapter.MT5Adapter` over HTTP/JSON to a bridge.

    Exactly one HTTP request is made per :meth:`call`; there are no automatic
    retries (not even on ``order_send``), so a timeout leaves the broker
    outcome unknown and the caller must reconcile via
    :meth:`SyntiqMT5.positions` / :meth:`SyntiqMT5.history_deals_get`.
    :meth:`call_idempotent` additionally sends an ``Idempotency-Key`` header
    so an explicit same-key retry replays the bridge's cached response
    instead of submitting twice; failures carry the key on
    :class:`MT5TransportError` for correlation.

    Args:
        base_url: Bridge base URL, e.g. ``"http://127.0.0.1:8765"``.
        token: Bearer token. When omitted, falls back to the
            ``SYNTIQ_BRIDGE_TOKEN`` environment variable. When neither is set,
            raises :class:`ValueError` at construction time.
        timeout: Per-request timeout in seconds.

    Raises:
        ImportError: If ``httpx`` is not installed.
        ValueError: If no bearer token can be resolved.
    """

    def __init__(
        self,
        base_url: str,
        *,
        token: str | None = None,
        timeout: float = 10.0,
    ) -> None:
        """Create a remote adapter bound to ``base_url``.

        Resolves the bearer token (explicit kwarg, then
        ``SYNTIQ_BRIDGE_TOKEN`` env) and opens an ``httpx.Client``.  Raises
        :class:`ImportError` when ``httpx`` is missing and
        :class:`ValueError` when no token can be resolved.
        """
        if httpx is None:
            raise ImportError(
                "RemoteMT5Adapter requires the optional 'remote' extra. "
                f"Install it with: {_INSTALL_HINT}"
            )

        resolved_token = token or os.environ.get("SYNTIQ_BRIDGE_TOKEN")
        if not resolved_token:
            raise ValueError(
                "No bearer token configured for RemoteMT5Adapter. Pass "
                "token=... or set the SYNTIQ_BRIDGE_TOKEN environment "
                "variable."
            )

        self._base_url = base_url.rstrip("/")
        self._token = resolved_token
        self._client = httpx.Client(base_url=base_url, timeout=timeout)
        self._closed = False

    def health(self) -> dict[str, object]:
        """Return ``GET /health`` as a dict (e.g. ``{"status": "ok"}``).

        Raises:
            MT5TransportError: On transport or protocol failure.
        """
        try:
            response = self._client.get("/health")
        except httpx.HTTPError as exc:
            raise MT5TransportError("health", _ERR_TRANSPORT, str(exc)) from exc

        try:
            return cast(dict[str, object], response.json())
        except (ValueError, TypeError) as exc:
            raise MT5TransportError(
                "health", _ERR_PROTOCOL, f"non-JSON /health response: {exc}"
            ) from exc

    def call(
        self,
        operation: str,
        /,
        *args: Any,
        **kwargs: Any,
    ) -> AdapterReply:
        """Invoke one MT5 operation on the bridge and return an ``AdapterReply``.

        Encodes ``args``/``kwargs`` via the wire codec, POSTs to ``/call``
        with a Bearer token, decodes the reply, and maps transport/auth/protocol
        failures to :class:`MT5TransportError`.  MT5-level errors come back as
        ``AdapterReply(failed=True, error=ErrorInfo(...))`` so the session can
        raise :class:`~syntiq_mt5.errors.MT5CallError` exactly as with the
        native adapter.

        There is no automatic retry.
        """
        return self._request(operation, args, kwargs, idempotency_key=None)

    def call_idempotent(
        self,
        operation: str,
        idempotency_key: str,
        /,
        *args: Any,
        **kwargs: Any,
    ) -> AdapterReply:
        """Invoke one operation under an ``Idempotency-Key`` header.

        Identical to :meth:`call` except the bridge deduplicates retries:
        the same key and payload replay the first completed response instead
        of re-executing, while the first attempt is still running the bridge
        answers ``409``. Exactly one HTTP request is made either way; the
        retry decision stays with the caller. Any transport failure carries
        ``idempotency_key`` on the raised :class:`MT5TransportError`.
        """
        return self._request(operation, args, kwargs, idempotency_key=idempotency_key)

    def _request(
        self,
        operation: str,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        *,
        idempotency_key: str | None,
    ) -> AdapterReply:
        """Send one ``POST /call`` and map the reply, attaching the key."""
        if self._closed:
            raise MT5TransportError(
                operation,
                _ERR_TRANSPORT,
                "adapter is closed",
                idempotency_key=idempotency_key,
            )

        body = {
            "operation": operation,
            "args": [encode(arg) for arg in args],
            "kwargs": {key: encode(value) for key, value in kwargs.items()},
        }
        headers = {"Authorization": f"Bearer {self._token}"}
        if idempotency_key is not None:
            headers["Idempotency-Key"] = idempotency_key

        try:
            response = self._client.post("/call", json=body, headers=headers)
        except httpx.HTTPError as exc:
            raise MT5TransportError(
                operation,
                _ERR_TRANSPORT,
                str(exc),
                idempotency_key=idempotency_key,
            ) from exc

        if response.status_code >= 400:
            code, message = self._map_error_response(response)
            raise MT5TransportError(
                operation, code, message, idempotency_key=idempotency_key
            )

        try:
            envelope = response.json()
        except (ValueError, TypeError) as exc:
            raise MT5TransportError(
                operation,
                _ERR_PROTOCOL,
                f"non-JSON response body: {exc}",
                idempotency_key=idempotency_key,
            ) from exc

        error = envelope.get("error", {}) or {}
        error_code = int(error.get("code", 0))
        error_message = str(error.get("message", ""))

        # An HTTP 200 means the bridge executed the operation (the backend did
        # not raise).  MT5 failure sentinels (e.g. a rejected TradeResult) are
        # delivered in `data` and interpreted by the session — they are NOT
        # transport failures, so `failed` stays False here.  Backend exceptions
        # already surface as HTTP 500 above.
        value = envelope.get("value")
        return AdapterReply(
            data=decode(value),
            error=ErrorInfo(code=error_code, message=error_message),
            failed=False,
        )

    @staticmethod
    def _map_error_response(response: httpx.Response) -> tuple[int, str]:
        """Map an HTTP error response to a (code, message) pair.

        Bridge idempotency errors carry a string code
        (``idempotency_conflict`` etc.) which maps to the ``-3201x`` range;
        ``bridge_busy`` maps to the transport code. Everything else keeps
        the historical behaviour of surfacing the HTTP status as the code.
        """
        status = response.status_code
        try:
            body = response.json()
        except (ValueError, TypeError):
            return status, str(status)
        if not isinstance(body, dict):
            return status, str(status)
        error = body.get("error")
        if isinstance(error, dict):
            code_name = str(error.get("code", ""))
            message = str(error.get("message", status))
        elif isinstance(error, str):
            code_name = error
            message = error
        else:
            return status, str(status)
        return _BRIDGE_ERROR_CODES.get(code_name, status), message

    def close(self) -> None:
        """Close the underlying HTTP client. Idempotent."""
        if self._closed:
            return
        self._closed = True
        self._client.close()

    def __enter__(self) -> RemoteMT5Adapter:
        """Enter the runtime context; returns this adapter."""
        return self

    def __exit__(self, *_: object) -> None:
        """Exit the runtime context; closes the HTTP client."""
        self.close()
