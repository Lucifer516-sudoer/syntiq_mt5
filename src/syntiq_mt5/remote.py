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
_ERR_TRANSPORT = -32000  # connect refused / timeout / network
_ERR_PROTOCOL = -32001  # non-JSON / unexpected response body

_INSTALL_HINT = 'pip install "syntiq-mt5[remote]"'


class RemoteMT5Adapter:
    """An :class:`~syntiq_mt5.adapter.MT5Adapter` over HTTP/JSON to a bridge.

    Exactly one HTTP request is made per :meth:`call`; there are no automatic
    retries (not even on ``order_send``), so a timeout leaves the broker
    outcome unknown and the caller must reconcile via
    :meth:`SyntiqMT5.positions` / :meth:`SyntiqMT5.history_deals_get`.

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
        if self._closed:
            raise MT5TransportError(operation, _ERR_TRANSPORT, "adapter is closed")

        body = {
            "operation": operation,
            "args": [encode(arg) for arg in args],
            "kwargs": {key: encode(value) for key, value in kwargs.items()},
        }
        headers = {"Authorization": f"Bearer {self._token}"}

        try:
            response = self._client.post("/call", json=body, headers=headers)
        except httpx.HTTPError as exc:
            raise MT5TransportError(operation, _ERR_TRANSPORT, str(exc)) from exc

        if response.status_code >= 400:
            message = self._extract_message(response)
            raise MT5TransportError(operation, response.status_code, message)

        try:
            envelope = response.json()
        except (ValueError, TypeError) as exc:
            raise MT5TransportError(
                operation, _ERR_PROTOCOL, f"non-JSON response body: {exc}"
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
    def _extract_message(response: httpx.Response) -> str:
        """Best-effort extraction of a human message from an error response."""
        try:
            body = response.json()
            error = body.get("error", {}) if isinstance(body, dict) else {}
            return str(error.get("message", response.status_code))
        except (ValueError, TypeError, AttributeError):
            return str(response.status_code)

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
