"""Contract tests for the first-party ``InMemoryAdapter`` test double.

Exercises ``syntiq_mt5.testing.InMemoryAdapter``: state builders, call
recording, failure injection, and end-to-end trading through
``SyntiqMT5`` without a live terminal.
"""

from datetime import UTC, datetime

import pytest

from syntiq_mt5 import (
    AdapterReply,
    ErrorInfo,
    OrderFilling,
    PositionType,
    SyntiqMT5,
    TradeAction,
    TradeRequest,
    TradeResult,
)
from syntiq_mt5.account.models import AccountInfo
from syntiq_mt5.adapter import MT5Adapter
from syntiq_mt5.orders.models import TradeCheckResult
from syntiq_mt5.positions.models import Position
from syntiq_mt5.symbols.models import SymbolInfo, SymbolTick
from syntiq_mt5.terminal.models import TerminalInfo
from syntiq_mt5.testing import InMemoryAdapter


def _account() -> AccountInfo:
    return AccountInfo(
        login=123456,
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
        name="Test User",
        server="TestServer",
        currency="USD",
        company="Test Co",
    )


def _terminal() -> TerminalInfo:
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
        company="Test Co",
        name="MetaTrader 5",
        language="English",
        path="/terminal",
        data_path="/data",
        commondata_path="/common",
    )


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


def _position(ticket: int = 7, kind: PositionType = PositionType.BUY) -> Position:
    return Position(
        ticket=ticket,
        time=0,
        time_msc=0,
        time_update=0,
        time_update_msc=0,
        type=kind,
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


# ── protocol conformance ────────────────────────────────────────────────────


def test_inmemory_adapter_implements_mt5_adapter():
    adapter = InMemoryAdapter()
    assert isinstance(adapter, MT5Adapter)


def test_calls_are_recorded():
    adapter = InMemoryAdapter()
    adapter.call("initialize")
    adapter.call("symbol_info", "EURUSD")
    adapter.call("order_check", TradeRequest(action=TradeAction.DEAL))

    operations = [c[0] for c in adapter.calls]
    assert operations == ["initialize", "symbol_info", "order_check"]
    assert adapter.calls[1][1] == ("EURUSD",)


# ── state builders ─────────────────────────────────────────────────────────


def test_account_and_terminal_state():
    adapter = InMemoryAdapter()
    adapter.set_account(_account())
    adapter.set_terminal(_terminal())

    with SyntiqMT5(adapter=adapter) as mt5:
        assert mt5.account_info().login == 123456
        assert mt5.terminal_info().connected is True


def test_symbol_and_tick_state():
    adapter = InMemoryAdapter()
    adapter.set_symbol(_symbol())
    adapter.set_ticks("EURUSD", _tick())

    with SyntiqMT5(adapter=adapter) as mt5:
        info = mt5.symbol_info("EURUSD")
        tick = mt5.symbol_info_tick("EURUSD")
        assert info.name == "EURUSD"
        assert info.digits == 2
        assert tick.bid == 1.09
        assert tick.ask == 1.11


def test_positions_state():
    adapter = InMemoryAdapter()
    adapter.set_symbol(_symbol())
    adapter.set_positions(_position(1), _position(2, PositionType.SELL))

    with SyntiqMT5(adapter=adapter) as mt5:
        positions = mt5.positions()
        assert len(positions) == 2
        assert positions[0].ticket == 1
        assert positions[1].type == PositionType.SELL


# ── trade result / order check ─────────────────────────────────────────────


def test_set_trade_result_flow_through_order_send():
    adapter = InMemoryAdapter()
    adapter.set_symbol(_symbol())
    adapter.set_ticks("EURUSD", _tick())
    adapter.set_trade_result(
        TradeResult(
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
    )

    with SyntiqMT5(adapter=adapter) as mt5:
        result = mt5.buy("EURUSD", 0.1)

    assert result.retcode == 10009
    assert result.deal == 7
    order_send_calls = [c for c in adapter.calls if c[0] == "order_send"]
    assert len(order_send_calls) == 1


def test_order_check_returns_checked_result():
    adapter = InMemoryAdapter()
    adapter.set_trade_check_result(
        TradeCheckResult(
            retcode=0,
            balance=10_000.0,
            equity=10_000.0,
            profit=0.0,
            margin=0.0,
            margin_free=10_000.0,
            margin_level=0.0,
            comment="Done",
        )
    )

    with SyntiqMT5(adapter=adapter) as mt5:
        result = mt5.order_check(
            TradeRequest(action=TradeAction.DEAL, symbol="EURUSD", volume=0.1)
        )

    assert result.accepted is True
    assert result.balance == 10_000.0


# ── failure injection ──────────────────────────────────────────────────────


def test_fail_next_rejects_next_operation():
    adapter = InMemoryAdapter()
    adapter.set_symbol(_symbol())
    adapter.set_ticks("EURUSD", _tick())
    adapter.fail_next("order_send", code=10006, message="Invalid volume")

    with SyntiqMT5(adapter=adapter) as mt5, pytest.raises(Exception) as exc:
        mt5.buy("EURUSD", 0.1)

    assert exc.value.code == 10006
    assert "Invalid volume" in exc.value.message
    # Consumed after one use.
    adapter.set_trade_result(
        TradeResult(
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
    )
    with SyntiqMT5(adapter=adapter) as mt5:
        result = mt5.buy("EURUSD", 0.1)
    assert result.retcode == 10009


def test_fail_next_initialize_prevents_session():
    adapter = InMemoryAdapter()
    adapter.fail_next("initialize", code=1, message="terminal busy")

    with pytest.raises(Exception) as exc, SyntiqMT5(adapter=adapter):
        pass

    assert exc.value.code == 1


# ── typing surface ─────────────────────────────────────────────────────────


def test_adapter_reply_constructor_still_available():
    reply = AdapterReply(None, ErrorInfo(code=1, message="Success"), failed=False)
    assert reply.failed is False
    assert reply.error.code == 1
