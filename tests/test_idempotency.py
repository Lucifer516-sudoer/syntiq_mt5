"""Tests for opt-in idempotency keys, comment tags, and reconciliation.

Session-level contracts: keys are validated and hashed into a short
prefixed comment tag (character AND UTF-8 byte length <= 31), keyed
requote retries are rejected before any adapter call, ``close_all``
derives per-ticket keys, and ``reconcile_order`` returns a strict
FILLED / NOT_FILLED / UNKNOWN outcome from broker state.
"""

from datetime import UTC, datetime, timedelta

import pytest
from test_utc_normalization import _deal, _order, _position, _symbol

from syntiq_mt5 import (
    HistoricalOrder,
    OrderOutcome,
    OrderState,
    OrderType,
    SymbolTick,
    SyntiqMT5,
    TradeAction,
    TradeRequest,
)
from syntiq_mt5._internal.idempotency import idempotency_tag, tagged_comment
from syntiq_mt5._internal.trading import TradeRequestError
from syntiq_mt5.testing import InMemoryAdapter

KEY = "reconcile-key-1"
TAG = idempotency_tag(KEY)
NOW = int(datetime.now(UTC).timestamp())


def _symbol_tick() -> SymbolTick:
    return SymbolTick(
        time=NOW,
        bid=1.09,
        ask=1.11,
        last=1.10,
        volume=100,
        time_msc=0,
        flags=0,
        volume_real=100.0,
    )


def _request(comment: str = "entry") -> TradeRequest:
    return TradeRequest(
        action=TradeAction.DEAL,
        symbol="EURUSD",
        volume=0.1,
        price=1.11,
        type=OrderType.BUY,
        comment=comment,
    )


def _adapter() -> InMemoryAdapter:
    adapter = InMemoryAdapter()
    adapter.set_symbol(_symbol())
    adapter.set_ticks("EURUSD", _symbol_tick())
    return adapter


def _hist(
    ticket: int,
    state: OrderState,
    comment: str,
    *,
    magic: int = 0,
    volume_initial: float = 0.1,
    volume_current: float = 0.1,
) -> HistoricalOrder:
    data = _order(NOW, NOW).model_dump()
    data.update(
        {
            "ticket": ticket,
            "state": state,
            "comment": comment,
            "magic": magic,
            "volume_initial": volume_initial,
            "volume_current": volume_current,
            "symbol": "EURUSD",
        }
    )
    return HistoricalOrder.model_validate(data)


def _active(ticket: int, state: OrderState, comment: str, *, magic: int = 0):
    return _order(NOW, NOW).model_copy(
        update={
            "ticket": ticket,
            "state": state,
            "comment": comment,
            "magic": magic,
            "symbol": "EURUSD",
            "time_done": 0,
        }
    )


def _deal_row(ticket: int, comment: str, *, volume: float = 0.05, magic: int = 0):
    return _deal(NOW).model_copy(
        update={
            "ticket": ticket,
            "comment": comment,
            "volume": volume,
            "magic": magic,
            "symbol": "EURUSD",
        }
    )


def _pos(ticket: int, comment: str, *, magic: int = 0, volume: float = 0.1):
    return _position(NOW, NOW).model_copy(
        update={
            "ticket": ticket,
            "comment": comment,
            "magic": magic,
            "volume": volume,
            "symbol": "EURUSD",
        }
    )


class KeyRecordingAdapter(InMemoryAdapter):
    """InMemoryAdapter that also implements the idempotent protocol."""

    def __init__(self) -> None:
        super().__init__()
        self.keys: list[tuple[str, str]] = []

    def call_idempotent(self, operation, idempotency_key, /, *args, **kwargs):
        self.keys.append((operation, idempotency_key))
        return self.call(operation, *args, **kwargs)


# -- tag & comment composition -------------------------------------------------


def test_tag_is_deterministic_compact_and_prefixed() -> None:
    assert idempotency_tag(KEY) == idempotency_tag(KEY)
    assert idempotency_tag(KEY) != idempotency_tag("other-key")
    assert len(TAG) == 12
    assert TAG.startswith("~")


def test_tagged_comment_prefixes_tag() -> None:
    assert tagged_comment("hello", KEY) == f"{TAG} hello"
    assert tagged_comment("", KEY) == TAG


def test_order_send_prefixes_tag_in_recorded_comment() -> None:
    adapter = _adapter()
    with SyntiqMT5(adapter=adapter) as mt5:
        mt5.order_send(_request("entry"), idempotency_key=KEY)
    sends = [c for c in adapter.calls if c[0] == "order_send"]
    assert sends[-1][1][0]["comment"] == f"{TAG} entry"


