"""High-level execution helper tests (buy/sell/close_position/close_all).

Drives ``SyntiqMT5`` through ``InMemoryAdapter`` so no live terminal is
required.  Asserts the exact ``order_send`` payloads the helpers produce and
that ``close_all`` scopes itself by ``magic``.
"""

from datetime import UTC, datetime

import pytest

from syntiq_mt5 import (
    OrderFilling,
    OrderType,
    PositionType,
    SyntiqMT5,
    TradeResult,
)
from syntiq_mt5.positions.models import Position
from syntiq_mt5.symbols.models import SymbolInfo, SymbolTick
from syntiq_mt5.testing import InMemoryAdapter


def _symbol() -> SymbolInfo:
    return SymbolInfo(
        custom=False,
        chart_mode=0,
        select=True,
        visible=True,
        session_deals=0,
        session_buy_orders=0,
        session_sell_orders=0,
        volume=0,
        volumehigh=0,
        volumelow=0,
        time=0,
        digits=2,
        spread=10,
        spread_float=False,
        ticks_bookdepth=0,
        trade_calc_mode=0,
        trade_mode=0,
        start_time=0,
        expiration_time=0,
        trade_stops_level=0,
        trade_freeze_level=0,
        trade_exemode=0,
        swap_mode=0,
        swap_rollover3days=0,
        margin_hedged_use_leg=False,
        expiration_mode=0,
        filling_mode=int(OrderFilling.IOC),
        order_mode=0,
        order_gtc_mode=0,
        option_mode=0,
        option_right=0,
        bid=1.09,
        bidhigh=1.09,
        bidlow=1.09,
        ask=1.11,
        askhigh=1.11,
        asklow=1.11,
        last=1.10,
        lasthigh=1.10,
        lastlow=1.10,
        volume_real=0.0,
        volumehigh_real=0.0,
        volumelow_real=0.0,
        option_strike=0.0,
        point=0.0001,
        trade_tick_value=1.0,
        trade_tick_value_profit=1.0,
        trade_tick_value_loss=1.0,
        trade_tick_size=0.01,
        trade_contract_size=100000.0,
        trade_accrued_interest=0.0,
        trade_face_value=0.0,
        trade_liquidity_rate=0.0,
        volume_min=0.01,
        volume_max=100.0,
        volume_step=0.01,
        volume_limit=0.0,
        swap_long=0.0,
        swap_short=0.0,
        margin_initial=0.0,
        margin_maintenance=0.0,
        session_volume=0.0,
        session_turnover=0.0,
        session_interest=0.0,
        session_buy_orders_volume=0.0,
        session_sell_orders_volume=0.0,
        session_open=0.0,
        session_close=0.0,
        session_aw=0.0,
        session_price_settlement=0.0,
        session_price_limit_min=0.0,
        session_price_limit_max=0.0,
        margin_hedged=0.0,
        price_change=0.0,
        price_volatility=0.0,
        price_theoretical=0.0,
        price_greeks_delta=0.0,
        price_greeks_theta=0.0,
        price_greeks_gamma=0.0,
        price_greeks_vega=0.0,
        price_greeks_rho=0.0,
        price_greeks_omega=0.0,
        price_sensitivity=0.0,
        basis="",
        category="",
        currency_base="USD",
        currency_profit="USD",
        currency_margin="USD",
        bank="",
        exchange="",
        formula="",
        isin="",
        name="EURUSD",
        description="Euro vs US Dollar",
        page="",
        path="",
    )


def _tick() -> SymbolTick:
    return SymbolTick(
        time=int(datetime.now(UTC).timestamp()),
        bid=1.09,
        ask=1.11,
        last=1.10,
        volume=100,
        time_msc=0,
        flags=0,
        volume_real=100.0,
    )


def _result() -> TradeResult:
    return TradeResult(
        retcode=10009,
        deal=7,
        order=8,
        volume=0.1,
        price=1.11,
        bid=1.09,
        ask=1.11,
        comment="Done",
        request_id=11,
        retcode_external=0,
    )


def _session() -> tuple[SyntiqMT5, InMemoryAdapter]:
    adapter = InMemoryAdapter()
    adapter.set_symbol(_symbol())
    adapter.set_ticks("EURUSD", _tick())
    adapter.set_trade_result(_result())
    return SyntiqMT5(adapter=adapter), adapter


def _last_order_send(adapter: InMemoryAdapter) -> dict:
    calls = [c for c in adapter.calls if c[0] == "order_send"]
    assert calls, "no order_send call was made"
    return calls[-1][1][0]


def test_buy_uses_ask_and_wires_sl_tp_zero():
    mt5, adapter = _session()
    with mt5:
        result = mt5.buy("EURUSD", 0.1, sl=None, tp=None)

    assert result.retcode == 10009
    req = _last_order_send(adapter)
    assert req["type"] == int(OrderType.BUY)
    assert req["price"] == pytest.approx(1.11)  # ask
    assert req["sl"] == 0.0
    assert req["tp"] == 0.0
    assert req["symbol"] == "EURUSD"
    assert req["volume"] == 0.1


def test_sell_uses_bid_and_wires_sl_tp_zero():
    mt5, adapter = _session()
    with mt5:
        result = mt5.sell("EURUSD", 0.1, sl=1.05, tp=1.20)

    assert result.retcode == 10009
    req = _last_order_send(adapter)
    assert req["type"] == int(OrderType.SELL)
    assert req["price"] == pytest.approx(1.09)  # bid
    assert req["sl"] == pytest.approx(1.05)
    assert req["tp"] == pytest.approx(1.20)


