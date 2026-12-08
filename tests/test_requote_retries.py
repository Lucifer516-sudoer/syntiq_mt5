"""v0.4.0 Task 5: bounded fresh-quote retries on high-level order helpers."""

import pytest
from _helpers import symbol_info

from syntiq_mt5 import (
    AdapterReply,
    ErrorInfo,
    MT5TransportError,
    OrderType,
    PositionType,
    SyntiqMT5,
    TradeResult,
)
from syntiq_mt5.positions.models import Position
from syntiq_mt5.symbols.models import SymbolTick

SUCCESS = ErrorInfo(code=1, message="Success")
REQUOTE = 10004
PRICE_CHANGED = 10020
PRICE_OFF = 10021
TIMEOUT = 10012
CONNECTION = 10031


def _tick(bid: float, ask: float) -> dict[str, object]:
    return SymbolTick(
        time=0,
        bid=bid,
        ask=ask,
        last=(bid + ask) / 2,
        volume=1,
        time_msc=0,
        flags=0,
        volume_real=1.0,
    ).model_dump()


def _result(retcode: int, price: float = 0.0) -> dict[str, object]:
    return TradeResult(
        retcode=retcode,
        deal=1,
        order=1,
        volume=0.1,
        price=price,
        bid=0.0,
        ask=0.0,
        comment="",
        request_id=1,
        retcode_external=0,
    ).model_dump()


def _position() -> Position:
    return Position(
        ticket=5,
        time=0,
        type=PositionType.BUY,
        volume=0.1,
        price_open=1.10,
        sl=0.0,
        tp=0.0,
        price_current=1.11,
        symbol="EURUSD",
        digits=5,
        point=0.00001,
    )


class QuoteAdapter:
    """Adapter that serves a scripted tick sequence and order results."""

    def __init__(
        self,
        ticks: list[dict[str, object]],
        results: list[dict[str, object]],
        positions: tuple[Position, ...] = (),
    ) -> None:
        self._ticks = list(ticks)
        self._results = list(results)
        self._positions = positions
        self.sends: list[dict[str, object]] = []
        self.tick_requests = 0

    def call(self, operation: str, /, *args: object, **kwargs: object) -> AdapterReply:
        if operation == "initialize":
            return AdapterReply(True, SUCCESS)
        if operation == "shutdown":
            return AdapterReply(None, SUCCESS)
        if operation == "symbol_info":
            return AdapterReply(symbol_info("EURUSD").model_dump(), SUCCESS)
        if operation == "symbol_info_tick":
            self.tick_requests += 1
            tick = self._ticks.pop(0) if len(self._ticks) > 1 else self._ticks[0]
            return AdapterReply(tick, SUCCESS)
        if operation == "positions_get":
            return AdapterReply(tuple(p.model_dump() for p in self._positions), SUCCESS)
        if operation == "order_send":
            self.sends.append(dict(args[0]))
            result = (
                self._results.pop(0) if len(self._results) > 1 else self._results[0]
            )
            return AdapterReply(result, SUCCESS)
        raise AssertionError(f"unexpected operation: {operation}")


@pytest.mark.parametrize("first_retcode", [REQUOTE, PRICE_CHANGED, PRICE_OFF])
def test_buy_retries_on_requote_with_fresh_ask(first_retcode: int) -> None:
    adapter = QuoteAdapter(
        ticks=[_tick(1.09, 1.11), _tick(1.09, 1.12)],
        results=[_result(first_retcode), _result(10009, 1.12)],
    )
    with SyntiqMT5(adapter=adapter) as mt5:
        result = mt5.buy("EURUSD", 0.1, max_requote_retries=1)
    assert result.retcode == 10009
    assert len(adapter.sends) == 2
    assert adapter.sends[0]["price"] == 1.11
    assert adapter.sends[1]["price"] == 1.12, "retry must use the refreshed ask"
    assert adapter.tick_requests == 2
    assert adapter.sends[1]["type"] == int(OrderType.BUY)