def test_order_send_empty_comment_is_exactly_the_tag() -> None:
    adapter = _adapter()
    with SyntiqMT5(adapter=adapter) as mt5:
        mt5.order_send(_request(""), idempotency_key=KEY)
    sends = [c for c in adapter.calls if c[0] == "order_send"]
    assert sends[-1][1][0]["comment"] == TAG


def test_comment_char_overflow_rejected_before_adapter() -> None:
    adapter = _adapter()
    with SyntiqMT5(adapter=adapter) as mt5:
        adapter.clear_calls()
        with pytest.raises(TradeRequestError):
            mt5.order_send(_request("x" * 20), idempotency_key=KEY)
        assert adapter.calls == ()


def test_comment_byte_overflow_rejected_before_adapter() -> None:
    # 10 chars / 20 UTF-8 bytes: prefixed total is 23 chars (<= 31) but
    # 33 bytes (> 31), so the byte rule must reject it.
    adapter = _adapter()
    with SyntiqMT5(adapter=adapter) as mt5:
        adapter.clear_calls()
        with pytest.raises(TradeRequestError):
            mt5.order_send(_request("é" * 10), idempotency_key=KEY)
        assert adapter.calls == ()


@pytest.mark.parametrize("bad_key", ["", "a b", "é", "x" * 129])
def test_invalid_keys_rejected_before_adapter(bad_key: str) -> None:
    adapter = _adapter()
    with SyntiqMT5(adapter=adapter) as mt5:
        adapter.clear_calls()
        with pytest.raises(TradeRequestError):
            mt5.order_send(_request(), idempotency_key=bad_key)
        assert adapter.calls == ()


# -- helpers: key forwarding & requote rejection --------------------------------


def test_buy_forwards_key_and_prefixes_comment() -> None:
    adapter = KeyRecordingAdapter()
    adapter.set_symbol(_symbol())
    adapter.set_ticks("EURUSD", _symbol_tick())
    with SyntiqMT5(adapter=adapter) as mt5:
        result = mt5.buy("EURUSD", 0.1, comment="entry", idempotency_key="buy-key")
    assert result.retcode == 10009
    assert adapter.keys == [("order_send", "buy-key")]
    sends = [c for c in adapter.calls if c[0] == "order_send"]
    assert sends[-1][1][0]["comment"] == f"{idempotency_tag('buy-key')} entry"


def test_buy_key_plus_requote_rejected_before_adapter() -> None:
    adapter = _adapter()
    with SyntiqMT5(adapter=adapter) as mt5:
        adapter.clear_calls()
        with pytest.raises(TradeRequestError):
            mt5.buy(
                "EURUSD",
                0.1,
                idempotency_key=KEY,
                max_requote_retries=1,
            )
        assert adapter.calls == ()


def test_close_position_key_plus_requote_rejected_before_adapter() -> None:
    adapter = _adapter()
    adapter.set_positions(_pos(101, "manual"))
    with SyntiqMT5(adapter=adapter) as mt5:
        adapter.clear_calls()
        with pytest.raises(TradeRequestError):
            mt5.close_position(
                101,
                idempotency_key=KEY,
                max_requote_retries=2,
            )
        assert adapter.calls == ()


def test_close_all_derives_per_ticket_keys() -> None:
    adapter = KeyRecordingAdapter()
    adapter.set_symbol(_symbol())
    adapter.set_ticks("EURUSD", _symbol_tick())
    adapter.set_positions(
        _pos(101, "a", magic=7),
        _pos(102, "b", magic=7),
        _pos(103, "other-magic", magic=8),
    )
    with SyntiqMT5(adapter=adapter) as mt5:
        results = mt5.close_all(magic=7, idempotency_key="base")
    assert len(results) == 2
    assert adapter.keys == [
        ("order_send", "base:101"),
        ("order_send", "base:102"),
    ]


# -- reconcile_order ------------------------------------------------------------


def _reconcile(adapter: InMemoryAdapter, **kwargs):
    with SyntiqMT5(adapter=adapter) as mt5:
        return mt5.reconcile_order(KEY, **kwargs)


def test_reconcile_filled_history_order() -> None:
    adapter = _adapter()
    adapter.set_historical_orders(
        _hist(
            55,
            OrderState.FILLED,
            f"{TAG} entry",
            volume_initial=0.1,
            volume_current=0.0,
        )
    )
    result = _reconcile(adapter)
    assert result.outcome is OrderOutcome.FILLED
    assert result.idempotency_key == KEY
    assert result.tag == TAG
    assert result.filled_volume == pytest.approx(0.1)
    assert len(result.historical_orders) == 1


