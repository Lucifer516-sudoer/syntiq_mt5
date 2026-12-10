"""Columnar storage, exporters, and session columnar fetch paths."""

import sys
from array import array
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

import syntiq_mt5
from syntiq_mt5 import MT5PayloadError, SyntiqMT5
from syntiq_mt5.adapter import AdapterReply
from syntiq_mt5.columnar import (
    CANDLE_DTYPE,
    TICK_DTYPE,
    CandleColumns,
    TickColumns,
)
from syntiq_mt5.errors import ErrorInfo
from syntiq_mt5.market.candles import Candle
from syntiq_mt5.testing import InMemoryAdapter
from syntiq_mt5.ticks.models import Tick


def _candle(time: int, close: float = 1.5) -> Candle:
    return Candle(
        time=time,
        open=close - 0.1,
        high=close + 0.1,
        low=close - 0.2,
        close=close,
        tick_volume=10,
        spread=3,
        real_volume=0,
    )


def _tick(time: int) -> Tick:
    return Tick(
        time=time,
        bid=1.1000,
        ask=1.1002,
        last=1.1001,
        volume=5,
        time_msc=time * 1000 + 123,
        flags=7,
        volume_real=5.0,
    )


_CANDLE_ROW = {
    "time": 1_700_000_000,
    "open": 1.0,
    "high": 1.1,
    "low": 0.9,
    "close": 1.05,
    "tick_volume": 42,
    "spread": 2,
    "real_volume": 7,
}
_TICK_ROW = {
    "time": 1_700_000_000,
    "bid": 1.1,
    "ask": 1.1002,
    "last": 1.1001,
    "volume": 5,
    "time_msc": 1_700_000_000_123,
    "flags": 7,
    "volume_real": 5.0,
}


class FakeStructured:
    """Duck-typed stand-in for a NumPy structured array."""

    def __init__(self, columns: dict[str, list[object]]) -> None:
        self._columns = columns
        self.dtype = SimpleNamespace(names=tuple(columns))

    def __getitem__(self, name: str) -> list[object]:
        return self._columns[name]

    def __len__(self) -> int:
        return len(next(iter(self._columns.values())))


class StubAdapter:
    """Minimal adapter returning a fixed payload for every data operation."""

    def __init__(self, data: object) -> None:
        self._data = data
        self.calls: list[tuple[str, tuple[object, ...]]] = []

    def call(self, operation: str, /, *args: object, **kwargs: object) -> AdapterReply:
        self.calls.append((operation, args))
        if operation in {"initialize", "shutdown"}:
            return AdapterReply(True, ErrorInfo(0, "ok"))
        return AdapterReply(self._data, ErrorInfo(0, "ok"))


def test_from_candles_exposes_readonly_views() -> None:
    columns = CandleColumns.from_candles([_candle(100), _candle(200, close=2.5)])
    assert len(columns) == 2
    assert list(columns.time) == [100, 200]
    assert list(columns.close) == [1.5, 2.5]
    assert list(columns.tick_volume) == [10, 10]
    with pytest.raises(TypeError):
        columns.time[0] = 5


def test_from_rows_and_empty() -> None:
    columns = CandleColumns.from_rows([_CANDLE_ROW])
    assert list(columns.tick_volume) == [42]
    assert list(columns.real_volume) == [7]
    assert len(CandleColumns.empty()) == 0
    assert CandleColumns.empty().to_models() == ()
    assert len(TickColumns.from_rows([_TICK_ROW])) == 1


def test_negative_unsigned_values_rejected() -> None:
    with pytest.raises(ValueError, match="tick_volume"):
        CandleColumns.from_rows([{**_CANDLE_ROW, "tick_volume": -1}])
    with pytest.raises(ValueError, match="volume"):
        TickColumns.from_rows([{**_TICK_ROW, "volume": -1}])
    with pytest.raises(ValueError, match="flags"):
        TickColumns.from_rows([{**_TICK_ROW, "flags": -1}])


def test_mismatched_column_lengths_rejected() -> None:
    with pytest.raises(ValueError, match="lengths differ"):
        CandleColumns(
            time=array("q", [1, 2]),
            open=array("d", [1.0]),
            high=array("d", [1.0]),
            low=array("d", [1.0]),
            close=array("d", [1.0]),
            tick_volume=array("Q", [1]),
            spread=array("q", [1]),
            real_volume=array("Q", [1]),
        )


def test_from_structured_duck_typed() -> None:
    fake = FakeStructured(
        {
            "time": [10, 20],
            "open": [1.0, 2.0],
            "high": [1.1, 2.1],
            "low": [0.9, 1.9],
            "close": [1.05, 2.05],
            "tick_volume": [3, 4],
            "spread": [2, 2],
            "real_volume": [0, 9],
        }
    )
    columns = CandleColumns.from_structured(fake)
    assert list(columns.time) == [10, 20]
    assert list(columns.real_volume) == [0, 9]


def test_to_models_round_trip() -> None:
    candles = [_candle(100), _candle(200, close=2.5)]
    assert CandleColumns.from_candles(candles).to_models() == tuple(candles)
    ticks = [_tick(100), _tick(200)]
    assert TickColumns.from_ticks(ticks).to_models() == tuple(ticks)


