"""Developer-facing MetaTrader 5 session.

The session is the package's deep module: it owns lifecycle, operation-specific
failure rules, UTC validation, raw payload conversion, and market-book cleanup.
"""

from __future__ import annotations

import math
from collections.abc import Iterator, Mapping
from contextlib import contextmanager, suppress
from datetime import UTC, datetime, timedelta
from threading import Lock
from typing import Any, TypeVar, cast
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from syntiq_mt5 import constants
from syntiq_mt5._internal.clock import (
    BrokerClock,
    FixedOffsetClock,
    ZoneClock,
    make_clock,
)
from syntiq_mt5._internal.idempotency import (
    idempotency_tag,
    tagged_comment,
    validate_idempotency_key,
)
from syntiq_mt5._internal.model import MT5Model
from syntiq_mt5._internal.native import DEFAULT_ADAPTER
from syntiq_mt5._internal.trading import (
    TradeRequestError,
    normalize_trade_request,
    validate_request_finiteness,
)
from syntiq_mt5.account.models import AccountInfo
from syntiq_mt5.adapter import AdapterReply, IdempotentAdapter, MT5Adapter
from syntiq_mt5.columnar import CandleColumns, TickColumns
from syntiq_mt5.connection.models import LoginCredential
from syntiq_mt5.enums import OrderFilling, OrderState, OrderType, TradeAction
from syntiq_mt5.errors import (
    ErrorInfo,
    MT5CallError,
    MT5Error,
    MT5PayloadError,
    MT5PlatformError,
    MT5StateError,
)
from syntiq_mt5.history.models import Deal, PositionCostSummary
from syntiq_mt5.market.candles import Candle
from syntiq_mt5.market_book.models import BookEntry
from syntiq_mt5.orders.models import (
    HistoricalOrder,
    Order,
    OrderOutcome,
    OrderReconciliation,
    TradeCheckResult,
    TradeRequest,
    TradeResult,
)
from syntiq_mt5.positions.models import Position
from syntiq_mt5.symbols.models import SymbolInfo, SymbolTick
from syntiq_mt5.terminal.models import TerminalInfo
from syntiq_mt5.ticks.models import Tick

ModelT = TypeVar("ModelT", bound=MT5Model)

_DEFAULT_DEVIATION = 20

# IPC-loss codes where an opt-in reconnect may transparently recover a read.
_IPC_LOSS_CODES = frozenset({-10004, -10005})

# Operations that must never be replayed: writes are non-idempotent, and
# lifecycle/auth calls would recurse into the reconnect path itself.
_NEVER_RETRY_OPS = frozenset({"initialize", "shutdown", "login", "order_send"})

_SYMBOL_NOT_FOUND = 4301
"""MT5 error code used when a symbol cannot be resolved."""

_REQUOTE_RETCODES = frozenset(
    {
        constants.TRADE_RETCODE_REQUOTE,
        constants.TRADE_RETCODE_PRICE_CHANGED,
        constants.TRADE_RETCODE_PRICE_OFF,
    }
)
"""Broker answers that become valid again with a fresh quote."""


def _default_chunk_days(timeframe: int) -> int:
    """Sensible default history-chunk width for ``copy_rates_chunked``.

    Keeps every request's payload modest while still making one round-trip per
    week or month of low-timeframe data.
    """
    if timeframe == constants.TIMEFRAME_M1:
        return 3
    if timeframe <= constants.TIMEFRAME_M15:
        return 14
    if timeframe <= constants.TIMEFRAME_H4:
        return 60
    return 365


# Broker server-clock fields normalised back to true UTC when a broker clock
# is configured. Each field is converted with the offset in effect at that
# timestamp. Zero means "unset" and is left untouched. ``SymbolTick`` is
# deliberately absent: it stays raw as the clock probe.
_BROKER_TIME_FIELDS: dict[type[MT5Model], tuple[str, ...]] = {
    Position: ("time", "time_update"),
    Order: ("time_setup", "time_done"),
    HistoricalOrder: ("time_setup", "time_done"),
    Deal: ("time",),
    Candle: ("time",),
    Tick: ("time",),
}

_BROKER_TIME_MS_FIELDS: dict[type[MT5Model], tuple[str, ...]] = {
    Position: ("time_msc", "time_update_msc"),
    Order: ("time_setup_msc", "time_done_msc"),
    HistoricalOrder: ("time_setup_msc", "time_done_msc"),
    Deal: ("time_msc",),
    Tick: ("time_msc",),
}


