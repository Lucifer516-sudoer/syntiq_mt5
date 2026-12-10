"""Workstream A tests: IANA ``server_timezone`` broker clock.

Zone mode converts every broker timestamp with the offset in effect at that
timestamp, so ranges crossing DST transitions stay correct. Fixed-offset mode
keeps its v0.4.0 behaviour. ``symbol_info_tick`` stays raw in every mode.
"""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

import syntiq_mt5._internal.clock as clock_module
import syntiq_mt5.session as session_module
from syntiq_mt5 import MT5, SyntiqMT5
from syntiq_mt5.constants import TIMEFRAME_H1
from syntiq_mt5.errors import MT5StateError
from syntiq_mt5.market.candles import Candle
from syntiq_mt5.symbols.models import SymbolTick
from syntiq_mt5.testing import InMemoryAdapter

ATHENS = ZoneInfo("Europe/Athens")
FIXED_NOW = datetime(2026, 6, 15, 10, 0, 0, tzinfo=UTC)


class _FrozenDateTime(datetime):
    """Deterministic ``datetime`` stand-in (patched into a module)."""

    _fixed: datetime | None = None

    @classmethod
    def now(cls, tz=None):
        if cls._fixed is None:
            return super().now(tz)
        return cls._fixed.astimezone(tz) if tz is not None else cls._fixed


def _patch_session_now(monkeypatch: pytest.MonkeyPatch) -> None:
    _FrozenDateTime._fixed = FIXED_NOW
    monkeypatch.setattr(session_module, "datetime", _FrozenDateTime)


def _wall(year: int, month: int, day: int, hour: int, minute: int = 0) -> int:
    """Epoch whose UTC fields are the given broker wall-clock fields."""
    return int(datetime(year, month, day, hour, minute, tzinfo=UTC).timestamp())


def _candle(wall_epoch: int) -> Candle:
    return Candle(
        time=wall_epoch, open=1.0, high=1.0, low=1.0, close=1.0, tick_volume=1
    )


def _tick(server_seconds: int) -> SymbolTick:
    return SymbolTick(
        time=server_seconds,
        bid=1.0,
        ask=1.1,
        last=1.0,
        volume=0,
        time_msc=0,
        flags=0,
        volume_real=0.0,
    )


def _find_call(adapter: InMemoryAdapter, operation: str):
    matches = [call for call in adapter.calls if call[0] == operation]
    assert len(matches) == 1, f"expected one {operation!r} call, got {matches!r}"
    return matches[0]


# ── Constructor validation and properties ────────────────────────────────


def test_offset_and_timezone_are_mutually_exclusive():
    with pytest.raises(ValueError, match="only one of server_offset"):
        SyntiqMT5(server_offset=timedelta(hours=2), server_timezone="Europe/Athens")


def test_unknown_timezone_raises_value_error():
    with pytest.raises(ValueError, match="unknown server_timezone"):
        SyntiqMT5(server_timezone="Not/AZone")


def test_empty_timezone_raises_value_error():
    with pytest.raises(ValueError, match="non-empty"):
        SyntiqMT5(server_timezone="")


def test_timezone_property_and_offset_default():
    mt5 = SyntiqMT5(server_timezone="Europe/Athens")
    assert mt5.server_timezone == ATHENS
    assert mt5.server_offset is None
    assert mt5._server_offset is None


def test_fixed_offset_property_and_timezone_default():
    offset = timedelta(hours=2)
    mt5 = SyntiqMT5(server_offset=offset)
    assert mt5.server_offset == offset
    assert mt5.server_timezone is None


def test_no_clock_properties_default_to_none():
    mt5 = SyntiqMT5()
    assert mt5.server_offset is None
    assert mt5.server_timezone is None


# ── Per-timestamp zone normalisation ─────────────────────────────────────


