"""T4/T5 execution safety guard tests (red phase).

Exercises ``validate_request_finiteness`` and ``normalize_trade_request`` from
``syntiq_mt5._internal.trading`` plus the finiteness guard wired into
``SyntiqMT5.order_send`` / ``order_check``.

All doubles are hand-built stubs; no real MT5 terminal is involved.
"""

from collections import defaultdict
from types import SimpleNamespace

import pytest

from syntiq_mt5 import (
    AdapterReply,
    ErrorInfo,
    OrderFilling,
    OrderType,
    SyntiqMT5,
    TradeAction,
    TradeRequest,
)
from syntiq_mt5._internal.trading import (
    TradeRequestError,
    normalize_trade_request,
    validate_request_finiteness,
)
from syntiq_mt5.adapter import MT5Adapter
from syntiq_mt5.symbols.models import SymbolInfo

# ── stubs ──────────────────────────────────────────────────────────────────


class FakeAdapter(MT5Adapter):
    """Deterministic MT5Adapter stand-in recording every call."""

    def __init__(self, **responses):
        self.responses = defaultdict(
            list, {name: list(values) for name, values in responses.items()}
        )
        self.calls = []

    def call(self, operation, /, *args, **kwargs):
        self.calls.append((operation, args, kwargs))
        value = self.responses[operation].pop(0) if self.responses[operation] else None
        if isinstance(value, AdapterReply):
            return value
        return AdapterReply(value, ErrorInfo(code=1, message="Success"))


def adapter(**responses):
    return FakeAdapter(initialize=[True], shutdown=[None], **responses)


# ── request / symbol stubs ─────────────────────────────────────────────────


def make_request(**overrides):
    """TradeRequest in the spec's default shape: DEAL / BUY / FOK."""
    data = dict(
        action=TradeAction.DEAL,
        symbol="EURUSD",
        volume=0.1,
        type=OrderType.BUY,
        type_filling=OrderFilling.FOK,
        price=1.1,
        stoplimit=0.0,
        sl=0.0,
        tp=0.0,
    )
    data.update(overrides)
    return TradeRequest(**data)


def make_symbol_info(**overrides):
    """Complete SymbolInfo; tests override the fields they probe."""
    fields = dict(
        name="EURUSD",
        description="Euro vs US Dollar",
        digits=2,
        point=0.0001,
        spread=10,
        bid=1.09,
        ask=1.11,
        trade_tick_size=0.01,
        volume_min=0.01,
        volume_max=100.0,
        volume_step=0.01,
        filling_mode=0,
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
        order_mode=0,
        order_gtc_mode=0,
        option_mode=0,
        option_right=0,
        bidhigh=1.09,
        bidlow=1.09,
        askhigh=1.11,
        asklow=1.11,
        last=1.10,
        lasthigh=1.10,
        lastlow=1.10,
        volume_real=0.0,
        volumehigh_real=0.0,
        volumelow_real=0.0,
        option_strike=0.0,
        trade_tick_value=1.0,
        trade_tick_value_profit=1.0,
        trade_tick_value_loss=1.0,
        trade_contract_size=100000.0,
        trade_accrued_interest=0.0,
        trade_face_value=0.0,
        trade_liquidity_rate=0.0,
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
        page="",
        path="",
    )
    fields.update(overrides)
    return SymbolInfo(**fields)


def _trade_result_payload():
    return SimpleNamespace(
        retcode=10009,
        deal=7,
        order=8,
        volume=0.1,
        price=1.1,
        bid=1.09,
        ask=1.11,
        comment="Done",
        request_id=11,
        retcode_external=0,
        request=None,
    )


def _trade_check_result_payload():
    return SimpleNamespace(
        retcode=0,
        balance=10_000.0,
        equity=10_000.0,
        profit=0.0,
        margin=0.0,
        margin_free=10_000.0,
        margin_level=0.0,
        comment="Done",
        request=None,
    )


# ── T4: validate_request_finiteness ──────────────────────────────────────


def test_validate_rejects_nan_price():
    request = make_request(price=float("nan"))
    with pytest.raises(TradeRequestError):
        validate_request_finiteness(request)


def test_validate_rejects_inf_volume():
    request = make_request(volume=float("inf"))
    with pytest.raises(TradeRequestError):
        validate_request_finiteness(request)


def test_validate_rejects_neg_inf_sl():
    request = make_request(sl=float("-inf"))
    with pytest.raises(TradeRequestError):
        validate_request_finiteness(request)


def test_validate_rejects_inf_stoplimit():
    request = make_request(stoplimit=float("inf"))
    with pytest.raises(TradeRequestError):
        validate_request_finiteness(request)


def test_validate_rejects_inf_tp():
    request = make_request(tp=float("inf"))
    with pytest.raises(TradeRequestError):
        validate_request_finiteness(request)


def test_validate_rejects_nan_price_is_value_error():
    request = make_request(price=float("nan"))
    with pytest.raises(ValueError):
        validate_request_finiteness(request)


def test_validate_accepts_finite_request():
    request = make_request()
    validate_request_finiteness(request)  # does not raise


