"""Tests for the remote bridge transport layer.

T1: MT5TransportError exists, subclasses MT5Error, and is exported from
syntiq_mt5 top-level namespace.
T2: _internal.codec encode/decode round-trips.
"""

from collections import namedtuple
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

import syntiq_mt5
from syntiq_mt5 import MT5Error, MT5TransportError


class TestMT5TransportError:
    def test_is_subclass_of_mt5_error(self):
        assert issubclass(MT5TransportError, MT5Error)

    def test_construction_sets_attributes(self):
        exc = MT5TransportError("order_send", 401, "unauthorized")
        assert exc.operation == "order_send"
        assert exc.code == 401
        assert exc.message == "unauthorized"

    def test_str_contains_operation_code_message(self):
        exc = MT5TransportError("order_send", 401, "unauthorized")
        text = str(exc)
        assert "order_send" in text
        assert "401" in text
        assert "unauthorized" in text

    def test_importable_from_top_level(self):
        assert hasattr(syntiq_mt5, "MT5TransportError")
        assert syntiq_mt5.MT5TransportError is MT5TransportError

    def test_listed_in_all(self):
        assert "MT5TransportError" in syntiq_mt5.__all__


class TestCodec:
    """T2: encode/decode wire codec (red phase — codec.py does not exist yet)."""

    # --- import (each test imports inside so T1 tests stay collectible) ---

    def test_import_codec(self):
        from syntiq_mt5._internal.codec import decode, encode  # noqa: F401

    # --- round trips ---

    def test_datetime_round_trip(self):
        from syntiq_mt5._internal.codec import decode, encode

        aware = datetime(2026, 12, 7, 10, 30, 0, tzinfo=UTC)
        encoded = encode(aware)
        assert encoded == {"__mt5_dt__": aware.isoformat()}
        decoded = decode(encoded)
        assert isinstance(decoded, datetime)
        assert decoded.isoformat() == aware.isoformat()

    def test_namedtuple_round_trip(self):
        from syntiq_mt5._internal.codec import decode, encode

        Point = namedtuple("Point", ["x", "y"])
        point = Point(x=1, y=2)
        encoded = encode(point)
        assert encoded == {"__mt5_struct__": {"x": 1, "y": 2}}
        decoded = decode(encoded)
        assert isinstance(decoded, SimpleNamespace)
        assert decoded.x == 1
        assert decoded.y == 2
        # _mapping compatibility: struct -> object with __dict__
        assert hasattr(decoded, "__dict__")

    def test_tuple_round_trip(self):
        from syntiq_mt5._internal.codec import decode, encode

        value = (1, 2, 3)
        encoded = encode(value)
        assert encoded == {"__mt5_tuple__": [1, 2, 3]}
        decoded = decode(encoded)
        # _mapping compatibility: tuple -> tuple
        assert isinstance(decoded, tuple)
        assert decoded == (1, 2, 3)

    def test_list_dict_nesting_preserved(self):
        from syntiq_mt5._internal.codec import decode, encode

        value = {"a": [1, {"b": (2, 3), "c": None}], "d": "e"}
        encoded = encode(value)
        decoded = decode(encoded)
        assert decoded == value

    def test_primitives_passthrough(self):
        from syntiq_mt5._internal.codec import decode, encode

        for value in [None, "str", 1, 1.5, True, False]:
            assert encode(value) == value
            assert decode(value) == value

    def test_unencodable_raises_type_error(self):
        from syntiq_mt5._internal.codec import encode

        with pytest.raises(TypeError):
            encode(object())

    def test_decode_single_tag_dicts(self):
        from syntiq_mt5._internal.codec import decode

        dt = datetime(2026, 12, 7, 10, 30, 0, tzinfo=UTC)
        assert decode({"__mt5_dt__": dt.isoformat()}).isoformat() == dt.isoformat()
        assert isinstance(decode({"__mt5_struct__": {"x": 1}}), SimpleNamespace)
        assert decode({"__mt5_tuple__": [1, 2]}) == (1, 2)
        assert decode({"__mt5_array__": {"cols": ["a"], "rows": [[1]]}}) == [{"a": 1}]

    def test_numpy_structured_array_simulation(self):
        from syntiq_mt5._internal.codec import decode, encode

        class Cell:
            def __init__(self, value):
                self._value = value

            def item(self):
                return self._value

        class Row:
            def __init__(self, values):
                self._values = values

            def __getitem__(self, index):
                return self._values[index]

            def __len__(self):
                return len(self._values)

        class FakeArray:
            def __init__(self, names, rows):
                self.dtype = SimpleNamespace(names=names)
                self._rows = [Row(r) for r in rows]

            def __iter__(self):
                return iter(self._rows)

            def __len__(self):
                return len(self._rows)

        arr = FakeArray(
            ("time", "open"),
            [
                [Cell("2026-01-01"), Cell(1.1)],
                [Cell("2026-01-02"), Cell(2.2)],
            ],
        )

        encoded = encode(arr)
        assert encoded == {
            "__mt5_array__": {
                "cols": ["time", "open"],
                "rows": [["2026-01-01", 1.1], ["2026-01-02", 2.2]],
            }
        }
        decoded = decode(encoded)
        # _mapping compatibility: array -> list of dicts
        assert isinstance(decoded, list)
        assert all(isinstance(row, dict) for row in decoded)
        assert decoded == [
            {"time": "2026-01-01", "open": 1.1},
            {"time": "2026-01-02", "open": 2.2},
        ]
