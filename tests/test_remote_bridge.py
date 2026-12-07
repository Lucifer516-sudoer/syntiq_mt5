"""Tests for the remote bridge transport layer.

T1: MT5TransportError exists, subclasses MT5Error, and is exported from
syntiq_mt5 top-level namespace.
"""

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