@pytest.mark.parametrize(
    ("exporter", "module", "hint"),
    [
        ("to_numpy", "numpy", "syntiq-mt5[columnar]"),
        ("to_pandas", "pandas", "pip install pandas"),
        ("to_polars", "polars", "pip install polars"),
        ("to_arrow", "pyarrow", "pip install pyarrow"),
    ],
)
def test_exporter_missing_library_hint(
    monkeypatch: pytest.MonkeyPatch, exporter: str, module: str, hint: str
) -> None:
    monkeypatch.setitem(sys.modules, module, None)
    columns = CandleColumns.from_rows([_CANDLE_ROW])
    with pytest.raises(ImportError, match=hint.replace("[", r"\[")):
        getattr(columns, exporter)()


def test_to_numpy_dtype_when_available() -> None:
    np = pytest.importorskip("numpy")
    columns = CandleColumns.from_rows([_CANDLE_ROW])
    result = columns.to_numpy()
    assert result.dtype == np.dtype(CANDLE_DTYPE)
    assert result["tick_volume"].tolist() == [42]
    ticks = TickColumns.from_rows([_TICK_ROW]).to_numpy()
    assert ticks.dtype == np.dtype(TICK_DTYPE)


def test_session_candles_columnar_parity_and_fixed_offset() -> None:
    adapter = InMemoryAdapter()
    base = 1_700_000_000
    adapter.set_candles(_candle(base), _candle(base + 60, close=1.6))
    with SyntiqMT5(adapter=adapter, server_offset=timedelta(hours=2)) as mt5:
        models = mt5.candles("EURUSD", 60, 10)
        columns = mt5.candles_columnar("EURUSD", 60, 10)
    assert list(columns.time) == [c.time for c in models]
    assert list(columns.close) == [c.close for c in models]
    assert list(columns.tick_volume) == [c.tick_volume for c in models]


def test_session_ticks_columnar_converts_seconds_and_ms() -> None:
    adapter = InMemoryAdapter()
    base = 1_700_000_000
    adapter.set_ticks_series(_tick(base))
    with SyntiqMT5(adapter=adapter, server_offset=timedelta(hours=2)) as mt5:
        columns = mt5.copy_ticks_range_columnar(
            "EURUSD",
            datetime.fromtimestamp(base, UTC) - timedelta(hours=1),
            datetime.fromtimestamp(base, UTC) + timedelta(hours=1),
            15,
        )
    assert list(columns.time) == [base - 7200]
    assert list(columns.time_msc) == [(base - 7200) * 1000 + 123]


def test_session_columnar_zone_conversion() -> None:
    adapter = InMemoryAdapter()
    winter_wall = int(datetime(2026, 1, 15, 12, 0, tzinfo=UTC).timestamp())
    adapter.set_candles(_candle(winter_wall))
    with SyntiqMT5(adapter=adapter, server_timezone="Europe/Athens") as mt5:
        columns = mt5.candles_columnar("EURUSD", 60, 10)
    assert list(columns.time) == [winter_wall - 7200]


def test_session_columnar_structured_payload() -> None:
    fake = FakeStructured(
        {
            "time": [1_700_000_000],
            "open": [1.0],
            "high": [1.1],
            "low": [0.9],
            "close": [1.05],
            "tick_volume": [3],
            "spread": [2],
            "real_volume": [0],
        }
    )
    adapter = StubAdapter(fake)
    with SyntiqMT5(adapter=adapter, server_offset=timedelta(hours=2)) as mt5:
        columns = mt5.copy_rates_range_columnar(
            "EURUSD",
            60,
            datetime(2026, 1, 1, tzinfo=UTC),
            datetime(2026, 1, 2, tzinfo=UTC),
        )
        assert list(columns.time) == [1_700_000_000 - 7200]
        operation, args = adapter.calls[-1]
        assert operation == "copy_rates_range"
        assert args[2] == datetime(2026, 1, 1, 2, 0, tzinfo=UTC)


def test_session_columnar_empty_result() -> None:
    with SyntiqMT5(adapter=InMemoryAdapter()) as mt5:
        assert len(mt5.candles_columnar("EURUSD", 60, 10)) == 0


def test_session_columnar_malformed_payload() -> None:
    adapter = StubAdapter([{"time": 1}])
    with SyntiqMT5(adapter=adapter) as mt5, pytest.raises(MT5PayloadError):
        mt5.candles_columnar("EURUSD", 60, 10)


def test_session_columnar_bypasses_pydantic(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _boom(*args: object, **kwargs: object) -> None:
        raise AssertionError("columnar path must not build Pydantic models")

    adapter = InMemoryAdapter()
    adapter.set_candles(_candle(1_700_000_000))
    adapter.set_ticks_series(_tick(1_700_000_000))
    monkeypatch.setattr(Candle, "model_validate", _boom)
    with SyntiqMT5(adapter=adapter) as mt5:
        assert len(mt5.candles_columnar("EURUSD", 60, 10)) == 1
    monkeypatch.setattr(Tick, "model_validate", _boom)
    assert len(TickColumns.from_rows([_TICK_ROW])) == 1


def test_columnar_exports_at_package_top_level() -> None:
    assert syntiq_mt5.CandleColumns is CandleColumns
    assert syntiq_mt5.TickColumns is TickColumns
    assert "CandleColumns" in syntiq_mt5.__all__
    assert "TickColumns" in syntiq_mt5.__all__
