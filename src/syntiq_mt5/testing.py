"""First-party, deterministic in-memory ``MT5Adapter`` for strategy testing.

``InMemoryAdapter`` lets you exercise ``SyntiqMT5`` (and the strategies built
on it) without a live MetaTrader 5 terminal.  Populate broker state with the
``set_*`` builders, inject failures with :meth:`fail_next`, then assert on the
recorded :attr:`calls` to verify exactly which operations and requests your
code sent to the terminal.

Example::

    from syntiq_mt5 import SyntiqMT5, TradeRequest, TradeAction
    from syntiq_mt5.testing import InMemoryAdapter

    adapter = InMemoryAdapter()
    adapter.set_symbol(symbol_info)
    adapter.set_ticks("EURUSD", tick)
    adapter.set_trade_result(trade_result)

    with SyntiqMT5(adapter=adapter) as mt5:
        result = mt5.buy("EURUSD", 0.1)

    assert ("order_send", ...) in adapter.calls
"""

from __future__ import annotations

from typing import Any

from syntiq_mt5.account.models import AccountInfo
from syntiq_mt5.adapter import AdapterReply
from syntiq_mt5.errors import ErrorInfo
from syntiq_mt5.history.models import Deal
from syntiq_mt5.market.candles import Candle
from syntiq_mt5.market_book.models import BookEntry
from syntiq_mt5.orders.models import (
    HistoricalOrder,
    Order,
    TradeCheckResult,
    TradeResult,
)
from syntiq_mt5.positions.models import Position
from syntiq_mt5.symbols.models import SymbolInfo, SymbolTick
from syntiq_mt5.terminal.models import TerminalInfo
from syntiq_mt5.ticks.models import Tick

__all__ = ["InMemoryAdapter"]

# Default happy-path values so a freshly constructed adapter "just works" for
# the common read-only and trading flows without requiring every setter.


def _default_account() -> AccountInfo:
    return AccountInfo(
        login=1,
        trade_mode=0,
        leverage=100,
        limit_orders=100,
        margin_so_mode=0,
        trade_allowed=True,
        trade_expert=True,
        margin_mode=0,
        currency_digits=2,
        fifo_close=False,
        balance=10_000.0,
        credit=0.0,
        profit=0.0,
        equity=10_000.0,
        margin=0.0,
        margin_free=10_000.0,
        margin_level=0.0,
        margin_so_call=0.0,
        margin_so_so=0.0,
        margin_initial=0.0,
        margin_maintenance=0.0,
        assets=0.0,
        liabilities=0.0,
        commission_blocked=0.0,
        name="syntiq-mt5",
        server="TestServer",
        currency="USD",
        company="syntiq-mt5",
    )


def _default_terminal() -> TerminalInfo:
    return TerminalInfo(
        community_account=False,
        community_connection=False,
        connected=True,
        dlls_allowed=False,
        trade_allowed=True,
        tradeapi_disabled=False,
        email_enabled=False,
        ftp_enabled=False,
        notifications_enabled=False,
        mqid=False,
        build=4000,
        maxbars=5000,
        codepage=1200,
        ping_last=100,
        community_balance=0.0,
        retransmission=0.0,
        company="syntiq-mt5",
        name="MetaTrader 5",
        language="English",
        path="/terminal",
        data_path="/data",
        commondata_path="/common",
    )


def _default_trade_result() -> TradeResult:
    return TradeResult(
        retcode=10009,
        deal=1,
        order=1,
        volume=0.0,
        price=0.0,
        bid=0.0,
        ask=0.0,
        comment="Done",
        request_id=1,
        retcode_external=0,
    )


def _default_trade_check_result() -> TradeCheckResult:
    return TradeCheckResult(
        retcode=0,
        balance=10_000.0,
        equity=10_000.0,
        profit=0.0,
        margin=0.0,
        margin_free=10_000.0,
        margin_level=0.0,
        comment="Done",
    )


