"""Columnar storage for bulk market data.

:class:`CandleColumns` and :class:`TickColumns` keep 100k+ bars or ticks in
contiguous stdlib ``array`` buffers instead of one Pydantic model per row.
The storage typecodes mirror the native MT5 dtypes (signed ``'q'`` for
timestamps and spread, unsigned ``'Q'`` for volumes and flags, ``'d'`` for
prices), so exports to NumPy, pandas, Polars, or Arrow feed the buffers to
the target library through the buffer protocol instead of materialising
Python object lists.

NumPy is an optional dependency (the ``columnar`` extra); pandas, Polars,
and PyArrow are never required by this package and are imported lazily by
the corresponding ``to_*`` exporter only.
"""

from __future__ import annotations

import sys
from array import array as _array
from collections.abc import Callable, Iterable, Mapping
from typing import Any, cast

from syntiq_mt5.market.candles import Candle
from syntiq_mt5.ticks.models import Tick

CANDLE_DTYPE = [
    ("time", "<i8"),
    ("open", "<f8"),
    ("high", "<f8"),
    ("low", "<f8"),
    ("close", "<f8"),
    ("tick_volume", "<u8"),
    ("spread", "<i4"),
    ("real_volume", "<u8"),
]

TICK_DTYPE = [
    ("time", "<i8"),
    ("bid", "<f8"),
    ("ask", "<f8"),
    ("last", "<f8"),
    ("volume", "<u8"),
    ("time_msc", "<i8"),
    ("flags", "<u4"),
    ("volume_real", "<f8"),
]

_INT_FIELDS: dict[str, str] = {
    "time": "q",
    "time_msc": "q",
    "spread": "q",
    "tick_volume": "Q",
    "real_volume": "Q",
    "volume": "Q",
    "flags": "Q",
}

_CANDLE_FLOAT_FIELDS = ("open", "high", "low", "close")
_TICK_FLOAT_FIELDS = ("bid", "ask", "last", "volume_real")


def _import_error(module: str, extra: str) -> ImportError:
    return ImportError(
        f"{module} is required for this export but is not installed; "
        f'install it with: pip install "syntiq-mt5[{extra}]"'
        if extra == "columnar"
        else f"{module} is required for this export but is not installed; "
        f"install it with: pip install {module}"
    )


def _check_lengths(buffers: Mapping[str, _array[Any]]) -> int:
    lengths = {len(buffer) for buffer in buffers.values()}
    if len(lengths) > 1:
        raise ValueError(
            f"column lengths differ: { {name: len(b) for name, b in buffers.items()} }"
        )
    return lengths.pop() if lengths else 0


def _append_int(buffer: _array[Any], field: str, value: object) -> None:
    try:
        buffer.append(int(cast(Any, value)))
    except OverflowError as exc:
        raise ValueError(f"field {field!r} value {value!r} is out of range") from exc


def _append_float(buffer: _array[Any], value: object) -> None:
    buffer.append(float(cast(Any, value)))


def _row_field(row: object, field: str) -> object:
    """Read one field from a mapping row or an attribute-bearing record."""
    if isinstance(row, Mapping):
        return row[field]
    try:
        return cast(object, getattr(row, field))
    except AttributeError:
        pass
    if hasattr(row, "_asdict"):
        return cast(object, row._asdict()[field])
    raise TypeError(f"row of type {type(row).__name__} has no field {field!r}")


def _structured_column(
    column: Any,
    field: str,
    transform: Callable[[int], int] | None,
) -> _array[Any]:
    """Build one storage buffer from a structured-array column."""
    typecode = _INT_FIELDS.get(field, "d")
    buffer: _array[Any] = _array(typecode)
    if transform is None and hasattr(column, "tobytes"):
        dtype = getattr(column, "dtype", None)
        itemsize = getattr(dtype, "itemsize", None)
        byteorder = getattr(dtype, "byteorder", None)
        native = (
            byteorder in ("=", "|")
            or (byteorder == "<" and sys.byteorder == "little")
            or (byteorder == ">" and sys.byteorder == "big")
        )
        if native and itemsize == buffer.itemsize:
            buffer.frombytes(column.tobytes())
            return buffer
    try:
        if typecode == "d":
            buffer.extend(float(value) for value in column)
        elif transform is None:
            buffer.extend(int(value) for value in column)
        else:
            buffer.extend(transform(int(value)) for value in column)
    except OverflowError as exc:
        raise ValueError(f"field {field!r} has an out-of-range value") from exc
    return buffer