def test_buy_retries_are_bounded() -> None:
    adapter = QuoteAdapter(
        ticks=[_tick(1.09, 1.11), _tick(1.09, 1.12), _tick(1.09, 1.13)],
        results=[_result(REQUOTE), _result(REQUOTE), _result(10009)],
    )
    with SyntiqMT5(adapter=adapter) as mt5:
        result = mt5.buy("EURUSD", 0.1, max_requote_retries=1)
    assert result.retcode == REQUOTE
    assert len(adapter.sends) == 2


@pytest.mark.parametrize("retcode", [TIMEOUT, CONNECTION])
def test_buy_never_retries_timeout_or_connection(retcode: int) -> None:
    adapter = QuoteAdapter(
        ticks=[_tick(1.09, 1.11)],
        results=[_result(retcode)],
    )
    with SyntiqMT5(adapter=adapter) as mt5:
        result = mt5.buy("EURUSD", 0.1, max_requote_retries=3)
    assert result.retcode == retcode
    assert len(adapter.sends) == 1


def test_buy_default_does_not_retry() -> None:
    adapter = QuoteAdapter(
        ticks=[_tick(1.09, 1.11), _tick(1.09, 1.12)],
        results=[_result(REQUOTE), _result(10009)],
    )
    with SyntiqMT5(adapter=adapter) as mt5:
        result = mt5.buy("EURUSD", 0.1)
    assert result.retcode == REQUOTE
    assert len(adapter.sends) == 1


def test_sell_retries_with_fresh_bid() -> None:
    adapter = QuoteAdapter(
        ticks=[_tick(1.09, 1.11), _tick(1.08, 1.10)],
        results=[_result(PRICE_CHANGED), _result(10009, 1.08)],
    )
    with SyntiqMT5(adapter=adapter) as mt5:
        result = mt5.sell("EURUSD", 0.1, max_requote_retries=2)
    assert result.retcode == 10009
    assert [send["price"] for send in adapter.sends] == [1.09, 1.08]
    assert adapter.sends[-1]["type"] == int(OrderType.SELL)


def test_close_position_retries_with_fresh_quote() -> None:
    adapter = QuoteAdapter(
        ticks=[_tick(1.09, 1.11), _tick(1.08, 1.10)],
        results=[_result(REQUOTE), _result(10009, 1.08)],
        positions=(_position(),),
    )
    with SyntiqMT5(adapter=adapter) as mt5:
        result = mt5.close_position(5, max_requote_retries=1)
    assert result.retcode == 10009
    assert len(adapter.sends) == 2
    assert adapter.sends[0]["price"] == 1.09
    assert adapter.sends[1]["price"] == 1.08
    assert adapter.sends[0]["position"] == 5
    assert adapter.sends[1]["type"] == int(OrderType.SELL)


def test_close_position_never_retries_timeout() -> None:
    adapter = QuoteAdapter(
        ticks=[_tick(1.09, 1.11)],
        results=[_result(TIMEOUT)],
        positions=(_position(),),
    )
    with SyntiqMT5(adapter=adapter) as mt5:
        result = mt5.close_position(5, max_requote_retries=3)
    assert result.retcode == TIMEOUT
    assert len(adapter.sends) == 1


def test_negative_requote_retries_rejected() -> None:
    adapter = QuoteAdapter(ticks=[_tick(1.09, 1.11)], results=[_result(10009)])
    with (
        SyntiqMT5(adapter=adapter) as mt5,
        pytest.raises(ValueError, match="max_requote_retries"),
    ):
        mt5.buy("EURUSD", 0.1, max_requote_retries=-1)
    with pytest.raises(ValueError, match="max_requote_retries"):
        mt5.close_position(5, max_requote_retries=-1)


def test_transport_error_is_not_retried() -> None:
    class FailingAdapter(QuoteAdapter):
        def call(self, operation: str, /, *args: object, **kwargs: object):
            if operation == "order_send":
                raise MT5TransportError("order_send", -32000, "timeout")
            return super().call(operation, *args, **kwargs)

    adapter = FailingAdapter(ticks=[_tick(1.09, 1.11)], results=[_result(10009)])
    with SyntiqMT5(adapter=adapter) as mt5, pytest.raises(MT5TransportError):
        # Transport errors propagate unchanged; the session never retries them.
        mt5.buy("EURUSD", 0.1, max_requote_retries=3)
    assert adapter.sends == []
