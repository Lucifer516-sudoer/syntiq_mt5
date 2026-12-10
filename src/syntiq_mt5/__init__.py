"""Typed, managed interface for the official MetaTrader5 Python package."""

# Import constants and enums modules for re-export
from syntiq_mt5 import constants
from syntiq_mt5.account.models import AccountInfo
from syntiq_mt5.adapter import AdapterReply, IdempotentAdapter, MT5Adapter
from syntiq_mt5.columnar import CandleColumns, TickColumns
from syntiq_mt5.connection.models import LoginCredential
from syntiq_mt5.enums import (
    BookType,
    DealEntry,
    DealReason,
    DealType,
    OrderFilling,
    OrderReason,
    OrderState,
    OrderTime,
    OrderType,
    PositionReason,
    PositionType,
    TradeAction,
)
from syntiq_mt5.errors import (
    ErrorInfo,
    MT5CallError,
    MT5Error,
    MT5PayloadError,
    MT5PlatformError,
    MT5StateError,
    MT5TransportError,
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
from syntiq_mt5.session import MT5, SyntiqMT5
from syntiq_mt5.symbols.models import SymbolInfo, SymbolTick
from syntiq_mt5.terminal.models import TerminalInfo
from syntiq_mt5.ticks.models import Tick

__all__ = [
    "MT5",
    "AccountInfo",
    "AdapterReply",
    "BookEntry",
    "BookType",
    "Candle",
    "CandleColumns",
    "Deal",
    "DealEntry",
    "DealReason",
    "DealType",
    "ErrorInfo",
    "HistoricalOrder",
    "IdempotentAdapter",
    "LoginCredential",
    "MT5Adapter",
    "MT5CallError",
    "MT5Error",
    "MT5PayloadError",
    "MT5PlatformError",
    "MT5StateError",
    "MT5TransportError",
    "Order",
    "OrderFilling",
    "OrderOutcome",
    "OrderReason",
    "OrderReconciliation",
    "OrderState",
    "OrderTime",
    "OrderType",
    "Position",
    "PositionCostSummary",
    "PositionReason",
    "PositionType",
    "SymbolInfo",
    "SymbolTick",
    "SyntiqMT5",
    "TerminalInfo",
    "Tick",
    "TickColumns",
    "TradeAction",
    "TradeCheckResult",
    "TradeRequest",
    "TradeResult",
    "constants",
]