class InMemoryAdapter:
    """An in-memory :class:`~syntiq_mt5.adapter.MT5Adapter` for testing.

    The adapter stores terminal state (account, symbols, ticks, positions,
    candles, ...) and returns it deterministically from :meth:`call`.  Every
    invocation is recorded in :attr:`calls` so callers can assert the exact
    operations and requests issued by a strategy.

    ``fail_next`` injects a broker failure on the next call to a given
    operation, which is useful for testing rejection and error-handling paths.
    """

    def __init__(self) -> None:
        """Create an empty in-memory terminal with default happy-path state."""
        self._calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
        self._fail_next: dict[str, list[tuple[int, str]]] = {}
        self._account: AccountInfo | None = None
        self._terminal: TerminalInfo | None = None
        self._symbols: dict[str, SymbolInfo] = {}
        self._ticks: dict[str, SymbolTick] = {}
        self._positions: list[Position] = []
        self._candles: list[Candle] = []
        self._ticks_series: list[Tick] = []
        self._orders: list[Order] = []
        self._deals: list[Deal] = []
        self._historical_orders: list[HistoricalOrder] = []
        self._books: dict[str, list[BookEntry]] = {}
        self._trade_result: TradeResult | None = None
        self._trade_check_result: TradeCheckResult | None = None

    @property
    def calls(self) -> tuple[tuple[str, tuple[Any, ...], dict[str, Any]], ...]:
        """All operations invoked on this adapter, in call order.

        Each entry is ``(operation, args, kwargs)``.
        """
        return tuple(self._calls)

    # ── state builders ───────────────────────────────────────────────────

    def set_account(self, account: AccountInfo) -> None:
        """Set the account returned by ``account_info``."""
        self._account = account

    def set_terminal(self, terminal: TerminalInfo) -> None:
        """Set the terminal returned by ``terminal_info``."""
        self._terminal = terminal

    def set_symbol(self, symbol: SymbolInfo) -> None:
        """Register a symbol specification returned by ``symbol_info``."""
        self._symbols[symbol.name] = symbol

    def set_ticks(self, symbol: str, tick: SymbolTick) -> None:
        """Register the latest tick returned by ``symbol_info_tick``."""
        self._ticks[symbol] = tick

    def set_positions(self, *positions: Position) -> None:
        """Set the positions returned by ``positions_get``."""
        self._positions = list(positions)

    def set_candles(self, *candles: Candle) -> None:
        """Set the candles returned by the ``copy_rates_*`` operations."""
        self._candles = list(candles)

    def set_ticks_series(self, *ticks: Tick) -> None:
        """Set the ticks returned by the ``copy_ticks_*`` operations."""
        self._ticks_series = list(ticks)

    def set_orders(self, *orders: Order) -> None:
        """Set the orders returned by ``orders_get``."""
        self._orders = list(orders)

    def set_deals(self, *deals: Deal) -> None:
        """Set the deals returned by ``history_deals_get``."""
        self._deals = list(deals)

    def set_historical_orders(self, *orders: HistoricalOrder) -> None:
        """Set the historical orders returned by ``history_orders_get``."""
        self._historical_orders = list(orders)

    def set_market_book(self, symbol: str, entries: list[BookEntry]) -> None:
        """Set the market-depth entries returned by ``market_book_get``."""
        self._books[symbol] = list(entries)

    def set_trade_result(self, result: TradeResult | None) -> None:
        """Set the result returned by ``order_send``.

        Passing ``None`` clears any previously set result, after which the
        adapter falls back to a default successful ``TradeResult``.
        """
        self._trade_result = result

    def set_trade_check_result(self, result: TradeCheckResult | None) -> None:
        """Set the result returned by ``order_check``."""
        self._trade_check_result = result

    def fail_next(
        self,
        operation: str,
        *,
        code: int = 10006,
        message: str = "broker rejected the request",
    ) -> None:
        """Inject a failure on the next call to ``operation``.

        The injected failure is consumed after a single use.  The reply is
        returned with ``failed=True`` so the session raises the corresponding
        :class:`~syntiq_mt5.errors.MT5CallError`.

        Args:
            operation: The operation name to fail (e.g. ``"order_send"``).
            code: MT5 error code to report.
            message: Human-readable error message.
        """
        self._fail_next.setdefault(operation, []).append((code, message))

    def clear_calls(self) -> None:
        """Clear the recorded call history."""
        self._calls.clear()

    # ── MT5Adapter protocol ─────────────────────────────────────────────

    def call(
        self,
        operation: str,
        /,
        *args: Any,
        **kwargs: Any,
    ) -> AdapterReply:
        """Invoke one named MT5 operation and return its raw outcome."""
        self._calls.append((operation, args, kwargs))

        # Consume an injected failure for this operation, if any.
        failures = self._fail_next.get(operation)
        if failures:
            code, message = failures.pop(0)
            if not failures:
                del self._fail_next[operation]
            return AdapterReply(
                None, ErrorInfo(code=code, message=message), failed=True
            )

        try:
            data = self._dispatch(operation, args, kwargs)
        except KeyError as exc:
            return AdapterReply(
                None,
                ErrorInfo(
                    code=4006,
                    message=f"symbol not found: {exc}",
                ),
                failed=True,
            )
        return AdapterReply(data, ErrorInfo(code=1, message="Success"))

    def _dispatch(
        self,
        operation: str,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
    ) -> Any:
        if operation == "initialize":
            return True
        if operation == "shutdown":
            return None
        if operation == "login":
            return True
        if operation == "version":
            return (0, 4000, "2026.01.01")
        if operation == "account_info":
            return self._account or _default_account()
        if operation == "terminal_info":
            return self._terminal or _default_terminal()
        if operation == "positions_get":
            return tuple(p.model_dump() for p in self._positions)
        if operation == "symbol_info":
            return self._symbols[args[0]].model_dump()
        if operation == "symbols_get":
            return tuple(s.model_dump() for s in self._symbols.values())
        if operation == "symbol_select":
            return True
        if operation == "symbol_info_tick":
            return self._ticks[args[0]].model_dump()
        if operation == "order_send":
            return (self._trade_result or _default_trade_result()).model_dump()
        if operation == "order_check":
            return (
                self._trade_check_result or _default_trade_check_result()
            ).model_dump()
        if operation in ("copy_rates_from", "copy_rates_range", "copy_rates_from_pos"):
            return tuple(c.model_dump() for c in self._candles)
        if operation in ("copy_ticks_from", "copy_ticks_range"):
            return tuple(t.model_dump() for t in self._ticks_series)
        if operation == "orders_get":
            return tuple(o.model_dump() for o in self._orders)
        if operation == "history_orders_get":
            return tuple(o.model_dump() for o in self._historical_orders)
        if operation == "history_deals_get":
            return tuple(d.model_dump() for d in self._deals)
        if operation in ("orders_total", "symbols_total", "positions_total"):
            return 0
        if operation == "market_book_get":
            return tuple(e.model_dump() for e in self._books.get(args[0], []))
        if operation == "market_book_add":
            return None
        if operation == "market_book_release":
            return None
        raise KeyError(operation)
