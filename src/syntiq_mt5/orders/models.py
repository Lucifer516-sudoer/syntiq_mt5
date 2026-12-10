"""Order models for active, historical, and trade request/result data."""

from collections.abc import Mapping
from datetime import datetime
from enum import StrEnum
from types import MappingProxyType

from pydantic import field_validator

from syntiq_mt5 import constants
from syntiq_mt5._internal.model import MT5Model
from syntiq_mt5.enums import (
    OrderFilling,
    OrderReason,
    OrderState,
    OrderTime,
    OrderType,
    TradeAction,
)
from syntiq_mt5.history.models import Deal
from syntiq_mt5.positions.models import Position


class Order(MT5Model):
    """An active (pending) order in MetaTrader 5.

    Wraps the raw ``TradeOrder`` struct returned by ``mt5.orders_get()``.
    Only orders that have not yet been executed, cancelled, or expired
    appear here — completed orders are in ``HistoricalOrder``.

    Attributes:
        ticket: Unique order identifier.
        time_setup: Time the order was placed (Unix seconds).
        time_setup_msc: Time the order was placed (milliseconds).
        time_done: Time the order was executed or cancelled (Unix seconds).
        time_done_msc: Execution/cancellation time in milliseconds.
        time_expiration: Expiry time for ``ORDER_TIME_SPECIFIED`` orders; 0 otherwise.
        type: Order type (BUY, SELL, BUY_LIMIT, etc.).
        type_time: Expiry policy (GTC, DAY, SPECIFIED, etc.).
        type_filling: Fill policy (FOK, IOC, RETURN, BOC).
        state: Current lifecycle state of the order.
        magic: Expert Advisor identifier; 0 for manual orders.
        position_id: Ticket of the position this order is linked to.
        position_by_id: Ticket of the opposite position for CLOSE_BY orders.
        reason: What triggered the order placement.
        volume_initial: Original order volume in lots.
        volume_current: Remaining unfilled volume in lots.
        price_open: Requested execution price.
        sl: Stop loss price; 0.0 if not set.
        tp: Take profit price; 0.0 if not set.
        price_current: Current market price for the order's symbol.
        price_stoplimit: Stop-limit price for ``BUY_STOP_LIMIT`` / ``SELL_STOP_LIMIT`` orders.
        symbol: Trading instrument name.
        comment: Arbitrary comment attached to the order.
        external_id: Order identifier in an external system.

    """

    ticket: int
    time_setup: int
    time_setup_msc: int  # placement time in milliseconds
    time_done: int
    time_done_msc: int  # completion time in milliseconds
    time_expiration: int
    type: OrderType
    type_time: OrderTime
    type_filling: OrderFilling
    state: OrderState
    magic: int
    position_id: int
    position_by_id: int
    reason: OrderReason
    volume_initial: float
    volume_current: float
    price_open: float
    sl: float
    tp: float
    price_current: float
    price_stoplimit: float
    symbol: str
    comment: str
    external_id: str

    @property
    def is_pending(self) -> bool:
        """Whether the order is waiting to be filled (placed or partially filled)."""
        return self.state in (OrderState.PLACED, OrderState.PARTIAL)

    @property
    def is_filled(self) -> bool:
        """Whether the order has been fully executed."""
        return self.state == OrderState.FILLED

    @property
    def is_cancelled(self) -> bool:
        """Whether the order was cancelled before execution."""
        return self.state == OrderState.CANCELED


