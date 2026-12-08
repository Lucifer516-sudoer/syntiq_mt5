"""v0.4.0 Task 6: ``position_cost_summary`` telemetry helper."""

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from syntiq_mt5 import PositionCostSummary, SyntiqMT5
from syntiq_mt5.history.models import Deal
from syntiq_mt5.testing import InMemoryAdapter

START = datetime(2026, 1, 1, tzinfo=UTC)
END = datetime(2026, 2, 1, tzinfo=UTC)


def _deal(
    ticket: int,
    position_id: int,
    *,
    profit: float = 0.0,
    commission: float = 0.0,
    swap: float = 0.0,
    fee: float = 0.0,
    entry: int = 0,
) -> Deal:
    return Deal(
        ticket=ticket,
        order=ticket,
        time=0,
        time_msc=0,
        type=0,
        entry=entry,
        magic=0,
        position_id=position_id,
        reason=0,
        volume=0.1,
        price=1.1,
        commission=commission,
        swap=swap,
        profit=profit,
        fee=fee,
        symbol="EURUSD",
        comment="",
        external_id="",
    )


def _adapter() -> InMemoryAdapter:
    adapter = InMemoryAdapter()
    adapter.set_deals(
        _deal(1, 7, entry=0),
        _deal(2, 7, profit=50.0, commission=-1.0, swap=-2.0, fee=-0.5, entry=1),
        _deal(3, 8, profit=999.0),  # different position, must be ignored
    )
    return adapter


def test_sums_only_matching_position() -> None:
    with SyntiqMT5(adapter=_adapter()) as mt5:
        summary = mt5.position_cost_summary(7, date_from=START, date_to=END)
    assert isinstance(summary, PositionCostSummary)
    assert summary.position_id == 7
    assert summary.gross_profit == 50.0
    assert summary.commission == -1.0
    assert summary.swap == -2.0
    assert summary.fee == -0.5
    assert summary.net_profit == 46.5
    assert summary.deal_count == 2


def test_summary_is_frozen() -> None:
    with SyntiqMT5(adapter=_adapter()) as mt5:
        summary = mt5.position_cost_summary(7, date_from=START, date_to=END)
    with pytest.raises(ValidationError):
        summary.gross_profit = 0.0  # type: ignore[misc]


def test_missing_position_returns_zero_summary() -> None:
    with SyntiqMT5(adapter=_adapter()) as mt5:
        summary = mt5.position_cost_summary(99, date_from=START, date_to=END)
    assert summary.gross_profit == 0.0
    assert summary.commission == 0.0
    assert summary.swap == 0.0
    assert summary.fee == 0.0
    assert summary.net_profit == 0.0
    assert summary.deal_count == 0


def test_query_uses_normalised_utc_range() -> None:
    adapter = _adapter()
    with SyntiqMT5(adapter=adapter) as mt5:
        mt5.position_cost_summary(7, date_from=START, date_to=END)
    call = next(call for call in adapter.calls if call[0] == "history_deals_get")
    _operation, args, kwargs = call
    assert args == (START, END)
    assert kwargs == {}


def test_naive_dates_rejected() -> None:
    with (
        SyntiqMT5(adapter=_adapter()) as mt5,
        pytest.raises(ValueError, match="timezone-aware"),
    ):
        mt5.position_cost_summary(7, date_from=datetime(2026, 1, 1), date_to=END)