def test_zone_candles_spring_forward_per_timestamp():
    adapter = InMemoryAdapter()
    # Athens springs forward 2026-03-29 03:00 -> 04:00 (+2 -> +3).
    adapter.set_candles(
        _candle(_wall(2026, 3, 29, 1, 30)), _candle(_wall(2026, 3, 29, 4, 30))
    )
    with MT5(adapter=adapter, server_timezone=ATHENS) as mt5:
        candles = mt5.copy_rates_range(
            "EURUSD",
            TIMEFRAME_H1,
            datetime(2026, 3, 28, tzinfo=UTC),
            datetime(2026, 3, 30, tzinfo=UTC),
        )
    assert [c.time for c in candles] == [
        int(datetime(2026, 3, 29, 1, 30, tzinfo=ATHENS).timestamp()),
        int(datetime(2026, 3, 29, 4, 30, tzinfo=ATHENS).timestamp()),
    ]


def test_zone_candles_fall_back_per_timestamp():
    adapter = InMemoryAdapter()
    # Athens falls back 2026-10-25 04:00 -> 03:00 (+3 -> +2); 02:30 is the
    # repeated hour and fold=0 (first occurrence, +3) is the documented rule.
    adapter.set_candles(
        _candle(_wall(2026, 10, 25, 2, 30)), _candle(_wall(2026, 10, 25, 4, 30))
    )
    with MT5(adapter=adapter, server_timezone=ATHENS) as mt5:
        candles = mt5.copy_rates_range(
            "EURUSD",
            TIMEFRAME_H1,
            datetime(2026, 10, 24, tzinfo=UTC),
            datetime(2026, 10, 26, tzinfo=UTC),
        )
    assert [c.time for c in candles] == [
        int(datetime(2026, 10, 25, 2, 30, tzinfo=ATHENS).timestamp()),
        int(datetime(2026, 10, 25, 4, 30, tzinfo=ATHENS).timestamp()),
    ]


def test_zone_half_hour_offset_kolkata():
    adapter = InMemoryAdapter()
    adapter.set_candles(_candle(_wall(2026, 6, 15, 12, 0)))
    with MT5(adapter=adapter, server_timezone="Asia/Kolkata") as mt5:
        candles = mt5.candles("EURUSD", TIMEFRAME_H1, 1)
    assert candles[0].time == int(datetime(2026, 6, 15, 6, 30, tzinfo=UTC).timestamp())


def test_symbol_info_tick_stays_raw_in_zone_mode():
    adapter = InMemoryAdapter()
    wall = _wall(2026, 7, 15, 13, 0)
    adapter.set_ticks("EURUSD", _tick(wall))
    with MT5(adapter=adapter, server_timezone=ATHENS) as mt5:
        tick = mt5.symbol_info_tick("EURUSD")
    assert tick.time == wall


def test_zone_server_now_uses_zone_wall_clock(monkeypatch: pytest.MonkeyPatch):
    _FrozenDateTime._fixed = datetime(2026, 7, 15, 10, 0, 0, tzinfo=UTC)
    monkeypatch.setattr(clock_module, "datetime", _FrozenDateTime)
    with MT5(adapter=InMemoryAdapter(), server_timezone=ATHENS) as mt5:
        assert mt5.server_now() == datetime(2026, 7, 15, 13, 0, 0, tzinfo=UTC)


# ── Query-boundary conversion (rates + history) ──────────────────────────


def test_zone_copy_rates_range_boundaries_winter_and_summer():
    adapter = InMemoryAdapter()
    with MT5(adapter=adapter, server_timezone=ATHENS) as mt5:
        mt5.copy_rates_range(
            "EURUSD",
            TIMEFRAME_H1,
            datetime(2026, 1, 15, 10, tzinfo=UTC),
            datetime(2026, 1, 15, 11, tzinfo=UTC),
        )
        mt5.copy_rates_range(
            "EURUSD",
            TIMEFRAME_H1,
            datetime(2026, 7, 15, 10, tzinfo=UTC),
            datetime(2026, 7, 15, 11, tzinfo=UTC),
        )
    ranges = [call for call in adapter.calls if call[0] == "copy_rates_range"]
    assert ranges[0][1][2:] == (
        datetime(2026, 1, 15, 12, tzinfo=UTC),
        datetime(2026, 1, 15, 13, tzinfo=UTC),
    )
    assert ranges[1][1][2:] == (
        datetime(2026, 7, 15, 13, tzinfo=UTC),
        datetime(2026, 7, 15, 14, tzinfo=UTC),
    )