def test_buy_auto_resolves_filling_from_symbol_info():
    mt5, adapter = _session()
    with mt5:
        mt5.buy("EURUSD", 0.1)

    req = _last_order_send(adapter)
    # Symbol filling_mode == IOC, default FOK -> auto-resolved to IOC.
    assert req["type_filling"] == int(OrderFilling.IOC)


def test_buy_explicit_filling_preserved():
    mt5, adapter = _session()
    with mt5:
        mt5.buy("EURUSD", 0.1, filling=OrderFilling.RETURN)

    req = _last_order_send(adapter)
    assert req["type_filling"] == int(OrderFilling.RETURN)


def test_close_position_buy_sends_opposing_sell_at_bid():
    mt5, adapter = _session()
    adapter.set_positions(
        Position(
            ticket=101,
            time=0,
            time_msc=0,
            time_update=0,
            time_update_msc=0,
            type=PositionType.BUY,
            magic=0,
            identifier=0,
            volume=0.1,
            price_open=1.10,
            sl=0.0,
            tp=0.0,
            price_current=1.11,
            symbol="EURUSD",
            comment="",
            external_id="",
            digits=2,
            point=0.0001,
        )
    )
    with mt5:
        result = mt5.close_position(101)

    assert result.retcode == 10009
    req = _last_order_send(adapter)
    assert req["type"] == int(OrderType.SELL)  # opposing
    assert req["position"] == 101
    assert req["volume"] == 0.1
    assert req["price"] == pytest.approx(1.09)  # bid to close a buy
    assert req["sl"] == 0.0
    assert req["tp"] == 0.0


def test_close_position_sell_sends_opposing_buy_at_ask():
    mt5, adapter = _session()
    adapter.set_positions(
        Position(
            ticket=102,
            time=0,
            time_msc=0,
            time_update=0,
            time_update_msc=0,
            type=PositionType.SELL,
            magic=0,
            identifier=0,
            volume=0.2,
            price_open=1.12,
            sl=0.0,
            tp=0.0,
            price_current=1.11,
            symbol="EURUSD",
            comment="",
            external_id="",
            digits=2,
            point=0.0001,
        )
    )
    with mt5:
        mt5.close_position(102)

    req = _last_order_send(adapter)
    assert req["type"] == int(OrderType.BUY)  # opposing
    assert req["position"] == 102
    assert req["price"] == pytest.approx(1.11)  # ask to close a sell


def test_close_position_unknown_ticket_raises():
    mt5, adapter = _session()
    adapter.set_positions()
    with mt5, pytest.raises(ValueError, match="position 999 not found"):
        mt5.close_position(999)


def test_close_all_closes_only_matching_magic():
    mt5, adapter = _session()
    adapter.set_positions(
        Position(
            ticket=201,
            time=0,
            time_msc=0,
            time_update=0,
            time_update_msc=0,
            type=PositionType.BUY,
            magic=7,
            identifier=0,
            volume=0.1,
            price_open=1.10,
            sl=0.0,
            tp=0.0,
            price_current=1.11,
            symbol="EURUSD",
            comment="",
            external_id="",
            digits=2,
            point=0.0001,
        ),
        Position(
            ticket=202,
            time=0,
            time_msc=0,
            time_update=0,
            time_update_msc=0,
            type=PositionType.BUY,
            magic=7,
            identifier=0,
            volume=0.2,
            price_open=1.10,
            sl=0.0,
            tp=0.0,
            price_current=1.11,
            symbol="EURUSD",
            comment="",
            external_id="",
            digits=2,
            point=0.0001,
        ),
        Position(
            ticket=203,
            time=0,
            time_msc=0,
            time_update=0,
            time_update_msc=0,
            type=PositionType.BUY,
            magic=99,
            identifier=0,
            volume=0.3,
            price_open=1.10,
            sl=0.0,
            tp=0.0,
            price_current=1.11,
            symbol="EURUSD",
            comment="",
            external_id="",
            digits=2,
            point=0.0001,
        ),
    )
    with mt5:
        results = mt5.close_all(magic=7)

    assert len(results) == 2
    send_calls = [c for c in adapter.calls if c[0] == "order_send"]
    assert len(send_calls) == 2
    tickets = sorted(c[1][0]["position"] for c in send_calls)
    assert tickets == [201, 202]
    # magic 99 position must not be touched.
    assert all(c[1][0]["position"] != 203 for c in send_calls)


def test_close_all_empty_when_no_match():
    mt5, adapter = _session()
    adapter.set_positions(
        Position(
            ticket=301,
            time=0,
            time_msc=0,
            time_update=0,
            time_update_msc=0,
            type=PositionType.BUY,
            magic=1,
            identifier=0,
            volume=0.1,
            price_open=1.10,
            sl=0.0,
            tp=0.0,
            price_current=1.11,
            symbol="EURUSD",
            comment="",
            external_id="",
            digits=2,
            point=0.0001,
        ),
    )
    with mt5:
        results = mt5.close_all(magic=2)

    assert results == ()
    assert not [c for c in adapter.calls if c[0] == "order_send"]


def test_close_all_requires_magic_keyword():
    mt5, _ = _session()
    with mt5, pytest.raises(TypeError):
        mt5.close_all()  # type: ignore[call-arg]  magic is required