class HistoricalOrder(MT5Model):
    """A completed order retrieved from the MT5 trade history.

    Wraps the raw ``TradeOrder`` struct returned by
    ``mt5.history_orders_get()``.  Unlike ``Order``, historical orders
    include all terminal states (filled, cancelled, expired, rejected).

    Attributes:
        ticket: Unique order identifier.
        time_setup: Time the order was placed (Unix seconds).
        time_setup_msc: Placement time in milliseconds.
        time_done: Time the order reached its terminal state (Unix seconds).
        time_done_msc: Terminal state time in milliseconds.
        time_expiration: Expiry time for time-limited orders; 0 otherwise.
        type: Order type at the time of placement.
        type_time: Expiry policy used.
        type_filling: Fill policy used.
        state: Final state of the order.
        magic: Expert Advisor identifier; 0 for manual orders.
        position_id: Ticket of the position this order created or affected.
        position_by_id: Ticket of the opposite position for CLOSE_BY orders.
        reason: What triggered the order.
        volume_initial: Original order volume in lots.
        volume_current: Remaining unfilled volume (0.0 for fully filled orders).
        price_open: Requested execution price.
        sl: Stop loss price at the time of the order.
        tp: Take profit price at the time of the order.
        price_current: Price at the time the order reached its terminal state.
        price_stoplimit: Stop-limit activation price, if applicable.
        symbol: Trading instrument name.
        comment: Arbitrary comment attached to the order.
        external_id: Order identifier in an external system.

    """

    ticket: int
    time_setup: int
    time_setup_msc: int
    time_done: int
    time_done_msc: int
    time_expiration: int
    type: OrderType
    type_time: OrderTime
    type_filling: OrderFilling
    state: OrderState
    magic: int
    position_id: int
    position_by_id: int
    reason: OrderReason
    volume_initial: float
    volume_current: float
    price_open: float
    sl: float
    tp: float
    price_current: float
    price_stoplimit: float
    symbol: str
    comment: str
    external_id: str

    @property
    def duration_seconds(self) -> int:
        """Time between order placement and completion, in seconds."""
        return self.time_done - self.time_setup

    @property
    def was_filled(self) -> bool:
        """Whether the order was fully executed before reaching a terminal state."""
        return self.state == OrderState.FILLED


class TradeRequest(MT5Model):
    """Parameters for a trade operation sent to MT5 via ``order_send`` or ``order_check``.

    All enum-typed fields accept either the typed enum member or a raw
    integer — Pydantic coerces integers to the matching enum and rejects
    unknown values at construction time.

    ``to_native()`` casts enum fields back to plain
    ``int`` before the dict is passed to the MT5 C extension, which
    expects native integers.

    Attributes:
        action: Trade action type (DEAL, PENDING, SLTP, MODIFY, REMOVE, CLOSE_BY).
        magic: Expert Advisor identifier; 0 for manual requests.
        order: Ticket of the order to modify or remove (for MODIFY/REMOVE actions).
        symbol: Trading instrument name.
        volume: Trade volume in lots.
        price: Requested execution price. Market Execution deals may omit it;
            other execution modes can require a current market price.
        stoplimit: Stop-limit activation price for stop-limit orders.
        sl: Stop loss price; 0.0 to leave unset.
        tp: Take profit price; 0.0 to leave unset.
        deviation: Maximum allowed price deviation in points.
        type: Order type (BUY, SELL, BUY_LIMIT, etc.).
        type_filling: Fill policy (FOK, IOC, RETURN, BOC).
        type_time: Expiry policy (GTC, DAY, SPECIFIED, etc.).
        expiration: Expiry time for ``ORDER_TIME_SPECIFIED`` orders (Unix seconds).
        comment: Arbitrary comment to attach to the order.
        position: Ticket of the position to modify (for SLTP action).
        position_by: Ticket of the opposite position (for CLOSE_BY action).

    """

    action: TradeAction
    magic: int = 0
    order: int = 0
    symbol: str = ""
    volume: float = 0.0
    price: float = 0.0
    stoplimit: float = 0.0
    sl: float = 0.0
    tp: float = 0.0
    deviation: int = 0
    type: OrderType = OrderType.BUY
    type_filling: OrderFilling = OrderFilling.FOK
    type_time: OrderTime = OrderTime.GTC
    expiration: int = 0
    comment: str = ""
    position: int = 0
    position_by: int = 0

    def to_native(self) -> dict[str, object]:
        """Serialize to a plain dict with integer enum values for the MT5 API.

        The MT5 C extension's ``order_send`` and ``order_check`` functions
        expect a dict of plain Python ints.  ``IntEnum`` members *are* ints,
        but some MT5 builds reject non-``int`` types, so enum fields are
        explicitly cast here.

        Returns:
            A dict suitable for passing directly to ``mt5.order_send()``
            or ``mt5.order_check()``.

        """
        data = super().model_dump()
        for key in ("action", "type", "type_filling", "type_time"):
            if key in data:
                data[key] = int(data[key])
        return data


class _TradeResponse(MT5Model):
    """Shared immutable request echo for native trade responses."""

    request: Mapping[str, object] | None = None

    @field_validator("request")
    @classmethod
    def _freeze_request(
        cls,
        value: Mapping[str, object] | None,
    ) -> Mapping[str, object] | None:
        """Copy native request data into a read-only mapping."""
        return MappingProxyType(dict(value)) if value is not None else None


