"""Public exception and error-detail types for syntiq-mt5."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ErrorInfo:
    """Error state captured immediately after a native MT5 operation.

    Attributes:
        code: Numeric code reported by ``MetaTrader5.last_error()``.
        message: Human-readable description reported by the terminal package.

    """

    code: int
    message: str


class MT5Error(Exception):
    """Base class for failures exposed by the public session interface.

    Attributes:
        operation: Native MT5 operation that failed.
        code: Native or wrapper-specific failure code.
        message: Human-readable failure description.

    """

    def __init__(self, operation: str, code: int, message: str) -> None:
        """Initialize an operation-scoped MT5 failure."""
        self.operation = operation
        self.code = code
        self.message = message
        super().__init__(f"{operation} failed [{code}]: {message}")


class MT5PlatformError(MT5Error):
    """The official MetaTrader5 package is unavailable on this platform."""


class MT5CallError(MT5Error):
    """MT5 raised or returned the documented failure sentinel."""


class MT5PayloadError(MT5Error):
    """MT5 returned a payload that does not match its documented shape."""


class MT5StateError(MT5Error):
    """An operation is invalid for the current terminal lifecycle state."""


class MT5TransportError(MT5Error):
    """Transport/auth/timeout failure talking to the MT5 bridge.

    Raised by :class:`syntiq_mt5.remote.RemoteMT5Adapter` for network,
    authentication, and protocol failures. Genuine MT5-level failures
    (rejection sentinels) still surface as :class:`MT5CallError` through
    :meth:`syntiq_mt5.session.SyntiqMT5._call`.

    Attributes:
        operation: Native MT5 operation that failed.
        code: Native or wrapper-specific failure code.
        message: Human-readable failure description.
        idempotency_key: The caller-supplied idempotency key of the failed
            request, or ``None`` for unkeyed calls. Set on every transport,
            HTTP-status, and protocol failure of a keyed call so the caller
            can retry with the same key or reconcile the broker outcome.
    """

    def __init__(
        self,
        operation: str,
        code: int,
        message: str,
        *,
        idempotency_key: str | None = None,
    ) -> None:
        """Initialize a transport failure, optionally carrying its key."""
        super().__init__(operation, code, message)
        self.idempotency_key = idempotency_key