def _structured_columns(
    data: Any,
    int_fields: tuple[str, ...],
    float_fields: tuple[str, ...],
    *,
    to_utc: Callable[[int], int] | None,
    to_utc_ms: Callable[[int], int] | None,
) -> dict[str, _array[Any]]:
    errors: list[Exception] = []
    columns: dict[str, _array[Any]] = {}
    for field in (*int_fields, *float_fields):
        try:
            column = data[field]
        except Exception as exc:  # missing/wrong-shaped structured payload
            errors.append(exc)
            continue
        transform = None
        if field == "time":
            transform = to_utc
        elif field == "time_msc":
            transform = to_utc_ms
        try:
            columns[field] = _structured_column(column, field, transform)
        except Exception as exc:
            errors.append(exc)
    if errors:
        raise errors[0]
    return columns


def _row_columns(
    rows: Iterable[object],
    int_fields: tuple[str, ...],
    float_fields: tuple[str, ...],
    *,
    to_utc: Callable[[int], int] | None,
    to_utc_ms: Callable[[int], int] | None,
) -> dict[str, _array[Any]]:
    columns: dict[str, _array[Any]] = {}
    for field in int_fields:
        columns[field] = _array(_INT_FIELDS[field])
    for field in float_fields:
        columns[field] = _array("d")
    for row in rows:
        for field in int_fields:
            value = _row_field(row, field)
            if field == "time" and to_utc is not None:
                value = to_utc(int(cast(Any, value)))
            elif field == "time_msc" and to_utc_ms is not None:
                value = to_utc_ms(int(cast(Any, value)))
            _append_int(columns[field], field, value)
        for field in float_fields:
            _append_float(columns[field], _row_field(row, field))
    return columns


def _payload_columns(
    data: Any,
    int_fields: tuple[str, ...],
    float_fields: tuple[str, ...],
    *,
    to_utc: Callable[[int], int] | None = None,
    to_utc_ms: Callable[[int], int] | None = None,
) -> dict[str, _array[Any]]:
    """Build storage buffers from a structured array or an iterable of rows."""
    dtype = getattr(data, "dtype", None)
    if getattr(dtype, "names", None):
        return _structured_columns(
            data, int_fields, float_fields, to_utc=to_utc, to_utc_ms=to_utc_ms
        )
    try:
        iterator = iter(data)
    except TypeError as exc:
        raise TypeError(
            f"expected a structured array or iterable of rows, got "
            f"{type(data).__name__}"
        ) from exc
    return _row_columns(
        iterator, int_fields, float_fields, to_utc=to_utc, to_utc_ms=to_utc_ms
    )


def _readonly(buffer: _array[Any]) -> memoryview:
    return memoryview(buffer).toreadonly()


