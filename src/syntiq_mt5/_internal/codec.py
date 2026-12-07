"""Pure-stdlib JSON wire codec shared by the bridge and ``RemoteMT5Adapter``.

MT5 returns values that are not natively JSON-serializable: timezone-aware
datetimes, C ``namedtuple`` structs, plain tuples, and NumPy structured
arrays (``copy_rates_*`` / ``copy_ticks_*`` payloads).  This codec wraps each
in a tagged envelope so the round trip is explicit and typed, without
pickle/RPyC and without importing NumPy (detection is duck-typed).

Wire tags:

* ``{"__mt5_dt__": "<isoformat>"}`` — :class:`datetime` (tz-aware)
* ``{"__mt5_struct__": {field: ...}}`` — MT5 ``namedtuple`` (``_asdict``)
* ``{"__mt5_tuple__": [...]}`` — plain :class:`tuple`
* ``{"__mt5_array__": {"cols": [...], "rows": [[...], ...]}}`` — NumPy
  structured array, scalars converted via ``.item()``

``decode`` inverts each tag and recurses into containers, so the client can
hand decoded results straight back to :class:`syntiq_mt5.session.SyntiqMT5`,
which expects native-shaped payloads (structs → ``SimpleNamespace`` →
``vars()`` → ``_mapping``; arrays → ``list[dict]`` → ``Mapping`` branch).
"""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from typing import Any

__all__ = ["decode", "encode"]

_WIRE_TAGS = (
    "__mt5_dt__",
    "__mt5_struct__",
    "__mt5_tuple__",
    "__mt5_array__",
)


def encode(value: Any) -> Any:
    """Encode a Python value into a JSON-safe structure.

    Args:
        value: Any MT5-native or Python value.

    Returns:
        A JSON-safe structure (dict/list/str/int/float/bool/None) using the
        wire tags above for non-primitive values.

    Raises:
        TypeError: If ``value`` is not encodable.
    """
    if isinstance(value, datetime):
        return {"__mt5_dt__": value.isoformat()}

    # MT5 namedtuples expose _asdict(); check before tuple since namedtuple
    # is a tuple subclass.
    if hasattr(value, "_asdict"):
        return {
            "__mt5_struct__": {
                name: encode(item) for name, item in value._asdict().items()
            }
        }

    if isinstance(value, tuple):
        return {"__mt5_tuple__": [encode(item) for item in value]}

    if isinstance(value, list):
        return [encode(item) for item in value]

    if isinstance(value, dict):
        return {key: encode(item) for key, item in value.items()}

    # SimpleNamespace (and the decoded structs the client produces) -> struct.
    if isinstance(value, SimpleNamespace):
        return {
            "__mt5_struct__": {name: encode(item) for name, item in vars(value).items()}
        }

    # NumPy structured array: duck-typed (no numpy import).  Must come before
    # the scalar `.item()` branch because arrays can also expose `.item()`.
    dtype = getattr(value, "dtype", None)
    if dtype is not None and getattr(dtype, "names", None):
        cols = list(dtype.names)
        rows = []
        for row in value:
            encoded_row = []
            for cell in row:
                if hasattr(cell, "item"):
                    encoded_row.append(cell.item())
                else:
                    encoded_row.append(cell)
            rows.append(encoded_row)
        return {"__mt5_array__": {"cols": cols, "rows": rows}}

    # NumPy scalar (or anything with .item()).
    if hasattr(value, "item"):
        return encode(value.item())

    if value is None or isinstance(value, (str, int, float, bool)):
        return value

    raise TypeError(f"cannot encode value of type {type(value).__name__}")


def decode(value: Any) -> Any:
    """Decode a JSON-safe structure back into a Python value.

    Args:
        value: A structure produced by :func:`encode` (or any JSON value).

    Returns:
        The decoded Python value: ``datetime`` for ``__mt5_dt__``,
        :class:`types.SimpleNamespace`` for ``__mt5_struct__``,
        :class:`tuple` for ``__mt5_tuple__``, ``list[dict]`` for
        ``__mt5_array__``, with containers recursed and primitives passthrough.
    """
    if isinstance(value, dict) and len(value) == 1:
        key, payload = next(iter(value.items()))
        if key == "__mt5_dt__":
            return datetime.fromisoformat(payload)
        if key == "__mt5_struct__":
            return SimpleNamespace(
                **{name: decode(item) for name, item in payload.items()}
            )
        if key == "__mt5_tuple__":
            return tuple(decode(item) for item in payload)
        if key == "__mt5_array__":
            cols = list(payload["cols"])
            return [
                {col: decode(cell) for col, cell in zip(cols, row, strict=True)}
                for row in payload["rows"]
            ]

    if isinstance(value, list):
        return [decode(item) for item in value]

    if isinstance(value, dict):
        return {key: decode(item) for key, item in value.items()}

    return value
