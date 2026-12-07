"""Red-phase TDD tests for broker server-clock awareness (tasks T2/T3).

These tests define the contract and must FAIL before ``session.py`` implements
``server_offset``, ``server_now()``, ``detect_server_offset()`` and
``_server_utc()``. They use a stub adapter so no live MT5 terminal is required.
"""

from collections import defaultdict
from datetime import UTC, datetime, timedelta

import pytest

from syntiq_mt5 import MT5, AdapterReply, ErrorInfo, SyntiqMT5
from syntiq_mt5.constants import COPY_TICKS_ALL, TIMEFRAME_H1
from syntiq_mt5.symbols.models import SymbolTick


class _FrozenDateTime(datetime):
    """Deterministic stand-in for ``datetime`` patched into the session module."""

    _fixed: datetime | None = None

    @classmethod
    def now(cls, tz=None):
        if cls._fixed is None:
            return super().now(tz)
        return cls._fixed.astimezone(tz) if tz is not None else cls._fixed


class StubAdapter:
    """Deterministic test double implementing the ``MT5Adapter`` protocol."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple, dict]] = []
        self._queue: dict[str, list[object]] = defaultdict(list)

    def set(self, operation: str, *values: object) -> None:
        self._queue[operation].extend(values)

    def call(self, operation: str, /, *args: object, **kwargs: object) -> AdapterReply:
        self.calls.append((operation, args, kwargs))
        queue = self._queue.get(operation, [])
        value = queue.pop(0) if queue else []
        if isinstance(value, AdapterReply):
            return value
        return AdapterReply(value, ErrorInfo(code=1, message="Success"))


FIXED_NOW = datetime(2026, 6, 15, 12, 0, 0, tzinfo=UTC)


def _patch_now(monkeypatch: pytest.MonkeyPatch) -> None:
    import syntiq_mt5.session as session_module

    _FrozenDateTime._fixed = FIXED_NOW
    monkeypatch.setattr(session_module, "datetime", _FrozenDateTime)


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


def _find_call(stub: StubAdapter, operation: str) -> tuple[str, tuple, dict]:
    matches = [call for call in stub.calls if call[0] == operation]
    assert matches, f"no adapter call for {operation!r}"
    assert len(matches) == 1, (
        f"expected exactly one {operation!r} call, got {len(matches)}"
    )
    return matches[0]


# ── T2: constructor + helpers ──────────────────────────────────────────


def test_constructor_stores_server_offset():
    stub = StubAdapter()
    stub.set("initialize", True)
    stub.set("shutdown", None)
    offset = timedelta(hours=3)
    with MT5(adapter=stub, server_offset=offset) as mt5:
        assert mt5._server_offset == offset


def test_constructor_defaults_server_offset_to_none():
    stub = StubAdapter()
    stub.set("initialize", True)
    stub.set("shutdown", None)
    with MT5(adapter=stub) as mt5:
        assert mt5._server_offset is None


def test_server_now_applies_offset(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_now(monkeypatch)
    stub = StubAdapter()
    stub.set("initialize", True)
    stub.set("shutdown", None)
    offset = timedelta(hours=2)
    with MT5(adapter=stub, server_offset=offset) as mt5:
        assert mt5.server_now() == FIXED_NOW + offset


def test_server_now_none_returns_true_utc(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_now(monkeypatch)
    stub = StubAdapter()
    stub.set("initialize", True)
    stub.set("shutdown", None)
    with MT5(adapter=stub, server_offset=None) as mt5:
        assert mt5.server_now() == FIXED_NOW


# ── T2: detect_server_offset ───────────────────────────────────────────


def test_detect_server_offset_positive_offset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_now(monkeypatch)
    tick = _tick(int((FIXED_NOW + timedelta(hours=2)).timestamp()))
    assert SyntiqMT5.detect_server_offset("EURUSD", tick=tick) == timedelta(hours=2)


def test_detect_server_offset_negative_offset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_now(monkeypatch)
    tick = _tick(int((FIXED_NOW - timedelta(hours=1)).timestamp()))
    assert SyntiqMT5.detect_server_offset("EURUSD", tick=tick) == timedelta(hours=-1)


def test_detect_server_offset_half_hour_offset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_now(monkeypatch)
    tick = _tick(int((FIXED_NOW + timedelta(hours=5, minutes=30)).timestamp()))
    assert SyntiqMT5.detect_server_offset("EURUSD", tick=tick) == timedelta(
        hours=5, minutes=30
    )


def test_detect_server_offset_returns_none_for_unmatched_tick(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_now(monkeypatch)
    tick = _tick(int((FIXED_NOW + timedelta(minutes=17)).timestamp()))
    assert SyntiqMT5.detect_server_offset("EURUSD", tick=tick) is None


def test_detect_server_offset_returns_none_without_tick() -> None:
    assert SyntiqMT5.detect_server_offset("EURUSD") is None


# ── T3: market-data methods shift boundaries into the adapter ──────────


def test_copy_rates_range_shifts_start_and_end_by_offset():
    stub = StubAdapter()
    stub.set("initialize", True)
    stub.set("shutdown", None)
    start = datetime(2026, 6, 14, 10, 0, 0, tzinfo=UTC)
    end = datetime(2026, 6, 15, 10, 0, 0, tzinfo=UTC)
    offset = timedelta(hours=2)
    with MT5(adapter=stub, server_offset=offset) as mt5:
        mt5.copy_rates_range("EURUSD", TIMEFRAME_H1, start, end)
    _operation, args, kwargs = _find_call(stub, "copy_rates_range")
    assert _operation == "copy_rates_range"
    assert args == ("EURUSD", TIMEFRAME_H1, start + offset, end + offset)
    assert kwargs == {}


def test_copy_ticks_range_shifts_start_and_end_by_offset():
    stub = StubAdapter()
    stub.set("initialize", True)
    stub.set("shutdown", None)
    start = datetime(2026, 6, 14, 10, 0, 0, tzinfo=UTC)
    end = datetime(2026, 6, 15, 10, 0, 0, tzinfo=UTC)
    offset = timedelta(hours=2)
    with MT5(adapter=stub, server_offset=offset) as mt5:
        mt5.copy_ticks_range("EURUSD", start, end, COPY_TICKS_ALL)
    _operation, args, kwargs = _find_call(stub, "copy_ticks_range")
    assert _operation == "copy_ticks_range"
    assert args == ("EURUSD", start + offset, end + offset, COPY_TICKS_ALL)
    assert kwargs == {}


def test_server_offset_none_passthrough_is_unshifted():
    stub = StubAdapter()
    stub.set("initialize", True)
    stub.set("shutdown", None)
    start = datetime(2026, 6, 14, 10, 0, 0, tzinfo=UTC)
    end = datetime(2026, 6, 15, 10, 0, 0, tzinfo=UTC)
    with MT5(adapter=stub, server_offset=None) as mt5:
        mt5.copy_rates_range("EURUSD", TIMEFRAME_H1, start, end)
    _operation, args, kwargs = _find_call(stub, "copy_rates_range")
    assert args == ("EURUSD", TIMEFRAME_H1, start, end)
    assert kwargs == {}


# ── Regression: naive datetimes still rejected ─────────────────────────


def test_naive_datetimes_rejected_before_adapter_call():
    stub = StubAdapter()
    stub.set("initialize", True)
    stub.set("shutdown", None)
    with MT5(adapter=stub) as mt5, pytest.raises(ValueError, match="timezone-aware"):
        mt5.copy_rates_range(
            "EURUSD", TIMEFRAME_H1, datetime(2026, 6, 14), datetime(2026, 6, 15)
        )
    assert all(call[0] != "copy_rates_range" for call in stub.calls)