def test_history_range_inputs_shifted_to_server_time_fixed_offset():
    adapter = InMemoryAdapter()
    start = datetime(2026, 6, 14, 10, tzinfo=UTC)
    end = datetime(2026, 6, 15, 10, tzinfo=UTC)
    with MT5(adapter=adapter, server_offset=timedelta(hours=2)) as mt5:
        mt5.history_deals_get(date_from=start, date_to=end)
    _op, args, kwargs = _find_call(adapter, "history_deals_get")
    assert args == (start + timedelta(hours=2), end + timedelta(hours=2))
    assert kwargs == {}


def test_history_range_inputs_shifted_to_server_time_zone_mode():
    adapter = InMemoryAdapter()
    start = datetime(2026, 7, 14, 10, tzinfo=UTC)
    end = datetime(2026, 7, 15, 10, tzinfo=UTC)
    with MT5(adapter=adapter, server_timezone=ATHENS) as mt5:
        mt5.history_orders_get(date_from=start, date_to=end)
    _op, args, _kwargs = _find_call(adapter, "history_orders_get")
    assert args == (start + timedelta(hours=3), end + timedelta(hours=3))


def test_history_naive_range_rejected_before_adapter_call():
    adapter = InMemoryAdapter()
    with (
        MT5(adapter=adapter, server_offset=timedelta(hours=2)) as mt5,
        pytest.raises(ValueError, match="timezone-aware"),
    ):
        mt5.history_deals_get(
            date_from=datetime(2026, 6, 14), date_to=datetime(2026, 6, 15)
        )
    assert all(call[0] != "history_deals_get" for call in adapter.calls)


def test_history_ticket_query_unchanged_by_clock():
    adapter = InMemoryAdapter()
    with MT5(adapter=adapter, server_timezone=ATHENS) as mt5:
        mt5.history_deals_get(ticket=42)
    _op, args, kwargs = _find_call(adapter, "history_deals_get")
    assert args == ()
    assert kwargs == {"ticket": 42}


# ── Explicit refresh ─────────────────────────────────────────────────────


def test_refresh_server_offset_updates_fixed_offset(monkeypatch: pytest.MonkeyPatch):
    _patch_session_now(monkeypatch)
    adapter = InMemoryAdapter()
    adapter.set_ticks(
        "EURUSD", _tick(int((FIXED_NOW + timedelta(hours=3)).timestamp()))
    )
    with MT5(adapter=adapter, server_offset=timedelta(hours=2)) as mt5:
        assert mt5.refresh_server_offset("EURUSD") == timedelta(hours=3)
        assert mt5.server_offset == timedelta(hours=3)
        assert mt5._server_offset == timedelta(hours=3)


def test_refresh_server_offset_detection_failure_keeps_old_offset(
    monkeypatch: pytest.MonkeyPatch,
):
    _patch_session_now(monkeypatch)
    adapter = InMemoryAdapter()
    adapter.set_ticks(
        "EURUSD", _tick(int((FIXED_NOW + timedelta(minutes=17)).timestamp()))
    )
    with MT5(adapter=adapter, server_offset=timedelta(hours=2)) as mt5:
        with pytest.raises(MT5StateError, match="could not detect"):
            mt5.refresh_server_offset("EURUSD")
        assert mt5.server_offset == timedelta(hours=2)


def test_refresh_server_offset_raises_in_zone_mode():
    with (
        MT5(adapter=InMemoryAdapter(), server_timezone=ATHENS) as mt5,
        pytest.raises(MT5StateError, match="server_timezone"),
    ):
        mt5.refresh_server_offset("EURUSD")


def test_refresh_server_offset_raises_without_fixed_offset():
    with (
        MT5(adapter=InMemoryAdapter()) as mt5,
        pytest.raises(MT5StateError, match="no fixed server_offset"),
    ):
        mt5.refresh_server_offset("EURUSD")


def test_refresh_server_offset_requires_active_session():
    session = SyntiqMT5(adapter=InMemoryAdapter(), server_offset=timedelta(hours=2))
    with pytest.raises(MT5StateError):
        session.refresh_server_offset("EURUSD")