class CandleColumns:
    """Contiguous columnar storage for :class:`~syntiq_mt5.Candle` rows.

    Buffers are private; the public attributes expose read-only memoryviews.
    Build instances with :meth:`from_candles`, :meth:`from_rows`,
    :meth:`from_structured`, or :meth:`empty`.
    """

    __slots__ = (
        "_close",
        "_high",
        "_low",
        "_open",
        "_real_volume",
        "_spread",
        "_tick_volume",
        "_time",
    )

    _INT_FIELDS = ("time", "tick_volume", "spread", "real_volume")
    _FLOAT_FIELDS = _CANDLE_FLOAT_FIELDS

    def __init__(
        self,
        *,
        time: _array[Any],
        open: _array[Any],
        high: _array[Any],
        low: _array[Any],
        close: _array[Any],
        tick_volume: _array[Any],
        spread: _array[Any],
        real_volume: _array[Any],
    ) -> None:
        """Create columns from pre-built storage buffers of equal length."""
        buffers = {
            "time": time,
            "open": open,
            "high": high,
            "low": low,
            "close": close,
            "tick_volume": tick_volume,
            "spread": spread,
            "real_volume": real_volume,
        }
        _check_lengths(buffers)
        self._time = time
        self._open = open
        self._high = high
        self._low = low
        self._close = close
        self._tick_volume = tick_volume
        self._spread = spread
        self._real_volume = real_volume

    def __len__(self) -> int:
        """Return the number of candles stored."""
        return len(self._time)

    def __repr__(self) -> str:
        """Return a compact representation with the row count."""
        return f"CandleColumns(len={len(self)})"

    @property
    def time(self) -> memoryview:
        """Read-only view of bar open times (Unix seconds)."""
        return _readonly(self._time)

    @property
    def open(self) -> memoryview:
        """Read-only view of opening prices."""
        return _readonly(self._open)

    @property
    def high(self) -> memoryview:
        """Read-only view of high prices."""
        return _readonly(self._high)

    @property
    def low(self) -> memoryview:
        """Read-only view of low prices."""
        return _readonly(self._low)

    @property
    def close(self) -> memoryview:
        """Read-only view of closing prices."""
        return _readonly(self._close)

    @property
    def tick_volume(self) -> memoryview:
        """Read-only view of per-bar tick counts."""
        return _readonly(self._tick_volume)

    @property
    def spread(self) -> memoryview:
        """Read-only view of spread in points at bar open."""
        return _readonly(self._spread)

    @property
    def real_volume(self) -> memoryview:
        """Read-only view of traded volumes (0 for Forex)."""
        return _readonly(self._real_volume)

    @classmethod
    def empty(cls) -> CandleColumns:
        """Return empty candle columns."""
        return cls(
            time=_array("q"),
            open=_array("d"),
            high=_array("d"),
            low=_array("d"),
            close=_array("d"),
            tick_volume=_array("Q"),
            spread=_array("q"),
            real_volume=_array("Q"),
        )

    @classmethod
    def from_candles(cls, candles: Iterable[Candle]) -> CandleColumns:
        """Build columns from ``Candle`` models without mutating them."""
        return cls._from_columns(
            _row_columns(
                candles,
                cls._INT_FIELDS,
                cls._FLOAT_FIELDS,
                to_utc=None,
                to_utc_ms=None,
            )
        )

    @classmethod
    def from_rows(cls, rows: Iterable[Mapping[str, object]]) -> CandleColumns:
        """Build columns from mapping rows (for example decoded bridge rows).

        Raises:
            KeyError: If a row lacks a required field.
            ValueError: If an unsigned field holds a negative value.
        """
        return cls._from_columns(
            _row_columns(
                rows,
                cls._INT_FIELDS,
                cls._FLOAT_FIELDS,
                to_utc=None,
                to_utc_ms=None,
            )
        )

    @classmethod
    def from_structured(cls, array: Any) -> CandleColumns:
        """Build columns from a NumPy structured array (duck-typed).

        Args:
            array: Structured array whose dtype carries the candle field
                names; copied once into contiguous storage buffers.
        """
        return cls._from_columns(
            _payload_columns(array, cls._INT_FIELDS, cls._FLOAT_FIELDS)
        )

    def to_models(self) -> tuple[Candle, ...]:
        """Materialise as ``Candle`` models (the explicit, slower bridge)."""
        return tuple(
            Candle(
                time=int(time),
                open=float(open_),
                high=float(high),
                low=float(low),
                close=float(close),
                tick_volume=int(tick_volume),
                spread=int(spread),
                real_volume=int(real_volume),
            )
            for time, open_, high, low, close, tick_volume, spread, real_volume in zip(
                self._time,
                self._open,
                self._high,
                self._low,
                self._close,
                self._tick_volume,
                self._spread,
                self._real_volume,
                strict=True,
            )
        )

    def to_numpy(self) -> Any:
        """Return a NumPy structured array with the MT5 candle dtype.

        Columns are assigned from zero-copy ``np.frombuffer`` views of the
        storage buffers; no intermediate Python lists are built.

        Raises:
            ImportError: If NumPy is not installed.
        """
        try:
            import numpy as np
        except ImportError as exc:
            raise _import_error("numpy", "columnar") from exc
        result = np.empty(len(self), dtype=CANDLE_DTYPE)
        result["time"] = np.frombuffer(self._time, dtype="<i8")
        result["open"] = np.frombuffer(self._open, dtype="<f8")
        result["high"] = np.frombuffer(self._high, dtype="<f8")
        result["low"] = np.frombuffer(self._low, dtype="<f8")
        result["close"] = np.frombuffer(self._close, dtype="<f8")
        result["tick_volume"] = np.frombuffer(self._tick_volume, dtype="<u8")
        result["spread"] = np.frombuffer(self._spread, dtype="<i8")
        result["real_volume"] = np.frombuffer(self._real_volume, dtype="<u8")
        return result

    def to_pandas(self) -> Any:
        """Return a pandas ``DataFrame`` built from :meth:`to_numpy`.

        Raises:
            ImportError: If pandas (or NumPy) is not installed.
        """
        try:
            import pandas as pd
        except ImportError as exc:
            raise _import_error("pandas", "pandas") from exc
        return pd.DataFrame(self.to_numpy())

    def to_polars(self) -> Any:
        """Return a Polars ``DataFrame`` with one column per field.

        Columns are fed from the contiguous storage buffers via NumPy
        ``frombuffer`` views when NumPy is available, otherwise directly
        from the ``array`` buffers; no ``.tolist()`` lists are built.

        Raises:
            ImportError: If Polars is not installed.
        """
        try:
            import polars as pl
        except ImportError as exc:
            raise _import_error("polars", "polars") from exc
        try:
            import numpy as np
        except ImportError:
            columns = {
                "time": self._time,
                "open": self._open,
                "high": self._high,
                "low": self._low,
                "close": self._close,
                "tick_volume": self._tick_volume,
                "spread": self._spread,
                "real_volume": self._real_volume,
            }
        else:
            columns = {
                "time": np.frombuffer(self._time, dtype="<i8"),
                "open": np.frombuffer(self._open, dtype="<f8"),
                "high": np.frombuffer(self._high, dtype="<f8"),
                "low": np.frombuffer(self._low, dtype="<f8"),
                "close": np.frombuffer(self._close, dtype="<f8"),
                "tick_volume": np.frombuffer(self._tick_volume, dtype="<u8"),
                "spread": np.frombuffer(self._spread, dtype="<i8"),
                "real_volume": np.frombuffer(self._real_volume, dtype="<u8"),
            }
        return pl.DataFrame(columns)

    def to_arrow(self) -> Any:
        """Return a PyArrow ``Table`` fed directly from the storage buffers.

        Raises:
            ImportError: If PyArrow is not installed.
        """
        try:
            import pyarrow as pa
        except ImportError as exc:
            raise _import_error("pyarrow", "pyarrow") from exc
        return pa.table(
            {
                "time": pa.array(self._time),
                "open": pa.array(self._open),
                "high": pa.array(self._high),
                "low": pa.array(self._low),
                "close": pa.array(self._close),
                "tick_volume": pa.array(self._tick_volume),
                "spread": pa.array(self._spread),
                "real_volume": pa.array(self._real_volume),
            }
        )

    @classmethod
    def _from_columns(cls, columns: dict[str, _array[Any]]) -> CandleColumns:
        return cls(
            time=columns["time"],
            open=columns["open"],
            high=columns["high"],
            low=columns["low"],
            close=columns["close"],
            tick_volume=columns["tick_volume"],
            spread=columns["spread"],
            real_volume=columns["real_volume"],
        )

    @classmethod
    def _from_raw(
        cls,
        data: Any,
        *,
        to_utc: Callable[[int], int] | None,
    ) -> CandleColumns:
        """Build from a raw adapter payload, converting times via ``to_utc``."""
        return cls._from_columns(
            _payload_columns(data, cls._INT_FIELDS, cls._FLOAT_FIELDS, to_utc=to_utc)
        )