class TradeResult(_TradeResponse):
    """Outcome of a trade request returned by ``order_send``.

    Wraps the raw ``OrderSendResult`` struct from the MT5 C extension.
    The ``retcode`` field is kept as a plain ``int`` rather than an enum
    because brokers can return custom codes outside the standard MT5 set —
    enforcing a strict enum would cause ``ValidationError`` on valid
    broker-specific responses.

    Attributes:
        retcode: MT5 return code (e.g. 10009 = DONE, 10006 = REJECT).
        deal: Ticket of the deal created by this request; 0 if none.
        order: Ticket of the order created by this request; 0 if none.
        volume: Volume actually executed in lots.
        price: Price at which the trade was executed.
        bid: Current bid price at the time of execution.
        ask: Current ask price at the time of execution.
        comment: Broker comment on the result.
        request_id: Identifier assigned to the request by the client terminal.
        retcode_external: Return code from an external trading system, if any.
        request: Echo of the original ``TradeRequest`` dict, if available.

    """

    retcode: int
    deal: int
    order: int
    volume: float
    price: float
    bid: float
    ask: float
    comment: str
    request_id: int
    retcode_external: int

    @property
    def is_successful(self) -> bool:
        """Whether the trade was accepted by the broker.

        Returns ``True`` for ``TRADE_RETCODE_PLACED`` (10008),
        ``TRADE_RETCODE_DONE`` (10009), and
        ``TRADE_RETCODE_DONE_PARTIAL`` (10010).
        """
        return self.retcode in (
            constants.TRADE_RETCODE_PLACED,
            constants.TRADE_RETCODE_DONE,
            constants.TRADE_RETCODE_DONE_PARTIAL,
        )

    @property
    def is_rejected(self) -> bool:
        """Whether the trade was explicitly rejected by the broker (``TRADE_RETCODE_REJECT``)."""
        return self.retcode == constants.TRADE_RETCODE_REJECT

    @property
    def requires_requote(self) -> bool:
        """Whether the broker requires a new price before the trade can proceed (``TRADE_RETCODE_REQUOTE``)."""
        return self.retcode == constants.TRADE_RETCODE_REQUOTE


class TradeCheckResult(_TradeResponse):
    """Projected account state returned by ``order_check``.

    A successful adapter call can still contain a rejected broker decision;
    inspect ``accepted`` and ``retcode`` before sending the request.

    Attributes:
        retcode: Check result code; the official successful value is ``0``.
        balance: Projected account balance after the requested operation.
        equity: Projected account equity after the requested operation.
        profit: Projected floating profit after the requested operation.
        margin: Projected used margin.
        margin_free: Projected free margin.
        margin_level: Projected margin level percentage.
        comment: Terminal explanation of the check decision.
        request: Optional native echo of the checked request.
    """

    retcode: int
    balance: float
    equity: float
    profit: float
    margin: float
    margin_free: float
    margin_level: float
    comment: str

    @property
    def accepted(self) -> bool:
        """Whether MT5 accepted the request for pre-flight validation."""
        return self.retcode == 0


class OrderOutcome(StrEnum):
    """Strict three-state outcome of reconciling one keyed order."""

    FILLED = "filled"
    """Fill evidence exists (filled order, deal, or open position)."""

    NOT_FILLED = "not_filled"
    """A matching order reached a terminal non-filled state and nothing filled."""

    UNKNOWN = "unknown"
    """No conclusive evidence: no rows, still pending, or ambiguous matches."""


class OrderReconciliation(MT5Model):
    """Broker-state evidence reconciling one idempotency key to an outcome.

    Returned by :meth:`SyntiqMT5.reconcile_order
    <syntiq_mt5.session.SyntiqMT5.reconcile_order>`.

    Attributes:
        outcome: ``FILLED``, ``NOT_FILLED``, or ``UNKNOWN`` (strict).
        idempotency_key: The caller key that was reconciled.
        tag: The deterministic comment tag derived from that key.
        reason: Short human-readable explanation of the outcome.
        historical_orders: Matching terminal orders in the checked window.
        active_orders: Matching resting (pending) orders right now.
        deals: Matching deals in the checked window.
        position: The matching open position, if exactly one matches.
        filled_volume: Filled amount in lots (deal volumes, order
            initial-minus-current, or the open position volume).
        checked_from: Inclusive window start (aware UTC).
        checked_to: Inclusive window end (aware UTC).
    """

    outcome: OrderOutcome
    idempotency_key: str
    tag: str
    reason: str
    historical_orders: tuple[HistoricalOrder, ...] = ()
    active_orders: tuple[Order, ...] = ()
    deals: tuple[Deal, ...] = ()
    position: Position | None = None
    filled_volume: float = 0.0
    checked_from: datetime
    checked_to: datetime
