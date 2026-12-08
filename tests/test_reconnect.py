"""v0.4.0 Task 3: opt-in auto-reconnect for read-only IPC-loss failures.

Reads recover transparently from ``-10004`` / ``-10005`` when
``auto_reconnect=True``; writes are never replayed.
"""

import pytest
from pydantic import SecretStr

from syntiq_mt5 import (
    LoginCredential,
    MT5CallError,
    PositionType,
    SyntiqMT5,
)
from syntiq_mt5.positions.models import Position
from syntiq_mt5.symbols.models import SymbolInfo, SymbolTick
from syntiq_mt5.testing import InMemoryAdapter

IPC_NONE = -10004
IPC_TIMEOUT = -10005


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
        digits=5,
        spread=10,
        spread_float=True,
        ticks_bookdepth=0,
        trade_calc_mode=0,
        trade_mode=4,
        start_time=0,
        expiration_time=0,
        trade_stops_level=0,
        trade_freeze_level=0,
        trade_exemode=2,
        swap_mode=1,
        swap_rollover3days=3,
        margin_hedged_use_leg=False,
        expiration_mode=0,
        filling_mode=1,
        order_mode=127,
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
        point=0.00001,
        trade_tick_value=1.0,
        trade_tick_value_profit=1.0,
        trade_tick_value_loss=1.0,
        trade_tick_size=0.00001,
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
        description="Euro vs US Dollar",
        exchange="",
        formula="",
        isin="",
        name="EURUSD",
        page="",
        path="",
    )


def _position() -> Position:
    return Position(
        ticket=7,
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


def _adapter() -> InMemoryAdapter:
    adapter = InMemoryAdapter()
    adapter.set_symbol(_symbol())
    adapter.set_positions(_position())
    adapter.set_ticks(
        "EURUSD",
        SymbolTick(
            time=0,
            bid=1.09,
            ask=1.11,
            last=1.10,
            volume=1,
            time_msc=0,
            flags=0,
            volume_real=1.0,
        ),
    )
    return adapter


def _ops(adapter: InMemoryAdapter) -> list[str]:
    return [call[0] for call in adapter.calls]


def test_read_recovers_from_ipc_loss() -> None:
    adapter = _adapter()
    with SyntiqMT5(adapter=adapter, auto_reconnect=True) as mt5:
        adapter.fail_next("positions_get", code=IPC_NONE, message="No IPC connection")
        positions = mt5.positions()
        assert len(positions) == 1
        assert mt5.connected is True
    ops = _ops(adapter)
    assert ops.count("positions_get") == 2
    assert "shutdown" in ops and "initialize" in ops


def test_read_recovers_from_ipc_timeout() -> None:
    adapter = _adapter()
    with SyntiqMT5(adapter=adapter, auto_reconnect=True) as mt5:
        adapter.fail_next("positions_get", code=IPC_TIMEOUT, message="IPC timeout")
        assert len(mt5.positions()) == 1


def test_read_failure_raises_when_auto_reconnect_disabled() -> None:
    adapter = _adapter()
    with SyntiqMT5(adapter=adapter) as mt5:
        adapter.fail_next("positions_get", code=IPC_NONE, message="No IPC connection")
        with pytest.raises(MT5CallError) as excinfo:
            mt5.positions()
    assert excinfo.value.code == IPC_NONE
    assert _ops(adapter).count("positions_get") == 1


def test_non_ipc_read_failure_is_not_retried() -> None:
    adapter = _adapter()
    with SyntiqMT5(adapter=adapter, auto_reconnect=True) as mt5:
        adapter.fail_next("positions_get", code=4006, message="symbol not found")
        with pytest.raises(MT5CallError) as excinfo:
            mt5.positions()
    assert excinfo.value.code == 4006
    assert _ops(adapter).count("positions_get") == 1


def test_order_send_never_reconnects_or_replays() -> None:
    adapter = _adapter()
    with SyntiqMT5(adapter=adapter, auto_reconnect=True) as mt5:
        adapter.fail_next("order_send", code=IPC_NONE, message="No IPC connection")
        with pytest.raises(MT5CallError) as excinfo:
            mt5.buy("EURUSD", 0.1)
    assert excinfo.value.code == IPC_NONE
    ops = _ops(adapter)
    assert ops.count("order_send") == 1, "writes must be at-most-once"
    # The only shutdown/initialize pair is the fixture's context entry/exit.
    assert ops.count("initialize") == 1
    assert ops.count("shutdown") == 1


def test_retries_are_bounded_by_reconnect_attempts() -> None:
    adapter = _adapter()
    with SyntiqMT5(adapter=adapter, auto_reconnect=True, reconnect_attempts=2) as mt5:
        adapter.fail_next("positions_get", code=IPC_NONE, message="No IPC connection")
        adapter.fail_next("positions_get", code=IPC_NONE, message="No IPC connection")
        assert len(mt5.positions()) == 1
    assert _ops(adapter).count("positions_get") == 3

    adapter = _adapter()
    with SyntiqMT5(adapter=adapter, auto_reconnect=True, reconnect_attempts=1) as mt5:
        adapter.fail_next("positions_get", code=IPC_NONE, message="No IPC connection")
        adapter.fail_next("positions_get", code=IPC_NONE, message="No IPC connection")
        with pytest.raises(MT5CallError):
            mt5.positions()
    assert _ops(adapter).count("positions_get") == 2


def test_reconnect_relogs_in_when_credentials_were_supplied() -> None:
    adapter = _adapter()
    credentials = LoginCredential(
        login=42, password=SecretStr("secret"), server="TestServer"
    )
    with SyntiqMT5(credentials, adapter=adapter, auto_reconnect=True) as mt5:
        adapter.fail_next("positions_get", code=IPC_NONE, message="No IPC connection")
        assert len(mt5.positions()) == 1
    ops = _ops(adapter)
    assert ops.count("login") == 1, "reconnect must re-authenticate the session"
    reconnect = ops[ops.index("positions_get") + 1 :]
    assert reconnect[:3] == ["shutdown", "initialize", "login"]


def test_negative_reconnect_attempts_rejected() -> None:
    with pytest.raises(ValueError, match="reconnect_attempts"):
        SyntiqMT5(adapter=_adapter(), reconnect_attempts=-1)
