"""v0.4.0 Task 2: universal UTC timestamp normalisation on returned models.

When ``server_offset`` is configured, broker server-clock timestamps (encoded
as UTC) are shifted back to true UTC on every returned model. With no offset,
models pass through unchanged, preserving the v0.3.0 pure-UTC contract.
"""

from datetime import UTC, datetime, timedelta

from syntiq_mt5 import PositionType, SyntiqMT5
from syntiq_mt5.history.models import Deal
from syntiq_mt5.market.candles import Candle
from syntiq_mt5.orders.models import Order
from syntiq_mt5.positions.models import Position
from syntiq_mt5.symbols.models import SymbolInfo
from syntiq_mt5.testing import InMemoryAdapter
from syntiq_mt5.ticks.models import Tick

OFFSET = timedelta(hours=2)
OFFSET_SECONDS = int(OFFSET.total_seconds())
BASE_TIME = 1_700_000_000  # arbitrary fixed instant, in broker server time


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
        time=BASE_TIME,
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


def _position(time: int, time_update: int = 0) -> Position:
    return Position(
        ticket=7,
        time=time,
        time_msc=time * 1000,
        time_update=time_update,
        time_update_msc=time_update * 1000,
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


def _order(time_setup: int, time_done: int) -> Order:
    return Order(
        ticket=11,
        time_setup=time_setup,
        time_setup_msc=time_setup * 1000,
        time_done=time_done,
        time_done_msc=time_done * 1000,
        time_expiration=0,
        type=0,
        type_time=0,
        type_filling=0,
        state=0,
        magic=0,
        position_id=0,
        position_by_id=0,
        reason=0,
        volume_initial=0.1,
        volume_current=0.1,
        price_open=1.10,
        sl=0.0,
        tp=0.0,
        price_current=1.10,
        price_stoplimit=0.0,
        symbol="EURUSD",
        comment="",
        external_id="",
    )


def _deal(time: int) -> Deal:
    return Deal(
        ticket=21,
        order=11,
        time=time,
        time_msc=time * 1000,
        type=0,
        entry=0,
        magic=0,
        position_id=7,
        reason=0,
        volume=0.1,
        price=1.10,
        commission=-0.5,
        swap=0.0,
        profit=10.0,
        fee=0.0,
        symbol="EURUSD",
        comment="",
        external_id="",
    )


def _candle(time: int) -> Candle:
    return Candle(
        time=time,
        open=1.10,
        high=1.11,
        low=1.09,
        close=1.10,
        tick_volume=100,
        spread=10,
        real_volume=0,
    )


def _tick(time: int) -> Tick:
    return Tick(
        time=time,
        bid=1.09,
        ask=1.11,
        last=1.10,
        volume=1,
        time_msc=time * 1000,
        flags=0,
        volume_real=1.0,
    )


def _adapter() -> InMemoryAdapter:
    adapter = InMemoryAdapter()
    adapter.set_symbol(_symbol())
    adapter.set_positions(_position(BASE_TIME + OFFSET_SECONDS))
    adapter.set_orders(_order(BASE_TIME + OFFSET_SECONDS, BASE_TIME + OFFSET_SECONDS))
    adapter.set_deals(_deal(BASE_TIME + OFFSET_SECONDS))
    adapter.set_candles(_candle(BASE_TIME + OFFSET_SECONDS))
    adapter.set_ticks_series(_tick(BASE_TIME + OFFSET_SECONDS))
    return adapter


def test_position_time_normalises_to_true_utc() -> None:
    before = int(datetime.now(UTC).timestamp())
    adapter = InMemoryAdapter()
    adapter.set_symbol(_symbol())
    # Opened 30 seconds ago in broker wall clock (UTC+2 encoded as UTC).
    adapter.set_positions(_position(before + OFFSET_SECONDS - 30))
    with SyntiqMT5(adapter=adapter, server_offset=OFFSET) as mt5:
        position = mt5.positions()[0]
    after = int(datetime.now(UTC).timestamp())
    assert before - 30 - 2 <= position.time <= after - 30 + 2
    elapsed = datetime.now(UTC).timestamp() - position.time
    assert 25 <= elapsed <= 40, "elapsed time must not drift by the broker offset"


def test_position_update_time_and_msc_normalised() -> None:
    adapter = InMemoryAdapter()
    adapter.set_symbol(_symbol())
    adapter.set_positions(
        _position(BASE_TIME + OFFSET_SECONDS, BASE_TIME + OFFSET_SECONDS)
    )
    with SyntiqMT5(adapter=adapter, server_offset=OFFSET) as mt5:
        position = mt5.positions()[0]
    assert position.time == BASE_TIME
    assert position.time_msc == BASE_TIME * 1000
    assert position.time_update == BASE_TIME
    assert position.time_update_msc == BASE_TIME * 1000


def test_order_times_normalised() -> None:
    with SyntiqMT5(adapter=_adapter(), server_offset=OFFSET) as mt5:
        order = mt5.orders_get()[0]
    assert order.time_setup == BASE_TIME
    assert order.time_setup_msc == BASE_TIME * 1000
    assert order.time_done == BASE_TIME
    assert order.time_done_msc == BASE_TIME * 1000


def test_deal_time_normalised() -> None:
    with SyntiqMT5(adapter=_adapter(), server_offset=OFFSET) as mt5:
        deal = mt5.history_deals_get(position=7)[0]
    assert deal.time == BASE_TIME
    assert deal.time_msc == BASE_TIME * 1000


def test_candle_time_normalised() -> None:
    with SyntiqMT5(adapter=_adapter(), server_offset=OFFSET) as mt5:
        candles = mt5.candles("EURUSD", 16385, 10)
    assert candles[0].time == BASE_TIME


def test_tick_time_normalised() -> None:
    with SyntiqMT5(adapter=_adapter(), server_offset=OFFSET) as mt5:
        ticks = mt5.copy_ticks_from("EURUSD", datetime(2026, 1, 1, tzinfo=UTC), 10, 0)
    assert ticks[0].time == BASE_TIME
    assert ticks[0].time_msc == BASE_TIME * 1000


def test_no_offset_leaves_timestamps_untouched() -> None:
    with SyntiqMT5(adapter=_adapter()) as mt5:
        position = mt5.positions()[0]
        order = mt5.orders_get()[0]
        deal = mt5.history_deals_get(position=7)[0]
        candle = mt5.candles("EURUSD", 16385, 10)[0]
        tick = mt5.copy_ticks_from("EURUSD", datetime(2026, 1, 1, tzinfo=UTC), 10, 0)[0]
    expected = BASE_TIME + OFFSET_SECONDS
    assert position.time == expected
    assert order.time_setup == expected
    assert deal.time == expected
    assert candle.time == expected
    assert tick.time == expected
