"""Deal model for completed MT5 trade history."""

from syntiq_mt5._internal.model import MT5Model
from syntiq_mt5.enums import DealEntry, DealReason, DealType


class Deal(MT5Model):
    """A completed transaction in the MT5 trade history.

    Wraps the raw ``TradeDeal`` struct returned by ``mt5.history_deals_get()``.
    A deal records an execution that opens, closes, or reverses a position.
    Non-trade operations (balance adjustments, commissions, swaps) also
    appear as deals with non-BUY/SELL ``type`` values.

    Attributes:
        ticket: Unique deal identifier.
        order: Ticket of the order that generated this deal.
        time: Deal execution time as a Unix timestamp (seconds).
        time_msc: Deal execution time in milliseconds.
        type: Nature of the transaction (BUY, SELL, BALANCE, COMMISSION, etc.).
        entry: How this deal relates to the affected position (IN, OUT, INOUT, OUT_BY).
        magic: Expert Advisor identifier; 0 for manual trades.
        position_id: Ticket of the position this deal belongs to.
        reason: What triggered the deal.
        volume: Executed volume in lots.
        price: Execution price.
        commission: Commission charged for this deal.
        swap: Swap charged at the time of this deal.
        profit: Realised profit/loss in account currency.
        fee: Additional fee charged for this deal.
        symbol: Trading instrument name.
        comment: Arbitrary comment attached to the deal.
        external_id: Deal identifier in an external system.

    """

    ticket: int
    order: int
    time: int
    time_msc: int  # execution time in milliseconds
    type: DealType
    entry: DealEntry
    magic: int
    position_id: int
    reason: DealReason
    volume: float
    price: float
    commission: float
    swap: float
    profit: float
    fee: float
    symbol: str
    comment: str
    external_id: str

    @property
    def net_profit(self) -> float:
        """Realised profit after deducting commission, swap, and fees.

        Returns:
            Net profit in account currency.

        """
        return self.profit + self.commission + self.swap + self.fee

    @property
    def is_entry(self) -> bool:
        """Whether this deal opened a new position (``DEAL_ENTRY_IN``)."""
        return self.entry == DealEntry.IN

    @property
    def is_exit(self) -> bool:
        """Whether this deal closed an existing position (``DEAL_ENTRY_OUT``)."""
        return self.entry == DealEntry.OUT

    @property
    def is_reversal(self) -> bool:
        """Whether this deal reversed the direction of a position (``DEAL_ENTRY_INOUT``)."""
        return self.entry == DealEntry.INOUT

    @property
    def is_close_by(self) -> bool:
        """Whether this deal closed a position by an opposite position (``DEAL_ENTRY_OUT_BY``)."""
        return self.entry == DealEntry.OUT_BY

    @property
    def is_buy(self) -> bool:
        """Whether this is a buy deal (``DEAL_TYPE_BUY``)."""
        return self.type == DealType.BUY

    @property
    def is_sell(self) -> bool:
        """Whether this is a sell deal (``DEAL_TYPE_SELL``)."""
        return self.type == DealType.SELL


class PositionCostSummary(MT5Model):
    """Aggregated realised costs for one closed position.

    Pairs every deal that belongs to ``position_id`` in the requested window,
    so a round-trip trade's entry and exit are summed together. All amounts are
    in account currency; MT5 reports costs as negative values.

    Attributes:
        position_id: Position identifier the deals belong to.
        gross_profit: Sum of raw ``profit`` before costs.
        commission: Sum of commission charged across the deals.
        swap: Sum of swap charged across the deals.
        fee: Sum of additional fees across the deals.
        net_profit: ``gross_profit + commission + swap + fee``.
        deal_count: Number of deals that matched the position.
    """

    position_id: int
    gross_profit: float
    commission: float
    swap: float
    fee: float
    net_profit: float
    deal_count: int = 0