class TickColumns:
    """Contiguous columnar storage for :class:`~syntiq_mt5.Tick` rows.

    Buffers are private; the public attributes expose read-only memoryviews.
    Build instances with :meth:`from_ticks`, :meth:`from_rows`,
    :meth:`from_structured`, or :meth:`empty`.
    """

    __slots__ = (
        "_ask",
        "_bid",
        "_flags",
        "_last",
        "_time",
        "_time_msc",
        "_volume",
        "_volume_real",
    )

    _INT_FIELDS = ("time", "volume", "time_msc", "flags")
    _FLOAT_FIELDS = _TICK_FLOAT_FIELDS

    def __init__(
        self,
        *,
        time: _array[Any],
        bid: _array[Any],
        ask: _array[Any],
        last: _array[Any],
        volume: _array[Any],
        time_msc: _array[Any],
        flags: _array[Any],
        volume_real: _array[Any],
    ) -> None:
        """Create columns from pre-built storage buffers of equal length."""
        buffers = {
            "time": time,
            "bid": bid,
            "ask": ask,
            "last": last,
            "volume": volume,
            "time_msc": time_msc,
            "flags": flags,
            "volume_real": volume_real,
        }
        _check_lengths(buffers)
        self._time = time
        self._bid = bid
        self._ask = ask
        self._last = last
        self._volume = volume
        self._time_msc = time_msc
        self._flags = flags
        self._volume_real = volume_real

    def __len__(self) -> int:
        """Return the number of ticks stored."""
        return len(self._time)

    def __repr__(self) -> str:
        """Return a compact representation with the row count."""
        return f"TickColumns(len={len(self)})"

    @property
    def time(self) -> memoryview:
        """Read-only view of tick times (Unix seconds)."""
        return _readonly(self._time)

    @property
    def bid(self) -> memoryview:
        """Read-only view of bid prices."""
        return _readonly(self._bid)

    @property
    def ask(self) -> memoryview:
        """Read-only view of ask prices."""
        return _readonly(self._ask)

    @property
    def last(self) -> memoryview:
        """Read-only view of last trade prices."""
        return _readonly(self._last)

    @property
    def volume(self) -> memoryview:
        """Read-only view of last trade volumes."""
        return _readonly(self._volume)

    @property
    def time_msc(self) -> memoryview:
        """Read-only view of tick times in milliseconds."""
        return _readonly(self._time_msc)

    @property
    def flags(self) -> memoryview:
        """Read-only view of ``TICK_FLAG_*`` bitmasks."""
        return _readonly(self._flags)

    @property
    def volume_real(self) -> memoryview:
        """Read-only view of fractional last trade volumes."""
        return _readonly(self._volume_real)

    @classmethod
    def empty(cls) -> TickColumns:
        """Return empty tick columns."""
        return cls(
            time=_array("q"),
            bid=_array("d"),
            ask=_array("d"),
            last=_array("d"),
            volume=_array("Q"),
            time_msc=_array("q"),
            flags=_array("Q"),
            volume_real=_array("d"),
        )

    @classmethod
    def from_ticks(cls, ticks: Iterable[Tick]) -> TickColumns:
        """Build columns from ``Tick`` models without mutating them."""
        return cls._from_columns(
            _row_columns(
                ticks,
                cls._INT_FIELDS,
                cls._FLOAT_FIELDS,
                to_utc=None,
                to_utc_ms=None,
            )
        )

    @classmethod
    def from_rows(cls, rows: Iterable[Mapping[str, object]]) -> TickColumns:
        """Build columns from mapping rows (for example decoded bridge rows).

        Raises:
            KeyError: If a row lacks a required field.
            ValueError: If an unsigned field holds a negative value.
        """
        return cls._from_columns(
            _row_columns(
                rows,
                cls._INT_FIELDS,
                cls._FLOAT_FIELDS,
                to_utc=None,
                to_utc_ms=None,
            )
        )

    @classmethod
    def from_structured(cls, array: Any) -> TickColumns:
        """Build columns from a NumPy structured array (duck-typed).

        Args:
            array: Structured array whose dtype carries the tick field
                names; copied once into contiguous storage buffers.
        """
        return cls._from_columns(
            _payload_columns(array, cls._INT_FIELDS, cls._FLOAT_FIELDS)
        )

    def to_models(self) -> tuple[Tick, ...]:
        """Materialise as ``Tick`` models (the explicit, slower bridge)."""
        return tuple(
            Tick(
                time=int(time),
                bid=float(bid),
                ask=float(ask),
                last=float(last),
                volume=int(volume),
                time_msc=int(time_msc),
                flags=int(flags),
                volume_real=float(volume_real),
            )
            for time, bid, ask, last, volume, time_msc, flags, volume_real in zip(
                self._time,
                self._bid,
                self._ask,
                self._last,
                self._volume,
                self._time_msc,
                self._flags,
                self._volume_real,
                strict=True,
            )
        )

    def to_numpy(self) -> Any:
        """Return a NumPy structured array with the MT5 tick dtype.

        Columns are assigned from zero-copy ``np.frombuffer`` views of the
        storage buffers; no intermediate Python lists are built.

        Raises:
            ImportError: If NumPy is not installed.
        """
        try:
            import numpy as np
        except ImportError as exc:
            raise _import_error("numpy", "columnar") from exc
        result = np.empty(len(self), dtype=TICK_DTYPE)
        result["time"] = np.frombuffer(self._time, dtype="<i8")
        result["bid"] = np.frombuffer(self._bid, dtype="<f8")
        result["ask"] = np.frombuffer(self._ask, dtype="<f8")
        result["last"] = np.frombuffer(self._last, dtype="<f8")
        result["volume"] = np.frombuffer(self._volume, dtype="<u8")
        result["time_msc"] = np.frombuffer(self._time_msc, dtype="<i8")
        result["flags"] = np.frombuffer(self._flags, dtype="<u8")
        result["volume_real"] = np.frombuffer(self._volume_real, dtype="<f8")
        return result

    def to_pandas(self) -> Any:
        """Return a pandas ``DataFrame`` built from :meth:`to_numpy`.

        Raises:
            ImportError: If pandas (or NumPy) is not installed.
        """
        try:
            import pandas as pd
        except ImportError as exc:
            raise _import_error("pandas", "pandas") from exc
        return pd.DataFrame(self.to_numpy())

    def to_polars(self) -> Any:
        """Return a Polars ``DataFrame`` with one column per field.

        Columns are fed from the contiguous storage buffers via NumPy
        ``frombuffer`` views when NumPy is available, otherwise directly
        from the ``array`` buffers; no ``.tolist()`` lists are built.

        Raises:
            ImportError: If Polars is not installed.
        """
        try:
            import polars as pl
        except ImportError as exc:
            raise _import_error("polars", "polars") from exc
        try:
            import numpy as np
        except ImportError:
            columns = {
                "time": self._time,
                "bid": self._bid,
                "ask": self._ask,
                "last": self._last,
                "volume": self._volume,
                "time_msc": self._time_msc,
                "flags": self._flags,
                "volume_real": self._volume_real,
            }
        else:
            columns = {
                "time": np.frombuffer(self._time, dtype="<i8"),
                "bid": np.frombuffer(self._bid, dtype="<f8"),
                "ask": np.frombuffer(self._ask, dtype="<f8"),
                "last": np.frombuffer(self._last, dtype="<f8"),
                "volume": np.frombuffer(self._volume, dtype="<u8"),
                "time_msc": np.frombuffer(self._time_msc, dtype="<i8"),
                "flags": np.frombuffer(self._flags, dtype="<u8"),
                "volume_real": np.frombuffer(self._volume_real, dtype="<f8"),
            }
        return pl.DataFrame(columns)

    def to_arrow(self) -> Any:
        """Return a PyArrow ``Table`` fed directly from the storage buffers.

        Raises:
            ImportError: If PyArrow is not installed.
        """
        try:
            import pyarrow as pa
        except ImportError as exc:
            raise _import_error("pyarrow", "pyarrow") from exc
        return pa.table(
            {
                "time": pa.array(self._time),
                "bid": pa.array(self._bid),
                "ask": pa.array(self._ask),
                "last": pa.array(self._last),
                "volume": pa.array(self._volume),
                "time_msc": pa.array(self._time_msc),
                "flags": pa.array(self._flags),
                "volume_real": pa.array(self._volume_real),
            }
        )

    @classmethod
    def _from_columns(cls, columns: dict[str, _array[Any]]) -> TickColumns:
        return cls(
            time=columns["time"],
            bid=columns["bid"],
            ask=columns["ask"],
            last=columns["last"],
            volume=columns["volume"],
            time_msc=columns["time_msc"],
            flags=columns["flags"],
            volume_real=columns["volume_real"],
        )

    @classmethod
    def _from_raw(
        cls,
        data: Any,
        *,
        to_utc: Callable[[int], int] | None,
        to_utc_ms: Callable[[int], int] | None,
    ) -> TickColumns:
        """Build from a raw adapter payload, converting times via the clock."""
        return cls._from_columns(
            _payload_columns(
                data,
                cls._INT_FIELDS,
                cls._FLOAT_FIELDS,
                to_utc=to_utc,
                to_utc_ms=to_utc_ms,
            )
        )
