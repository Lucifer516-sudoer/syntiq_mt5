"""v0.4.0 Task 4: ``copy_rates_chunked`` and ``resolve_symbol``."""

from datetime import UTC, datetime, timedelta

import pytest
from _helpers import symbol_info

from syntiq_mt5 import AdapterReply, ErrorInfo, MT5CallError, SyntiqMT5
from syntiq_mt5.market.candles import Candle
from syntiq_mt5.testing import InMemoryAdapter

BASE = datetime(2026, 3, 2, tzinfo=UTC)  # a Monday
SUCCESS = ErrorInfo(code=1, message="Success")


def _candle(day: int) -> Candle:
    return Candle(
        time=int((BASE + timedelta(days=day)).timestamp()),
        open=1.10,
        high=1.11,
        low=1.09,
        close=1.10,
        tick_volume=100,
        spread=10,
        real_volume=0,
    )


class RangeAdapter:
    """Adapter that filters ``copy_rates_range`` by the requested window."""

    def __init__(self, candles: tuple[Candle, ...]) -> None:
        self._candles = candles
        self.calls: list[tuple[str, tuple[object, ...]]] = []
        self.selected: list[str] = []

    def call(self, operation: str, /, *args: object, **kwargs: object) -> AdapterReply:
        self.calls.append((operation, args))
        if operation == "initialize":
            return AdapterReply(True, SUCCESS)
        if operation == "shutdown":
            return AdapterReply(None, SUCCESS)
        if operation == "copy_rates_range":
            start = args[2]
            end = args[3]
            assert isinstance(start, datetime) and isinstance(end, datetime)
            rows = tuple(
                candle.model_dump()
                for candle in self._candles
                if start <= datetime.fromtimestamp(candle.time, UTC) <= end
            )
            return AdapterReply(rows, SUCCESS)
        raise AssertionError(f"unexpected operation: {operation}")


def _windows(adapter: RangeAdapter) -> list[tuple[object, ...]]:
    return [args for op, args in adapter.calls if op == "copy_rates_range"]


def test_chunked_merges_across_windows_and_deduplicates() -> None:
    adapter = RangeAdapter(tuple(_candle(day) for day in range(6)))
    with SyntiqMT5(adapter=adapter) as mt5:
        candles = mt5.copy_rates_chunked(
            "EURUSD", 16385, BASE, BASE + timedelta(days=5), chunk_days=2
        )
    assert [int(c.time - BASE.timestamp()) for c in candles] == [
        0,
        86400,
        172800,
        259200,
        345600,
        432000,
    ]
    assert len(candles) == 6, "overlapping boundaries must not duplicate bars"
    assert int(candles[0].time - BASE.timestamp()) == 0
    assert len(_windows(adapter)) == 3


def test_chunked_tolerates_empty_windows() -> None:
    # Day 1 (a weekend) has no data; 0 and 2 do.
    adapter = RangeAdapter((_candle(0), _candle(2)))
    with SyntiqMT5(adapter=adapter) as mt5:
        candles = mt5.copy_rates_chunked(
            "EURUSD", 16385, BASE, BASE + timedelta(days=2), chunk_days=1
        )
    assert [c.time for c in candles] == [
        candle.time for candle in (_candle(0), _candle(2))
    ]
    assert len(_windows(adapter)) == 2


def test_chunked_default_chunk_size_for_m1() -> None:
    adapter = RangeAdapter(tuple(_candle(day) for day in range(0, 7)))
    with SyntiqMT5(adapter=adapter) as mt5:
        mt5.copy_rates_chunked("EURUSD", 1, BASE, BASE + timedelta(days=6))
    # M1 default is 3 days -> windows [0,3] and [3,6].
    assert len(_windows(adapter)) == 2


def test_chunked_rejects_non_positive_chunk_days() -> None:
    adapter = RangeAdapter(tuple(_candle(0) for _ in range(1)))
    with (
        SyntiqMT5(adapter=adapter) as mt5,
        pytest.raises(ValueError, match="chunk_days"),
    ):
        mt5.copy_rates_chunked(
            "EURUSD", 16385, BASE, BASE + timedelta(days=1), chunk_days=0
        )
    assert _windows(adapter) == []


def test_chunked_rejects_reversed_range() -> None:
    adapter = RangeAdapter(())
    with SyntiqMT5(adapter=adapter) as mt5, pytest.raises(ValueError):
        mt5.copy_rates_chunked(
            "EURUSD", 16385, BASE + timedelta(days=1), BASE, chunk_days=1
        )


def test_resolve_symbol_keeps_exact_name() -> None:
    adapter = InMemoryAdapter()
    adapter.set_symbol(symbol_info("EURUSD"))
    with SyntiqMT5(adapter=adapter) as mt5:
        assert mt5.resolve_symbol("EURUSD") == "EURUSD"
    assert ("symbol_select", ("EURUSD", True), {}) in adapter.calls


def test_resolve_symbol_finds_unique_suffix() -> None:
    adapter = InMemoryAdapter()
    adapter.set_symbol(symbol_info("EURUSD.ecn"))
    with SyntiqMT5(adapter=adapter) as mt5:
        assert mt5.resolve_symbol("EURUSD") == "EURUSD.ecn"
    assert ("symbol_select", ("EURUSD.ecn", True), {}) in adapter.calls


def test_resolve_symbol_is_case_insensitive() -> None:
    adapter = InMemoryAdapter()
    adapter.set_symbol(symbol_info("EURUSDm"))
    with SyntiqMT5(adapter=adapter) as mt5:
        assert mt5.resolve_symbol("eurusd") == "EURUSDm"


def test_resolve_symbol_select_false_skips_market_watch() -> None:
    adapter = InMemoryAdapter()
    adapter.set_symbol(symbol_info("EURUSD.ecn"))
    with SyntiqMT5(adapter=adapter) as mt5:
        assert mt5.resolve_symbol("EURUSD", select=False) == "EURUSD.ecn"
    assert all(call[0] != "symbol_select" for call in adapter.calls)


def test_resolve_symbol_raises_when_missing() -> None:
    adapter = InMemoryAdapter()
    adapter.set_symbol(symbol_info("GBPUSD"))
    with (
        SyntiqMT5(adapter=adapter) as mt5,
        pytest.raises(MT5CallError, match="no symbol"),
    ):
        mt5.resolve_symbol("EURUSD")


def test_resolve_symbol_rejects_ambiguous_matches() -> None:
    adapter = InMemoryAdapter()
    adapter.set_symbol(symbol_info("EURUSD.ecn"))
    adapter.set_symbol(symbol_info("EURUSD.r"))
    with (
        SyntiqMT5(adapter=adapter) as mt5,
        pytest.raises(MT5CallError, match="ambiguous"),
    ):
        mt5.resolve_symbol("EURUSD")
    assert all(call[0] != "symbol_select" for call in adapter.calls)