def test_trade_request_error_subclasses_value_error():
    assert issubclass(TradeRequestError, ValueError)


# ── T4: session wiring ─────────────────────────────────────────────────────


def test_order_send_rejects_nan_price_before_adapter():
    fake = adapter(order_send=[_trade_result_payload()])
    request = make_request(price=float("nan"))

    with SyntiqMT5(adapter=fake) as mt5, pytest.raises(TradeRequestError):
        mt5.order_send(request)

    assert [c for c in fake.calls if c[0] == "order_send"] == []


def test_order_check_rejects_nan_volume_before_adapter():
    fake = adapter(order_check=[_trade_check_result_payload()])
    request = make_request(volume=float("nan"))

    with SyntiqMT5(adapter=fake) as mt5, pytest.raises(TradeRequestError):
        mt5.order_check(request)

    assert [c for c in fake.calls if c[0] == "order_check"] == []


def test_order_send_valid_passes_to_adapter_once():
    fake = adapter(order_send=[_trade_result_payload()])
    request = make_request()

    with SyntiqMT5(adapter=fake) as mt5:
        result = mt5.order_send(request)

    order_send_calls = [c for c in fake.calls if c[0] == "order_send"]
    assert len(order_send_calls) == 1
    assert result.price == 1.1


# ── T5: normalize_trade_request ────────────────────────────────────────────


def test_volume_below_min_rejected():
    info = make_symbol_info(volume_min=0.1)
    request = make_request(volume=0.01)
    with pytest.raises(TradeRequestError):
        normalize_trade_request(request, info)


def test_volume_above_max_rejected():
    info = make_symbol_info(volume_max=50.0)
    request = make_request(volume=100.0)
    with pytest.raises(TradeRequestError):
        normalize_trade_request(request, info)


def test_volume_off_step_rejected():
    info = make_symbol_info(volume_min=0.01, volume_max=100.0, volume_step=0.01)
    request = make_request(volume=0.015)
    with pytest.raises(TradeRequestError):
        normalize_trade_request(request, info)


def test_volume_in_bounds_on_step_preserved():
    info = make_symbol_info(volume_min=0.01, volume_max=100.0, volume_step=0.01)
    request = make_request(volume=0.1)
    result = normalize_trade_request(request, info)
    assert result.volume == 0.1


def test_price_snapped_to_tick_size():
    info = make_symbol_info(trade_tick_size=0.01)
    request = make_request(price=1.129)
    result = normalize_trade_request(request, info)
    assert result.price == pytest.approx(1.13)


def test_price_rounded_to_digits_when_tick_size_zero():
    info = make_symbol_info(trade_tick_size=0.0, digits=2)
    request = make_request(price=1.12345)
    result = normalize_trade_request(request, info)
    assert result.price == pytest.approx(1.12)


def test_sl_tp_zero_preserved():
    info = make_symbol_info()
    request = make_request(sl=0.0, tp=0.0)
    result = normalize_trade_request(request, info)
    assert result.sl == 0.0
    assert result.tp == 0.0


def test_nonzero_sl_tp_accepted():
    info = make_symbol_info(trade_tick_size=0.01)
    request = make_request(sl=1.053, tp=1.157)
    result = normalize_trade_request(request, info)
    assert result.sl == pytest.approx(1.05)
    assert result.tp == pytest.approx(1.16)


def test_filling_none_fok_with_ioc_bit_resolves_ioc():
    info = make_symbol_info(filling_mode=int(OrderFilling.IOC))
    request = make_request()  # type_filling defaults to FOK
    result = normalize_trade_request(request, info)
    assert result.type_filling == OrderFilling.IOC


def test_filling_none_fok_with_empty_mask_resolves_fok():
    info = make_symbol_info(filling_mode=0)
    request = make_request()  # type_filling defaults to FOK
    result = normalize_trade_request(request, info)
    assert result.type_filling == OrderFilling.FOK


def test_filling_none_fok_with_return_only_resolves_return():
    info = make_symbol_info(filling_mode=int(OrderFilling.RETURN))
    request = make_request()  # type_filling defaults to FOK
    result = normalize_trade_request(request, info)
    assert result.type_filling == OrderFilling.RETURN


def test_filling_none_fok_with_ioc_and_return_mask_prefers_ioc():
    info = make_symbol_info(
        filling_mode=int(OrderFilling.IOC) | int(OrderFilling.RETURN)
    )
    request = make_request()  # type_filling defaults to FOK
    result = normalize_trade_request(request, info)
    assert result.type_filling == OrderFilling.IOC


def test_filling_none_non_fok_request_preserved():
    info = make_symbol_info(filling_mode=0)
    request = make_request(type_filling=OrderFilling.IOC)
    result = normalize_trade_request(request, info)
    assert result.type_filling == OrderFilling.IOC


def test_explicit_filling_kept_regardless_of_info():
    info = make_symbol_info(filling_mode=int(OrderFilling.RETURN))
    request = make_request()  # type_filling defaults to FOK
    result = normalize_trade_request(request, info, filling=OrderFilling.IOC)
    assert result.type_filling == OrderFilling.IOC