class SyntiqMT5:
    """A managed, typed session over the process-global MT5 terminal.

    Pass credentials to the constructor for the common one-step context-manager
    flow, or call :meth:`initialize` and :meth:`login` explicitly. Only one
    native session may be active in a process at a time.

    All terminal operations share one error contract. Inactive sessions raise
    :class:`MT5StateError`; unavailable native integration raises
    :class:`MT5PlatformError`; native failures raise :class:`MT5CallError`; and
    invalid native response shapes raise :class:`MT5PayloadError`. Invalid
    caller values such as naive datetimes or non-positive counts raise
    :class:`ValueError` before crossing the adapter seam.
    """

    _lease = Lock()

    def __init__(
        self,
        credentials: LoginCredential | None = None,
        *,
        adapter: MT5Adapter | None = None,
        server_offset: timedelta | None = None,
        server_timezone: str | ZoneInfo | None = None,
        auto_reconnect: bool = False,
        reconnect_attempts: int = 1,
    ) -> None:
        """Create a session without connecting until ``initialize`` or entry.

        Args:
            credentials: Optional credentials used when entering the context.
            adapter: Alternate transport, typically a deterministic test fake.
            server_offset: Optional broker server-clock offset from true UTC.
                MT5 stores bar/tick timestamps in the broker's server wall
                clock encoded as UTC (for example UTC+2 or UTC+3). Pass the
                offset so true-UTC inputs are shifted to server time before
                crossing the adapter seam, and so returned timestamps are
                normalised back to true UTC. ``None`` (the default) preserves
                the current pure-UTC behaviour exactly. A fixed offset cannot
                follow DST transitions; use ``server_timezone`` for those
                brokers, or call :meth:`refresh_server_offset` explicitly.
            server_timezone: Optional IANA time zone name (or ``ZoneInfo``)
                describing the broker server clock, for example
                ``"Europe/Athens"`` (UTC+2/+3 with DST). Each timestamp is
                converted with the offset in effect at that instant, so ranges
                crossing a DST transition stay correct. Mutually exclusive
                with ``server_offset``. On Windows the ``tzdata`` package
                provides the IANA database.
            auto_reconnect: When true, a read-only operation that fails with
                ``-10004`` (no IPC connection) or ``-10005`` (IPC timeout)
                reconnects and retries once instead of failing. Mutating
                operations (``order_send`` and every helper built on it) are
                never replayed. Defaults to ``False``.
            reconnect_attempts: Reconnect cycles attempted for a recoverable
                read failure when ``auto_reconnect`` is enabled. Must be
                non-negative.

        Raises:
            ValueError: If ``reconnect_attempts`` is negative, if both
                ``server_offset`` and ``server_timezone`` are supplied, or if
                ``server_timezone`` is not a known IANA time zone.

        """
        if reconnect_attempts < 0:
            raise ValueError("reconnect_attempts must be non-negative")
        self._credentials = credentials
        self._adapter = adapter or DEFAULT_ADAPTER
        self._active = False
        self._owns_lease = False
        self._clock: BrokerClock | None = make_clock(
            server_offset=server_offset, server_timezone=server_timezone
        )
        self._server_offset = (
            self._clock.offset if isinstance(self._clock, FixedOffsetClock) else None
        )
        self._server_timezone = (
            self._clock.zone if isinstance(self._clock, ZoneClock) else None
        )
        self._auto_reconnect = auto_reconnect
        self._reconnect_attempts = reconnect_attempts
        self._symbol_cache: dict[str, tuple[int, float]] = {}
        self._last_error = ErrorInfo(code=1, message="Success")

    def __enter__(self) -> SyntiqMT5:
        """Initialize the configured terminal and return this active session."""
        if self._active:
            raise MT5StateError(
                "context_enter",
                -10,
                "this MT5 session is already active and cannot be re-entered",
            )
        self.initialize(self._credentials)
        return self

    def __exit__(self, *_: object) -> None:
        """Shut down the terminal when leaving the managed context."""
        self.shutdown()

    @property
    def connected(self) -> bool:
        """Whether this object currently owns an initialized MT5 session."""
        return self._active

    @property
    def server_offset(self) -> timedelta | None:
        """The configured fixed broker offset, or ``None`` in zone/no-clock mode."""
        return self._server_offset

    @property
    def server_timezone(self) -> ZoneInfo | None:
        """The configured broker IANA zone, or ``None`` in fixed/no-clock mode."""
        return self._server_timezone

    def initialize(self, credentials: LoginCredential | None = None) -> None:
        """Initialize MT5, optionally authenticating in the same native call.

        Args:
            credentials: Optional terminal path and account credentials passed
                to the official ``initialize`` operation.

        Raises:
            MT5StateError: If another session owns the process-global terminal.
            MT5CallError: If native initialization fails.
            MT5PlatformError: If the official package is unavailable.

        The process lease is released automatically when initialization fails.
        Calling this method on an already active session is a no-op.
        """
        if self._active:
            return
        if not self._lease.acquire(blocking=False):
            raise MT5StateError(
                "initialize",
                -10,
                "another MT5 session already owns the process-global terminal",
            )
        self._owns_lease = True
        try:
            kwargs: dict[str, object] = {}
            args: tuple[object, ...] = ()
            if credentials is not None:
                kwargs = {
                    "login": credentials.login,
                    "password": credentials.password.get_secret_value(),
                    "server": credentials.server,
                    "timeout": credentials.timeout,
                    "portable": credentials.portable,
                }
                if credentials.path:
                    args = (credentials.path,)
            self._call_bool("initialize", *args, **kwargs)
            self._active = True
            self._credentials = credentials
        except Exception:
            self._release_lease()
            raise

    def login(self, credentials: LoginCredential) -> None:
        """Authenticate the initialized terminal with a trading account.

        Args:
            credentials: Account number, secret password, server, and timeout.

        Raises:
            MT5StateError: If this session has not been initialized.
            MT5CallError: If the terminal cannot authenticate the account.
        """
        self._require_active("login")
        self._call_bool(
            "login",
            login=credentials.login,
            password=credentials.password.get_secret_value(),
            server=credentials.server,
            timeout=credentials.timeout,
        )
        self._credentials = credentials
        self._symbol_cache.clear()

    def shutdown(self) -> None:
        """Close the terminal connection and release process ownership.

        Calling shutdown without an owned lease is a no-op. Local state and the
        process lease are released even when native shutdown raises an error.
        """
        if not self._owns_lease:
            return
        try:
            if self._active:
                self._call("shutdown")
        finally:
            self._active = False
            self._symbol_cache.clear()
            self._release_lease()

    def version(self) -> tuple[int, int, str]:
        """Return ``(terminal_version, build, release_date)``."""
        value = self._call_required("version")
        try:
            version, build, release_date = value
            return int(version), int(build), str(release_date)
        except (TypeError, ValueError) as exc:
            raise self._payload_error("version", exc) from exc

    def account_info(self) -> AccountInfo:
        """Return a snapshot of the currently authenticated trading account."""
        return self._model("account_info", AccountInfo)

    def terminal_info(self) -> TerminalInfo:
        """Return terminal configuration, connectivity, and permission state."""
        return self._model("terminal_info", TerminalInfo)

    def positions(self, symbol: str | None = None) -> tuple[Position, ...]:
        """Return open positions, optionally restricted to one symbol.

        An empty tuple is a successful result. Symbol precision is attached to
        every position so its pip-related convenience properties remain valid.
        """
        kwargs = {"symbol": symbol} if symbol is not None else {}
        rows = self._rows("positions_get", **kwargs)
        try:
            mappings = tuple(self._mapping(row) for row in rows)
            names = tuple(str(row["symbol"]) for row in mappings)
        except (KeyError, TypeError, ValueError) as exc:
            raise self._payload_error("positions_get", exc) from exc
        missing = {name for name in names if name not in self._symbol_cache}
        for name in missing:
            info = self.symbol_info(name)
            self._symbol_cache[name] = (info.digits, info.point)
        return tuple(
            self._parse_model(
                "positions_get",
                Position,
                {
                    **row,
                    "digits": self._symbol_cache[name][0],
                    "point": self._symbol_cache[name][1],
                },
            )
            for row, name in zip(mappings, names, strict=True)
        )

    def positions_total(self) -> int:
        """Return the number of currently open positions."""
        return self._integer("positions_total")

    def symbols_total(self) -> int:
        """Return the number of symbols known to the connected terminal."""
        return self._integer("symbols_total")

    def symbols_get(self, group: str | None = None) -> tuple[SymbolInfo, ...]:
        """Return symbol specifications, optionally filtered by an MT5 group mask.

        Args:
            group: Comma-separated masks applied from left to right. ``*`` is a
                wildcard and ``!`` excludes matches, for example
                ``"*USD*,!USDJPY"``.

        Returns:
            Matching specifications, or an empty tuple when nothing matches.
        """
        kwargs = {"group": group} if group is not None else {}
        return tuple(
            self._parse_model("symbols_get", SymbolInfo, row)
            for row in self._rows("symbols_get", **kwargs)
        )

    def symbol_select(self, symbol: str, enable: bool = True) -> None:
        """Add a symbol to Market Watch or remove it when ``enable`` is false."""
        self._call_bool("symbol_select", symbol, enable)

    def symbol_info(self, symbol: str) -> SymbolInfo:
        """Return the complete terminal specification for ``symbol``."""
        return self._model("symbol_info", SymbolInfo, symbol)

    def resolve_symbol(self, base: str, *, select: bool = True) -> str:
        """Resolve a base instrument name to the broker's exact symbol name.

        Brokers suffix instruments unpredictably (``EURUSD.ecn``,
        ``EURUSD.r``, ``EURUSDm``). This method preserves ``base`` exactly when
        the terminal already knows that name; otherwise it looks for a unique
        case-insensitive prefix match among the terminal's symbols.

        Args:
            base: Base instrument name, for example ``"EURUSD"``.
            select: Add the resolved symbol to Market Watch. Defaults to
                ``True``.

        Returns:
            The exact broker symbol name.

        Raises:
            MT5CallError: If no symbol matches, or more than one prefix match
                exists (ambiguous). Pass the broker's exact name in that case.
        """
        names = tuple(info.name for info in self.symbols_get())
        resolved = base if base in names else self._match_symbol(base, names)
        if select:
            self.symbol_select(resolved, True)
        return resolved

    @staticmethod
    def _match_symbol(base: str, names: tuple[str, ...]) -> str:
        """Return the unique case-insensitive match for ``base``."""
        lowered = base.lower()
        for name in names:
            if name.lower() == lowered:
                return name
        matches = sorted(name for name in names if name.lower().startswith(lowered))
        if not matches:
            raise MT5CallError(
                "resolve_symbol", _SYMBOL_NOT_FOUND, f"no symbol matches {base!r}"
            )
        if len(matches) > 1:
            raise MT5CallError(
                "resolve_symbol",
                _SYMBOL_NOT_FOUND,
                f"ambiguous symbol {base!r}; matches: {', '.join(matches)}",
            )
        return matches[0]

    def symbol_info_tick(self, symbol: str) -> SymbolTick:
        """Return the latest quote tick for ``symbol`` in raw broker time.

        The returned ``time`` / ``time_msc`` are the broker server wall clock
        encoded as UTC and are deliberately **not** normalised to true UTC,
        unlike every other timed model. This makes the tick the clock probe:
        :meth:`detect_server_offset` and :meth:`refresh_server_offset` derive
        the broker offset from it.
        """
        return self._model("symbol_info_tick", SymbolTick, symbol)

    def server_now(self) -> datetime:
        """Return the current broker server time as a timezone-aware UTC datetime.

        In fixed-offset mode this is ``datetime.now(UTC)`` shifted by
        :attr:`server_offset`; in zone mode it is the current wall clock in
        :attr:`server_timezone` labeled UTC. When no clock is configured it is
        exactly ``datetime.now(UTC)``. Use this to compare the broker's server
        wall clock against true UTC without introducing the 2-3 hour
        live-trading drift caused by treating server-encoded timestamps as
        true UTC.

        Returns:
            Current server time expressed as an aware UTC datetime.
        """
        now = datetime.now(UTC)
        clock = self._clock
        if clock is None:
            return now
        if isinstance(clock, FixedOffsetClock):
            return now + clock.offset
        return clock.server_now()

    @classmethod
    def detect_server_offset(
        cls, symbol: str, tick: SymbolTick | datetime | int | None = None
    ) -> timedelta | None:
        """Derive the broker server-clock offset from a tick timestamp.

        Compares the latest tick timestamp against ``datetime.now(UTC)`` and
        rounds the difference to the nearest whole-hour or half-hour increment
        (the standard broker offset grid), within a roughly ±5 minute
        tolerance. Returns ``None`` when no tick is supplied or the offset does
        not land on a clean increment.

        Args:
            symbol: Instrument name (accepted for signature compatibility; the
                offset is derived from the supplied tick, not a live query).
            tick: A :class:`SymbolTick`, aware datetime, or Unix-seconds int
                carrying the latest tick time in broker server clock. When
                ``None``, detection is not possible and ``None`` is returned.

        Returns:
            The detected offset as a :class:`timedelta`, or ``None`` when it
            cannot be determined.
        """
        if tick is None:
            return None
        if isinstance(tick, SymbolTick):
            tick_seconds: float = tick.time
        elif isinstance(tick, datetime):
            if tick.tzinfo is None or tick.utcoffset() is None:
                raise ValueError("datetime values must be timezone-aware")
            tick_seconds = tick.timestamp()
        elif isinstance(tick, int):
            tick_seconds = float(tick)
        else:
            raise TypeError(f"unsupported tick type: {type(tick)!r}")

        now_seconds = datetime.now(UTC).timestamp()
        diff = tick_seconds - now_seconds
        half_hour = 1800.0
        rounded = round(diff / half_hour) * half_hour
        if abs(diff - rounded) <= 300.0:  # ~±5 minute tolerance
            return timedelta(seconds=rounded)
        return None

    def refresh_server_offset(self, symbol: str) -> timedelta:
        """Re-detect the fixed broker offset from the latest tick and adopt it.

        Reads the raw :meth:`symbol_info_tick` for ``symbol`` (which must be a
        fresh tick: detection compares it against now), updates the session's
        fixed offset, and returns the new offset. There is no implicit refresh
        on reads or trades; call this explicitly from your scheduler when a
        fixed-offset broker changes its offset. Prefer ``server_timezone`` for
        brokers whose offset follows DST rules.

        Args:
            symbol: Instrument whose latest tick carries current broker time.

        Returns:
            The newly adopted fixed offset.

        Raises:
            MT5StateError: If the session is timezone-mode, has no fixed
                offset configured, or the offset cannot be detected from the
                latest tick. The previous offset is left unchanged.
        """
        if self._server_timezone is not None:
            raise MT5StateError(
                "refresh_server_offset",
                -10,
                "refresh_server_offset is unavailable with server_timezone "
                "configured: the zone clock follows DST transitions "
                "automatically",
            )
        if self._server_offset is None:
            raise MT5StateError(
                "refresh_server_offset",
                -10,
                "no fixed server_offset configured: pass server_offset or "
                "server_timezone to the constructor first",
            )
        detected = self.detect_server_offset(symbol, tick=self.symbol_info_tick(symbol))
        if detected is None:
            raise MT5StateError(
                "refresh_server_offset",
                -10,
                f"could not detect the broker offset from the latest "
                f"{symbol} tick; keeping the previous offset",
            )
        self._server_offset = detected
        self._clock = FixedOffsetClock(detected)
        return detected

    def candles(
        self,
        symbol: str,
        timeframe: int,
        count: int,
        *,
        include_current: bool = False,
    ) -> tuple[Candle, ...]:
        """Return recent candles chronologically.

        Args:
            symbol: Broker-defined instrument name.
            timeframe: One of the exported ``TIMEFRAME_*`` integer constants.
            count: Positive maximum number of candles.
            include_current: Include native position zero, which is still forming.

        Returns:
            Completed candles by default, or an empty tuple when none are loaded.

        Raises:
            ValueError: If ``count`` is not positive.
        """
        if count <= 0:
            raise ValueError("count must be greater than zero")
        start_pos = 0 if include_current else 1
        rows = self._rows("copy_rates_from_pos", symbol, timeframe, start_pos, count)
        return tuple(
            self._parse_model("copy_rates_from_pos", Candle, row) for row in rows
        )

    def copy_rates_from(
        self,
        symbol: str,
        timeframe: int,
        date_from: datetime,
        count: int,
    ) -> tuple[Candle, ...]:
        """Return up to ``count`` bars at or before an aware UTC instant.

        Args:
            symbol: Broker-defined instrument name.
            timeframe: One of the exported ``TIMEFRAME_*`` constants.
            date_from: Timezone-aware upper boundary in true UTC. It is
                normalized to UTC and then shifted to the broker server clock
                (see :meth:`server_offset` / :attr:`server_offset`) before the
                native call, so server-encoded timestamps line up with the
                requested instant.
            count: Positive maximum number of candles moving into history.

        Raises:
            ValueError: If the datetime is naive or ``count`` is not positive.
        """
        if count <= 0:
            raise ValueError("count must be greater than zero")
        rows = self._rows(
            "copy_rates_from", symbol, timeframe, self._server_utc(date_from), count
        )
        return tuple(self._parse_model("copy_rates_from", Candle, row) for row in rows)

    def copy_rates_range(
        self,
        symbol: str,
        timeframe: int,
        date_from: datetime,
        date_to: datetime,
    ) -> tuple[Candle, ...]:
        """Return candles whose open times fall in the inclusive UTC range.

        Both boundaries must be timezone-aware and ``date_from`` must not follow
        ``date_to``. They are normalized to UTC and then shifted to the broker
        server clock (see :attr:`server_offset`) before the native call. An
        empty tuple is a successful no-data response.
        """
        start, end = self._server_range(date_from, date_to)
        rows = self._rows("copy_rates_range", symbol, timeframe, start, end)
        return tuple(self._parse_model("copy_rates_range", Candle, row) for row in rows)

    def copy_rates_chunked(
        self,
        symbol: str,
        timeframe: int,
        date_from: datetime,
        date_to: datetime,
        *,
        chunk_days: int | None = None,
    ) -> tuple[Candle, ...]:
        """Return a long history range by fetching it in sequential chunks.

        Large single ``copy_rates_range`` requests can time out or memory-spike
        the terminal. This helper slices the range into ``chunk_days`` windows,
        tolerates empty weekend/holiday windows, deduplicates bars that appear
        on overlapping boundaries, and returns one sorted tuple.

        Args:
            symbol: Broker-defined instrument name.
            timeframe: One of the exported ``TIMEFRAME_*`` constants.
            date_from: Inclusive start of the range, timezone-aware UTC.
            date_to: Inclusive end of the range, timezone-aware UTC.
            chunk_days: Window width in days. ``None`` selects a sensible
                default: 3 for M1, 14 for M2-M15, 60 for M30-H4, 365 for D1+.

        Returns:
            Chronologically sorted, timestamp-deduplicated candles. Empty when
            the whole range has no data.

        Raises:
            ValueError: If a boundary is naive, ``date_from`` follows
                ``date_to``, or ``chunk_days`` is not positive.
        """
        start, end = self._range(date_from, date_to)
        days = _default_chunk_days(timeframe) if chunk_days is None else chunk_days
        if days <= 0:
            raise ValueError("chunk_days must be greater than zero")
        step = timedelta(days=days)
        cursor = start.replace(microsecond=0)
        limit = end.replace(microsecond=0)
        merged: dict[int, Candle] = {}
        while True:
            window_end = min(cursor + step, limit)
            for candle in self.copy_rates_range(symbol, timeframe, cursor, window_end):
                merged.setdefault(candle.time, candle)
            if window_end >= limit:
                break
            cursor = window_end
        return tuple(merged[stamp] for stamp in sorted(merged))

    def copy_ticks_from(
        self,
        symbol: str,
        date_from: datetime,
        count: int,
        flags: int,
    ) -> tuple[Tick, ...]:
        """Return up to ``count`` ticks beginning at an aware UTC instant.

        Args:
            symbol: Broker-defined instrument name.
            date_from: Timezone-aware lower boundary in true UTC. It is
                normalized to UTC and then shifted to the broker server clock
                (see :attr:`server_offset`) before the native call.
            count: Positive maximum number of ticks.
            flags: One of ``COPY_TICKS_ALL``, ``COPY_TICKS_INFO``, or
                ``COPY_TICKS_TRADE``.

        Raises:
            ValueError: If the datetime is naive or ``count`` is not positive.
        """
        if count <= 0:
            raise ValueError("count must be greater than zero")
        rows = self._rows(
            "copy_ticks_from", symbol, self._server_utc(date_from), count, flags
        )
        return tuple(self._parse_model("copy_ticks_from", Tick, row) for row in rows)

    def copy_ticks_range(
        self,
        symbol: str,
        date_from: datetime,
        date_to: datetime,
        flags: int,
    ) -> tuple[Tick, ...]:
        """Return ticks within the supplied timezone-aware date range.

        ``flags`` must be an exported ``COPY_TICKS_*`` value. Both boundaries
        are normalized to UTC and then shifted to the broker server clock (see
        :attr:`server_offset`) before the native call, and an empty tuple is a
        valid response.
        """
        start, end = self._server_range(date_from, date_to)
        rows = self._rows("copy_ticks_range", symbol, start, end, flags)
        return tuple(self._parse_model("copy_ticks_range", Tick, row) for row in rows)

    def candles_columnar(
        self,
        symbol: str,
        timeframe: int,
        count: int,
        *,
        include_current: bool = False,
    ) -> CandleColumns:
        """Return recent candles as contiguous columns instead of models.

        Same validation and broker-clock normalisation as :meth:`candles`,
        but the raw adapter payload is copied straight into columnar buffers:
        no per-row ``Candle`` models are built. Use this path for bulk
        history on memory-constrained hosts.

        Raises:
            ValueError: If ``count`` is not positive.
            MT5PayloadError: If the terminal payload is malformed.
        """
        if count <= 0:
            raise ValueError("count must be greater than zero")
        start_pos = 0 if include_current else 1
        return self._candle_columns(
            "copy_rates_from_pos", symbol, timeframe, start_pos, count
        )

    def copy_rates_from_columnar(
        self,
        symbol: str,
        timeframe: int,
        date_from: datetime,
        count: int,
    ) -> CandleColumns:
        """Return up to ``count`` bars as columns at or before a UTC instant.

        Boundary conversion and validation match :meth:`copy_rates_from`.

        Raises:
            ValueError: If the datetime is naive or ``count`` is not positive.
            MT5PayloadError: If the terminal payload is malformed.
        """
        if count <= 0:
            raise ValueError("count must be greater than zero")
        return self._candle_columns(
            "copy_rates_from",
            symbol,
            timeframe,
            self._server_utc(date_from),
            count,
        )

    def copy_rates_range_columnar(
        self,
        symbol: str,
        timeframe: int,
        date_from: datetime,
        date_to: datetime,
    ) -> CandleColumns:
        """Return candles in an inclusive UTC range as contiguous columns.

        Boundary conversion and validation match :meth:`copy_rates_range`.

        Raises:
            MT5PayloadError: If the terminal payload is malformed.
        """
        start, end = self._server_range(date_from, date_to)
        return self._candle_columns("copy_rates_range", symbol, timeframe, start, end)

    def copy_ticks_from_columnar(
        self,
        symbol: str,
        date_from: datetime,
        count: int,
        flags: int,
    ) -> TickColumns:
        """Return up to ``count`` ticks as columns from a UTC instant.

        Boundary conversion and validation match :meth:`copy_ticks_from`.

        Raises:
            ValueError: If the datetime is naive or ``count`` is not positive.
            MT5PayloadError: If the terminal payload is malformed.
        """
        if count <= 0:
            raise ValueError("count must be greater than zero")
        return self._tick_columns(
            "copy_ticks_from",
            symbol,
            self._server_utc(date_from),
            count,
            flags,
        )

    def copy_ticks_range_columnar(
        self,
        symbol: str,
        date_from: datetime,
        date_to: datetime,
        flags: int,
    ) -> TickColumns:
        """Return ticks within a UTC range as contiguous columns.

        Boundary conversion and validation match :meth:`copy_ticks_range`.

        Raises:
            MT5PayloadError: If the terminal payload is malformed.
        """
        start, end = self._server_range(date_from, date_to)
        return self._tick_columns("copy_ticks_range", symbol, start, end, flags)

    def _candle_columns(self, operation: str, *args: object) -> CandleColumns:
        data = self._call_required(operation, *args)
        clock = self._clock
        try:
            return CandleColumns._from_raw(
                data, to_utc=clock.to_utc if clock is not None else None
            )
        except (KeyError, OverflowError, TypeError, ValueError) as exc:
            raise self._payload_error(operation, exc) from exc

    def _tick_columns(self, operation: str, *args: object) -> TickColumns:
        data = self._call_required(operation, *args)
        clock = self._clock
        try:
            return TickColumns._from_raw(
                data,
                to_utc=clock.to_utc if clock is not None else None,
                to_utc_ms=clock.to_utc_ms if clock is not None else None,
            )
        except (KeyError, OverflowError, TypeError, ValueError) as exc:
            raise self._payload_error(operation, exc) from exc

    def market_book_add(self, symbol: str) -> None:
        """Subscribe the terminal to market-depth updates for ``symbol``."""
        self._call_bool("market_book_add", symbol)

    def market_book_get(self, symbol: str) -> tuple[BookEntry, ...]:
        """Return the current market-depth snapshot for a subscribed symbol."""
        return tuple(
            self._parse_model("market_book_get", BookEntry, row)
            for row in self._rows("market_book_get", symbol)
        )

    def market_book_release(self, symbol: str) -> None:
        """Release a previously acquired market-depth subscription."""
        self._call_bool("market_book_release", symbol)

    @contextmanager
    def market_book(self, symbol: str) -> Iterator[SyntiqMT5]:
        """Subscribe to market depth and always release it on context exit."""
        self.market_book_add(symbol)
        try:
            yield self
        finally:
            self.market_book_release(symbol)

    def orders_total(self) -> int:
        """Return the number of active pending orders."""
        return self._integer("orders_total")

    def orders_get(
        self,
        *,
        symbol: str | None = None,
        group: str | None = None,
        ticket: int | None = None,
    ) -> tuple[Order, ...]:
        """Return active orders selected by at most one supported filter.

        Args:
            symbol: Exact symbol filter.
            group: MT5 wildcard group mask.
            ticket: Exact order ticket.

        Raises:
            ValueError: If more than one filter is supplied.

        """
        selected = [("symbol", symbol), ("group", group), ("ticket", ticket)]
        supplied = [(name, value) for name, value in selected if value is not None]
        if len(supplied) > 1:
            raise ValueError("provide at most one of symbol, group, or ticket")
        kwargs = dict(supplied)
        return tuple(
            self._parse_model("orders_get", Order, row)
            for row in self._rows("orders_get", **kwargs)
        )

    def order_calc_margin(
        self,
        order_type: OrderType | int,
        symbol: str,
        volume: float,
        price: float,
    ) -> float:
        """Calculate required margin for a hypothetical BUY or SELL order.

        ``volume`` is expressed in trading lots, ``price`` in symbol price
        units, and the returned amount in account currency.
        """
        return self._number("order_calc_margin", int(order_type), symbol, volume, price)

    def order_calc_profit(
        self,
        order_type: OrderType | int,
        symbol: str,
        volume: float,
        price_open: float,
        price_close: float,
    ) -> float:
        """Calculate hypothetical profit in account currency between two prices.

        ``volume`` is expressed in trading lots. ``order_type`` describes BUY or
        SELL direction rather than a ``TradeAction``.
        """
        return self._number(
            "order_calc_profit",
            int(order_type),
            symbol,
            volume,
            price_open,
            price_close,
        )

    def order_check(self, request: TradeRequest) -> TradeCheckResult:
        """Validate a request and return projected account impact without sending.

        Runs the finiteness pre-flight guard on the request fields before
        crossing the adapter seam; no ``symbol_info`` call is made here.
        """
        validate_request_finiteness(request)
        return self._model("order_check", TradeCheckResult, request.to_native())

    @staticmethod
    def _validated_key(key: str) -> str:
        """Validate an idempotency key, raising ``TradeRequestError``."""
        try:
            return validate_idempotency_key(key)
        except ValueError as exc:
            raise TradeRequestError(str(exc)) from exc

    @staticmethod
    def _keyed_comment(comment: str, key: str) -> str:
        """Prefix the deterministic tag onto ``comment`` (never truncate it)."""
        try:
            return tagged_comment(comment, key)
        except ValueError as exc:
            raise TradeRequestError(str(exc)) from exc

    @staticmethod
    def _reject_keyed_requotes(idempotency_key: str | None, retries: int) -> None:
        """Reject keyed sends combined with requote resends.

        A requote resend carries a fresh price/payload, so the same key would
        either conflict at the bridge or replay the first requote. Keyed
        callers handle requotes manually with a fresh key after reconciling.
        """
        if idempotency_key is not None and retries > 0:
            raise TradeRequestError(
                "idempotency_key cannot be combined with max_requote_retries > 0; "
                "send once with a key, then reconcile or retry with a fresh key"
            )

    def order_send(
        self, request: TradeRequest, *, idempotency_key: str | None = None
    ) -> TradeResult:
        """Submit a trade request and return the broker's complete response.

        A returned response can represent rejection or partial execution. Inspect
        ``retcode`` and ``is_successful``; transport failures raise ``MT5Error``.

        Runs the finiteness pre-flight guard on the request fields before
        crossing the adapter seam; no ``symbol_info`` call is made here.

        Args:
            request: Trade request to submit.
            idempotency_key: Optional caller key. When supplied, a
                deterministic tag derived from the key is prefixed onto the
                MT5 comment (validated against the 31-character/byte limit
                before any adapter call) and, for adapters implementing
                :class:`IdempotentAdapter`, forwarded to the bridge so a
                same-key retry cannot execute twice. Transport failures
                carry the key on ``MT5TransportError.idempotency_key``;
                recover the broker outcome with :meth:`reconcile_order`.
        """
        if idempotency_key is not None:
            keyed = request.model_copy(
                update={
                    "comment": self._keyed_comment(request.comment, idempotency_key)
                }
            )
        else:
            keyed = request
        validate_request_finiteness(keyed)
        if idempotency_key is None:
            return self._model("order_send", TradeResult, keyed.to_native())
        return self._model(
            "order_send",
            TradeResult,
            keyed.to_native(),
            idempotency_key=idempotency_key,
        )

    def _market_deal(
        self,
        order_type: OrderType,
        symbol: str,
        volume: float,
        *,
        sl: float | None = None,
        tp: float | None = None,
        magic: int = 0,
        comment: str = "",
        deviation: int = _DEFAULT_DEVIATION,
        filling: OrderFilling | None = None,
        idempotency_key: str | None = None,
        max_requote_retries: int = 0,
    ) -> TradeResult:
        """Execute a market BUY or SELL and return :class:`TradeResult`.

        The execution price is taken from ``symbol_info_tick`` (ask for BUY,
        bid for SELL). ``sl``/``tp`` of ``None`` are wired as ``0.0`` (unset);
        any non-None stop level must be a positive finite number.

        When ``max_requote_retries`` is positive, a broker requote/price-changed
        answer re-fetches the tick and resends, at most that many times. Any
        other retcode — including timeouts and connection loss — is returned
        after a single send. ``idempotency_key`` cannot be combined with
        positive requote retries (each resend is a different payload).
        """
        if max_requote_retries < 0:
            raise ValueError("max_requote_retries must be non-negative")
        self._reject_keyed_requotes(idempotency_key, max_requote_retries)
        info = self.symbol_info(symbol)
        stop_loss = self._positive_stop(sl)
        take_profit = self._positive_stop(tp)
        attempt = 0
        while True:
            tick = self.symbol_info_tick(symbol)
            price = tick.ask if order_type == OrderType.BUY else tick.bid
            request = TradeRequest(
                action=TradeAction.DEAL,
                magic=magic,
                symbol=symbol,
                volume=volume,
                price=price,
                sl=stop_loss,
                tp=take_profit,
                deviation=deviation,
                type=order_type,
                type_filling=filling if filling is not None else OrderFilling.FOK,
                comment=comment,
            )
            normalized = normalize_trade_request(request, info, filling=filling)
            result = self.order_send(normalized, idempotency_key=idempotency_key)
            if (
                attempt >= max_requote_retries
                or result.retcode not in _REQUOTE_RETCODES
            ):
                return result
            attempt += 1

    @staticmethod
    def _positive_stop(value: float | None) -> float:
        """Validate an optional stop level, mapping ``None`` to ``0.0``."""
        if value is None:
            return 0.0
        if not math.isfinite(value) or value <= 0:
            raise TradeRequestError(
                f"stop level must be a positive finite number, got {value!r}"
            )
        return value

    def buy(
        self,
        symbol: str,
        volume: float,
        *,
        sl: float | None = None,
        tp: float | None = None,
        magic: int = 0,
        comment: str = "",
        deviation: int = _DEFAULT_DEVIATION,
        filling: OrderFilling | None = None,
        idempotency_key: str | None = None,
        max_requote_retries: int = 0,
    ) -> TradeResult:
        """Place a market BUY and return :class:`TradeResult`.

        Uses the current ask price from ``symbol_info_tick``, symbol-aware
        volume/price validation, and auto-resolved filling when none is forced.
        ``max_requote_retries`` (default ``0``) opts into bounded resends on
        requote/price-changed answers, each with a freshly fetched ask.
        ``idempotency_key`` (opt-in, see :meth:`order_send`) cannot be
        combined with positive requote retries.
        """
        return self._market_deal(
            OrderType.BUY,
            symbol,
            volume,
            sl=sl,
            tp=tp,
            magic=magic,
            comment=comment,
            deviation=deviation,
            filling=filling,
            idempotency_key=idempotency_key,
            max_requote_retries=max_requote_retries,
        )

    def sell(
        self,
        symbol: str,
        volume: float,
        *,
        sl: float | None = None,
        tp: float | None = None,
        magic: int = 0,
        comment: str = "",
        deviation: int = _DEFAULT_DEVIATION,
        filling: OrderFilling | None = None,
        idempotency_key: str | None = None,
        max_requote_retries: int = 0,
    ) -> TradeResult:
        """Place a market SELL and return :class:`TradeResult`.

        Uses the current bid price from ``symbol_info_tick``, symbol-aware
        volume/price validation, and auto-resolved filling when none is forced.
        ``max_requote_retries`` (default ``0``) opts into bounded resends on
        requote/price-changed answers, each with a freshly fetched bid.
        ``idempotency_key`` (opt-in, see :meth:`order_send`) cannot be
        combined with positive requote retries.
        """
        return self._market_deal(
            OrderType.SELL,
            symbol,
            volume,
            sl=sl,
            tp=tp,
            magic=magic,
            comment=comment,
            deviation=deviation,
            filling=filling,
            idempotency_key=idempotency_key,
            max_requote_retries=max_requote_retries,
        )

    def close_position(
        self,
        ticket: int,
        *,
        deviation: int = _DEFAULT_DEVIATION,
        comment: str = "",
        idempotency_key: str | None = None,
        max_requote_retries: int = 0,
    ) -> TradeResult:
        """Close an open position by ticket and return :class:`TradeResult`.

        Sends an opposing market deal for the full position volume at the
        current market price (bid to close a buy, ask to close a sell).
        ``max_requote_retries`` (default ``0``) opts into bounded resends on
        requote/price-changed answers, each with a freshly fetched quote.
        ``idempotency_key`` (opt-in, see :meth:`order_send`) cannot be
        combined with positive requote retries.
        Raises :class:`ValueError` when no open position matches ``ticket``.
        """
        if max_requote_retries < 0:
            raise ValueError("max_requote_retries must be non-negative")
        self._reject_keyed_requotes(idempotency_key, max_requote_retries)
        position = self._position_by_ticket(ticket)
        info = self.symbol_info(position.symbol)
        close_type = OrderType.SELL if position.is_buy else OrderType.BUY
        attempt = 0
        while True:
            tick = self.symbol_info_tick(position.symbol)
            price = tick.bid if position.is_buy else tick.ask
            request = TradeRequest(
                action=TradeAction.DEAL,
                magic=position.magic,
                symbol=position.symbol,
                volume=position.volume,
                price=price,
                sl=0.0,
                tp=0.0,
                deviation=deviation,
                type=close_type,
                type_filling=OrderFilling.FOK,
                position=ticket,
                comment=comment,
            )
            normalized = normalize_trade_request(request, info)
            result = self.order_send(normalized, idempotency_key=idempotency_key)
            if (
                attempt >= max_requote_retries
                or result.retcode not in _REQUOTE_RETCODES
            ):
                return result
            attempt += 1

    def close_all(
        self,
        *,
        magic: int,
        deviation: int = _DEFAULT_DEVIATION,
        comment: str = "",
        idempotency_key: str | None = None,
    ) -> tuple[TradeResult, ...]:
        """Close every open position whose ``magic`` matches.

        ``magic`` is required and keyword-only so bots cannot accidentally
        close manual trades (which use ``magic == 0``) unless explicitly
        intended. Returns an empty tuple when no position matches.

        With ``idempotency_key``, each position is closed under the derived
        key ``f"{key}:{ticket}"`` (one base key cannot cover several distinct
        orders). Partial-timeout recovery: if a close times out, the raised
        ``MT5TransportError.idempotency_key`` names the failed ticket's
        derived key — reconcile that ticket with :meth:`reconcile_order`,
        then call ``close_all`` again with a *fresh* base key; positions
        already closed are skipped because the open set is recomputed.
        """
        if idempotency_key is not None:
            self._validated_key(idempotency_key)
        results: list[TradeResult] = []
        for position in self.positions():
            if position.magic == magic:
                derived = (
                    f"{idempotency_key}:{position.ticket}"
                    if idempotency_key is not None
                    else None
                )
                results.append(
                    self.close_position(
                        position.ticket,
                        deviation=deviation,
                        comment=comment,
                        idempotency_key=derived,
                    )
                )
        return tuple(results)

    def reconcile_order(
        self,
        idempotency_key: str,
        *,
        magic: int | None = None,
        symbol: str | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> OrderReconciliation:
        """Reconcile a keyed order's broker outcome after an unknown result.

        Intended for recovering from ``MT5TransportError`` (or any lost
        response) on a keyed :meth:`order_send`: the deterministic comment
        tag is looked up across historical orders/deals in the window, plus
        currently active orders and open positions. This helper is scoped to
        market orders (an immediate fill, rejection, or still-resting
        pending order); it never consults the bridge replay cache.

        The default window is ``now - 1h`` to ``now + 5min`` (the forward
        buffer tolerates VPS clock skew); pass ``since`` as the submit time
        for older retries. Matching is by tag in the comment, narrowed by
        ``magic``/exact ``symbol`` when supplied. With no tag match but
        ``magic``/``symbol`` supplied, a *unique* magic/symbol row may be
        used as fallback evidence; several fallback rows stay ``UNKNOWN``.

        Outcomes are strict: ``FILLED`` needs fill evidence (filled order,
        deal, or the open position; a partial fill still counts, with
        ``filled_volume`` reporting the amount); ``NOT_FILLED`` needs a
        matching order in a terminal non-filled state (canceled, rejected,
        or expired) and no fills; everything else — no rows, a still-resting
        pending order (named in ``reason``), or ambiguous/mixed evidence —
        is ``UNKNOWN``. Query errors propagate rather than masquerading as
        an outcome. For SLTP/modify sends the filled historical order is
        the success signal; without one the result is ``UNKNOWN``.

        Args:
            idempotency_key: The exact key used for the original send.
            magic: Optional magic filter applied to every matched row.
            symbol: Optional exact symbol filter.
            since: Inclusive window start (aware datetime).
            until: Inclusive window end (aware datetime).

        Raises:
            TradeRequestError: If the key is invalid.
            ValueError: If a bound is naive or the window is inverted.
        """
        key = self._validated_key(idempotency_key)
        tag = idempotency_tag(key)
        now = datetime.now(UTC)
        checked_from = (
            self._utc(since) if since is not None else now - timedelta(hours=1)
        )
        checked_to = (
            self._utc(until) if until is not None else now + timedelta(minutes=5)
        )
        if checked_from > checked_to:
            raise ValueError("since must be before or equal to until")
        start_ts = int(checked_from.timestamp())
        end_ts = int(checked_to.timestamp())

        def in_window(epoch: int) -> bool:
            return start_ts <= epoch <= end_ts

        def passes(row_magic: int, row_symbol: str) -> bool:
            if magic is not None and row_magic != magic:
                return False
            return symbol is None or row_symbol == symbol

        historical = self.history_orders_get(date_from=checked_from, date_to=checked_to)
        deals = self.history_deals_get(date_from=checked_from, date_to=checked_to)
        active = self.orders_get()
        open_positions = self.positions()

        def collect(
            by_tag: bool,
        ) -> tuple[
            tuple[HistoricalOrder, ...],
            tuple[Order, ...],
            tuple[Deal, ...],
            tuple[Position, ...],
        ]:
            def keep(comment: str, row_magic: int, row_symbol: str) -> bool:
                if by_tag and tag not in comment:
                    return False
                return passes(row_magic, row_symbol)

            return (
                tuple(
                    row
                    for row in historical
                    if keep(row.comment, row.magic, row.symbol)
                ),
                tuple(
                    row
                    for row in active
                    if in_window(row.time_setup)
                    and keep(row.comment, row.magic, row.symbol)
                ),
                tuple(row for row in deals if keep(row.comment, row.magic, row.symbol)),
                tuple(
                    row
                    for row in open_positions
                    if in_window(row.time) and keep(row.comment, row.magic, row.symbol)
                ),
            )

        matched_hist, matched_active, matched_deals, matched_positions = collect(True)
        ambiguous_fallback = False
        if not (
            matched_hist or matched_active or matched_deals or matched_positions
        ) and (magic is not None or symbol is not None):
            fb_hist, fb_active, fb_deals, fb_positions = collect(False)
            fallback_total = (
                len(fb_hist) + len(fb_active) + len(fb_deals) + len(fb_positions)
            )
            if fallback_total == 1:
                matched_hist, matched_active = fb_hist, fb_active
                matched_deals, matched_positions = fb_deals, fb_positions
            elif fallback_total > 1:
                matched_hist, matched_active = fb_hist, fb_active
                matched_deals, matched_positions = fb_deals, fb_positions
                ambiguous_fallback = True

        filled_orders = tuple(
            row for row in matched_hist if row.state == OrderState.FILLED
        )
        terminal_orders = tuple(
            row
            for row in matched_hist
            if row.state
            in (OrderState.CANCELED, OrderState.REJECTED, OrderState.EXPIRED)
        )
        filled_deals = tuple(row for row in matched_deals if row.volume > 0)
        if matched_deals:
            filled_volume = sum(row.volume for row in matched_deals)
        elif filled_orders:
            filled_volume = sum(
                max(0.0, row.volume_initial - row.volume_current)
                for row in filled_orders
            )
        elif len(matched_positions) == 1:
            filled_volume = matched_positions[0].volume
        else:
            filled_volume = 0.0

        if ambiguous_fallback:
            outcome = OrderOutcome.UNKNOWN
            reason = "multiple fallback matches for magic/symbol; outcome is ambiguous"
        elif filled_deals:
            outcome = OrderOutcome.FILLED
            reason = "matching deal(s) filled in the checked window"
        elif filled_orders and terminal_orders:
            outcome = OrderOutcome.UNKNOWN
            reason = "mixed fill and terminal-reject evidence for the same tag"
        elif filled_orders:
            outcome = OrderOutcome.FILLED
            reason = "matching historical order is FILLED"
        elif terminal_orders and not matched_positions:
            outcome = OrderOutcome.NOT_FILLED
            reason = "matching order reached a terminal non-filled state"
        elif terminal_orders:
            outcome = OrderOutcome.UNKNOWN
            reason = "terminal non-filled order but a matching position is open"
        elif len(matched_positions) == 1:
            outcome = OrderOutcome.FILLED
            reason = "matching position is open"
        elif matched_active:
            pending = matched_active[0]
            outcome = OrderOutcome.UNKNOWN
            reason = (
                f"matching order {pending.ticket} is still resting "
                f"({pending.state.name}); not yet filled or rejected"
            )
        elif len(matched_positions) > 1:
            outcome = OrderOutcome.UNKNOWN
            reason = "multiple matching open positions; outcome is ambiguous"
        elif matched_hist or matched_deals:
            outcome = OrderOutcome.UNKNOWN
            reason = "matching rows exist but carry no conclusive outcome"
        else:
            outcome = OrderOutcome.UNKNOWN
            reason = "no matching orders, deals, or positions in the checked window"

        return OrderReconciliation(
            outcome=outcome,
            idempotency_key=key,
            tag=tag,
            reason=reason,
            historical_orders=matched_hist,
            active_orders=matched_active,
            deals=matched_deals,
            position=matched_positions[0] if len(matched_positions) == 1 else None,
            filled_volume=filled_volume,
            checked_from=checked_from,
            checked_to=checked_to,
        )

    def _position_by_ticket(self, ticket: int) -> Position:
        for position in self.positions():
            if position.ticket == ticket:
                return position
        raise ValueError(f"position {ticket} not found")

    def history_orders_get(
        self,
        *,
        date_from: datetime | None = None,
        date_to: datetime | None = None,
        group: str | None = None,
        ticket: int | None = None,
        position: int | None = None,
    ) -> tuple[HistoricalOrder, ...]:
        """Return historical orders by date range, order ticket, or position.

        ``group`` is valid only with a complete date range. Exactly one query
        strategy must be supplied.
        """
        args, kwargs = self._history_query(date_from, date_to, group, ticket, position)
        rows = self._rows("history_orders_get", *args, **kwargs)
        return tuple(
            self._parse_model("history_orders_get", HistoricalOrder, row)
            for row in rows
        )

    def history_deals_get(
        self,
        *,
        date_from: datetime | None = None,
        date_to: datetime | None = None,
        group: str | None = None,
        ticket: int | None = None,
        position: int | None = None,
    ) -> tuple[Deal, ...]:
        """Return historical deals by date range, order ticket, or position.

        Exactly one complete date range, ticket, or position strategy is
        required. ``group`` is accepted only with a date range.
        """
        args, kwargs = self._history_query(date_from, date_to, group, ticket, position)
        rows = self._rows("history_deals_get", *args, **kwargs)
        return tuple(self._parse_model("history_deals_get", Deal, row) for row in rows)

    def position_cost_summary(
        self,
        position_id: int,
        *,
        date_from: datetime,
        date_to: datetime,
    ) -> PositionCostSummary:
        """Aggregate realised costs for one position over a date range.

        Fetches deals in the inclusive UTC window, keeps those whose
        ``position_id`` matches, and sums profit, commission, swap, and fee.
        Entry and exit deals are therefore reported together, which is what
        turns a round-trip into a true net cost.

        Args:
            position_id: Position identifier to summarise.
            date_from: Inclusive window start, timezone-aware.
            date_to: Inclusive window end, timezone-aware.

        Returns:
            A frozen :class:`PositionCostSummary`; all amounts are zero when
            the window contains no deals for ``position_id``.

        Raises:
            ValueError: If a boundary is naive or ``date_from`` follows
                ``date_to``.
        """
        deals = self.history_deals_get(date_from=date_from, date_to=date_to)
        matched = tuple(deal for deal in deals if deal.position_id == position_id)
        gross_profit = math.fsum(deal.profit for deal in matched)
        commission = math.fsum(deal.commission for deal in matched)
        swap = math.fsum(deal.swap for deal in matched)
        fee = math.fsum(deal.fee for deal in matched)
        return PositionCostSummary(
            position_id=position_id,
            gross_profit=gross_profit,
            commission=commission,
            swap=swap,
            fee=fee,
            net_profit=gross_profit + commission + swap + fee,
            deal_count=len(matched),
        )

    def history_orders_total(self, date_from: datetime, date_to: datetime) -> int:
        """Return historical-order count for an inclusive UTC date range."""
        start, end = self._range(date_from, date_to)
        return self._integer("history_orders_total", start, end)

    def history_deals_total(self, date_from: datetime, date_to: datetime) -> int:
        """Return historical-deal count for an inclusive UTC date range."""
        start, end = self._range(date_from, date_to)
        return self._integer("history_deals_total", start, end)

    def _dispatch(
        self,
        operation: str,
        *args: object,
        idempotency_key: str | None = None,
        **kwargs: object,
    ) -> AdapterReply:
        """Call the adapter, using the idempotent path when keyed+supported."""
        adapter = self._adapter
        if idempotency_key is not None and isinstance(adapter, IdempotentAdapter):
            return adapter.call_idempotent(operation, idempotency_key, *args, **kwargs)
        return adapter.call(operation, *args, **kwargs)

    def _call(
        self,
        operation: str,
        *args: object,
        **kwargs: object,
    ) -> Any:
        # ``idempotency_key`` arrives inside kwargs from _model/_call_required;
        # pop it so it is never forwarded to the MT5 operation itself.
        key_obj = kwargs.pop("idempotency_key", None)
        idempotency_key = key_obj if isinstance(key_obj, str) else None
        if operation not in {"initialize", "shutdown"}:
            self._require_active(operation)
        raw = self._dispatch(
            operation, *args, idempotency_key=idempotency_key, **kwargs
        )
        self._last_error = raw.error
        if not raw.failed:
            return raw.data
        error = self._adapter_error(operation, raw)
        if self._can_reconnect(operation, raw):
            return self._retry_after_reconnect(
                operation, args, kwargs, error, idempotency_key=idempotency_key
            )
        raise error

    @staticmethod
    def _adapter_error(operation: str, raw: AdapterReply) -> MT5Error:
        error_type = MT5PlatformError if raw.platform_unavailable else MT5CallError
        return error_type(operation, raw.error.code, raw.error.message)

    def _can_reconnect(self, operation: str, raw: AdapterReply) -> bool:
        """Whether an IPC-loss failure on ``operation`` may be recovered."""
        return (
            self._auto_reconnect
            and not raw.platform_unavailable
            and raw.error.code in _IPC_LOSS_CODES
            and operation not in _NEVER_RETRY_OPS
        )

    def _retry_after_reconnect(
        self,
        operation: str,
        args: tuple[object, ...],
        kwargs: dict[str, object],
        error: MT5Error,
        *,
        idempotency_key: str | None = None,
    ) -> Any:
        """Reconnect, then replay a read-only operation.

        Mutating operations never reach this method: :data:`_NEVER_RETRY_OPS`
        keeps ``order_send`` at-most-once so a lost IPC connection cannot
        double-fill a position. Callers reconcile writes explicitly.
        """
        attempts = max(1, self._reconnect_attempts)
        for _ in range(attempts):
            self._reconnect()
            raw = self._dispatch(
                operation, *args, idempotency_key=idempotency_key, **kwargs
            )
            self._last_error = raw.error
            if not raw.failed:
                return raw.data
            error = self._adapter_error(operation, raw)
            if raw.platform_unavailable or raw.error.code not in _IPC_LOSS_CODES:
                break
        raise error

    def _reconnect(self) -> None:
        """Tear down and re-establish the process-global terminal session."""
        credentials = self._credentials
        # Shutdown is best-effort: the connection is already broken.
        with suppress(MT5Error):
            self.shutdown()
        self.initialize()
        if credentials is not None:
            self.login(credentials)

    def _call_required(self, operation: str, *args: object, **kwargs: object) -> Any:
        value = self._call(operation, *args, **kwargs)
        if value is None:
            self._raise_call_error(operation)
        return value

    def _call_bool(self, operation: str, *args: object, **kwargs: object) -> None:
        if self._call(operation, *args, **kwargs) is not True:
            self._raise_call_error(operation)

    def _raise_call_error(self, operation: str) -> None:
        raise MT5CallError(operation, self._last_error.code, self._last_error.message)

    def _rows(self, operation: str, *args: object, **kwargs: object) -> tuple[Any, ...]:
        value = self._call_required(operation, *args, **kwargs)
        try:
            return tuple(value)
        except TypeError as exc:
            raise self._payload_error(operation, exc) from exc

    def _model(
        self,
        operation: str,
        model: type[ModelT],
        *args: object,
        **kwargs: object,
    ) -> ModelT:
        value = self._call_required(operation, *args, **kwargs)
        return self._parse_model(operation, model, value)

    def _parse_model(
        self, operation: str, model: type[ModelT], value: object
    ) -> ModelT:
        try:
            parsed = model.model_validate(self._mapping(value))
        except (TypeError, ValueError, ValidationError) as exc:
            raise self._payload_error(operation, exc) from exc
        return self._true_utc(parsed)

    def _true_utc(self, model: ModelT) -> ModelT:
        """Normalise broker server-clock timestamps on a model to true UTC.

        MT5 reports timestamps in the broker's server wall clock encoded as
        UTC. The broker clock converts each field with the offset in effect
        at that timestamp (a fixed offset, or the IANA offset for zone mode),
        so ``datetime.now(UTC) - position.time`` measures real elapsed time
        instead of drifting by the broker offset. With no clock the model is
        returned unchanged, preserving the pure-UTC contract. ``SymbolTick``
        has no broker-time fields and always passes through raw.
        """
        clock = self._clock
        if clock is None:
            return model
        updates: dict[str, object] = {}
        for field in _BROKER_TIME_FIELDS.get(type(model), ()):
            value = getattr(model, field, 0)
            if value:
                converted = clock.to_utc(int(value))
                if converted != int(value):
                    updates[field] = converted
        for field in _BROKER_TIME_MS_FIELDS.get(type(model), ()):
            value = getattr(model, field, 0)
            if value:
                converted = clock.to_utc_ms(int(value))
                if converted != int(value):
                    updates[field] = converted
        if not updates:
            return model
        return model.model_copy(update=updates)

    def _integer(self, operation: str, *args: object) -> int:
        value = self._call_required(operation, *args)
        try:
            return int(value)
        except (TypeError, ValueError) as exc:
            raise self._payload_error(operation, exc) from exc

    def _number(self, operation: str, *args: object) -> float:
        value = self._call_required(operation, *args)
        try:
            return float(value)
        except (TypeError, ValueError) as exc:
            raise self._payload_error(operation, exc) from exc

    @staticmethod
    def _mapping(value: object) -> Mapping[str, object]:
        if isinstance(value, Mapping):
            mapping = cast(Mapping[str, object], value)
        elif hasattr(value, "_asdict"):
            mapping = cast(Mapping[str, object], value._asdict())
        elif hasattr(value, "__dict__"):
            mapping = cast(Mapping[str, object], vars(value))
        else:
            dtype = getattr(value, "dtype", None)
            names = getattr(dtype, "names", None)
            if not names:
                raise TypeError(
                    f"expected a record-like payload, got {type(value).__name__}"
                )
            record = cast(Any, value)
            mapping = {
                name: record[name].item()
                if hasattr(record[name], "item")
                else record[name]
                for name in names
            }
        return {name: SyntiqMT5._normalize(field) for name, field in mapping.items()}

    @staticmethod
    def _normalize(value: object) -> object:
        if hasattr(value, "_asdict"):
            mapping = cast(Mapping[str, object], value._asdict())
            return {
                name: SyntiqMT5._normalize(field) for name, field in mapping.items()
            }
        return value

    @staticmethod
    def _utc(value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("datetime values must be timezone-aware")
        return value.astimezone(UTC)

    @classmethod
    def _range(cls, start: datetime, end: datetime) -> tuple[datetime, datetime]:
        normalized = cls._utc(start), cls._utc(end)
        if normalized[0] > normalized[1]:
            raise ValueError("date_from must be before or equal to date_to")
        return normalized

    def _server_utc(self, value: datetime) -> datetime:
        """Normalize an aware datetime to UTC, then shift to broker server time.

        Applies :meth:`_utc` (which rejects naive datetimes) first, then
        converts through the broker clock at that instant: adding the fixed
        :attr:`server_offset`, or the IANA offset in effect at the instant in
        zone mode. With no clock this is identical to :meth:`_utc`.

        Args:
            value: Timezone-aware datetime in true UTC.

        Returns:
            The server-clock equivalent as an aware UTC datetime.

        Raises:
            ValueError: If ``value`` is naive.
        """
        utc = self._utc(value)
        clock = self._clock
        if clock is None:
            return utc
        return clock.to_server_datetime(utc)

    def _server_range(
        self, start: datetime, end: datetime
    ) -> tuple[datetime, datetime]:
        """Like :meth:`_range`, but normalizes both boundaries to server time."""
        normalized = self._server_utc(start), self._server_utc(end)
        if normalized[0] > normalized[1]:
            raise ValueError("date_from must be before or equal to date_to")
        return normalized

    def _history_query(
        self,
        date_from: datetime | None,
        date_to: datetime | None,
        group: str | None,
        ticket: int | None,
        position: int | None,
    ) -> tuple[tuple[object, ...], dict[str, object]]:
        has_range = date_from is not None or date_to is not None
        selectors = int(has_range) + int(ticket is not None) + int(position is not None)
        if selectors != 1:
            raise ValueError(
                "provide exactly one date range, ticket, or position query"
            )
        if has_range:
            if date_from is None or date_to is None:
                raise ValueError("date_from and date_to must be provided together")
            # History bounds use the same convention as rates/ticks: true-UTC
            # inputs are converted to broker wall time, matching the true-UTC
            # normalisation applied to returned Deal/HistoricalOrder times.
            start, end = self._server_range(date_from, date_to)
            return (start, end), ({"group": group} if group is not None else {})
        if group is not None:
            raise ValueError("group is only valid with date_from and date_to")
        if ticket is not None:
            return (), {"ticket": ticket}
        return (), {"position": position}

    def _require_active(self, operation: str) -> None:
        if not self._active:
            raise MT5StateError(operation, -10, "MT5 is not initialized")

    @staticmethod
    def _payload_error(operation: str, exc: Exception) -> MT5PayloadError:
        return MT5PayloadError(operation, -3, f"invalid MT5 payload: {exc}")

    def _release_lease(self) -> None:
        if self._owns_lease:
            self._owns_lease = False
            self._lease.release()


MT5 = SyntiqMT5
"""Concise alias for :class:`SyntiqMT5`."""