def test_reconcile_filled_deal_only() -> None:
    adapter = _adapter()
    adapter.set_deals(_deal_row(31, f"{TAG} entry"))
    result = _reconcile(adapter)
    assert result.outcome is OrderOutcome.FILLED
    assert result.filled_volume == pytest.approx(0.05)
    assert result.position is None


def test_reconcile_filled_open_position() -> None:
    adapter = _adapter()
    adapter.set_positions(_pos(101, f"{TAG} entry"))
    result = _reconcile(adapter)
    assert result.outcome is OrderOutcome.FILLED
    assert result.position is not None
    assert result.position.ticket == 101
    assert result.filled_volume == pytest.approx(0.1)


@pytest.mark.parametrize("state", [OrderState.REJECTED, OrderState.CANCELED])
def test_reconcile_not_filled_terminal_history(state: OrderState) -> None:
    adapter = _adapter()
    adapter.set_historical_orders(_hist(55, state, f"{TAG} entry"))
    result = _reconcile(adapter)
    assert result.outcome is OrderOutcome.NOT_FILLED
    assert result.filled_volume == 0.0


def test_reconcile_unknown_when_no_rows() -> None:
    result = _reconcile(_adapter())
    assert result.outcome is OrderOutcome.UNKNOWN
    assert "no matching" in result.reason


def test_reconcile_unknown_pending_order_names_ticket() -> None:
    adapter = _adapter()
    adapter.set_orders(_active(77, OrderState.PLACED, f"{TAG} entry"))
    result = _reconcile(adapter)
    assert result.outcome is OrderOutcome.UNKNOWN
    assert "still resting" in result.reason
    assert "77" in result.reason
    assert len(result.active_orders) == 1


def test_reconcile_unknown_mixed_filled_and_rejected_without_deals() -> None:
    adapter = _adapter()
    adapter.set_historical_orders(
        _hist(
            55,
            OrderState.FILLED,
            f"{TAG} entry",
            volume_initial=0.1,
            volume_current=0.0,
        ),
        _hist(56, OrderState.REJECTED, f"{TAG} entry"),
    )
    result = _reconcile(adapter)
    assert result.outcome is OrderOutcome.UNKNOWN


def test_reconcile_partial_deal_with_canceled_history_is_filled() -> None:
    adapter = _adapter()
    adapter.set_historical_orders(_hist(55, OrderState.CANCELED, f"{TAG} entry"))
    adapter.set_deals(_deal_row(31, f"{TAG} entry", volume=0.05))
    result = _reconcile(adapter)
    assert result.outcome is OrderOutcome.FILLED
    assert result.filled_volume == pytest.approx(0.05)


def test_reconcile_fallback_unique_magic_row() -> None:
    adapter = _adapter()
    adapter.set_historical_orders(
        _hist(
            55,
            OrderState.FILLED,
            "broker comment without tag",
            magic=9,
            volume_initial=0.1,
            volume_current=0.0,
        )
    )
    result = _reconcile(adapter, magic=9)
    assert result.outcome is OrderOutcome.FILLED
    assert result.filled_volume == pytest.approx(0.1)


def test_reconcile_fallback_ambiguous_rows_unknown() -> None:
    adapter = _adapter()
    adapter.set_historical_orders(
        _hist(55, OrderState.FILLED, "a", magic=9, volume_current=0.0),
        _hist(56, OrderState.FILLED, "b", magic=9, volume_current=0.0),
    )
    result = _reconcile(adapter, magic=9)
    assert result.outcome is OrderOutcome.UNKNOWN
    assert len(result.historical_orders) == 2


def test_reconcile_magic_mismatch_filters_tag_match() -> None:
    adapter = _adapter()
    adapter.set_historical_orders(
        _hist(
            55,
            OrderState.FILLED,
            f"{TAG} entry",
            magic=3,
            volume_current=0.0,
        )
    )
    result = _reconcile(adapter, magic=9)
    assert result.outcome is OrderOutcome.UNKNOWN
    assert result.historical_orders == ()


def test_reconcile_naive_since_rejected() -> None:
    adapter = _adapter()
    with SyntiqMT5(adapter=adapter) as mt5, pytest.raises(ValueError):
        mt5.reconcile_order(KEY, since=datetime(2026, 1, 1))


def test_reconcile_explicit_window_is_echoed() -> None:
    since = datetime.now(UTC) - timedelta(hours=2)
    until = datetime.now(UTC) + timedelta(minutes=5)
    adapter = _adapter()
    adapter.set_historical_orders(_hist(55, OrderState.REJECTED, f"{TAG} entry"))
    result = _reconcile(adapter, since=since, until=until)
    assert result.checked_from == since.astimezone(UTC)
    assert result.checked_to == until.astimezone(UTC)
