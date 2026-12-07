"""Pre-flight trade-request validation and normalization.

These helpers run in-process before a request crosses the adapter seam, so
broker execution footguns (non-finite prices, ambiguous zero stops, off-step
volumes, unsupported filling modes) are rejected with a clear typed error
instead of silently reaching the terminal.

``order_send`` and ``order_check`` remain symbol-agnostic: they only run the
finiteness guard and never call ``symbol_info``.  Symbol-aware normalization
lives here and is used by the high-level :meth:`SyntiqMT5.buy` /
:meth:`SyntiqMT5.sell` helpers.
"""

from __future__ import annotations

import math

from syntiq_mt5.enums import OrderFilling
from syntiq_mt5.orders.models import TradeRequest
from syntiq_mt5.symbols.models import SymbolInfo

__all__ = [
    "TradeRequestError",
    "normalize_trade_request",
    "validate_request_finiteness",
]

# Fields checked for finiteness before any request is sent to the terminal.
_FINITE_FIELDS = ("price", "stoplimit", "sl", "tp", "volume")

# Filling-mode auto-resolution priority when the caller does not force one.
_FILLING_PRIORITY = (OrderFilling.FOK, OrderFilling.IOC, OrderFilling.RETURN)


class TradeRequestError(ValueError):
    """A trade request failed pre-flight validation.

    Subclasses :class:`ValueError` so callers can catch either the specific
    typed error or the broader category.
    """


def validate_request_finiteness(request: TradeRequest) -> None:
    """Reject NaN, ``inf``, and ``-inf`` in price/stoplimit/sl/tp/volume.

    Uses request fields only; no ``symbol_info`` call is made, so
    :meth:`SyntiqMT5.order_check` and :meth:`SyntiqMT5.order_send` stay
    symbol-agnostic.

    Args:
        request: The trade request to validate.

    Raises:
        TradeRequestError: If any checked field is not a finite number.
    """
    for field in _FINITE_FIELDS:
        value = getattr(request, field)
        if not math.isfinite(value):
            raise TradeRequestError(f"{field} must be a finite number, got {value!r}")


def _is_step_aligned(value: float, step: float, tolerance: float = 1e-9) -> bool:
    if step <= 0:
        return True
    remainder = abs(value) % step
    return remainder <= tolerance or abs(step - remainder) <= tolerance


def _resolve_filling(filling_mode: int) -> OrderFilling:
    """Pick the first supported filling mode in priority order.

    ``filling_mode`` is treated as a bit mask; ``FOK`` (value 0) is supported
    only when the mask is exactly 0.
    """
    for candidate in _FILLING_PRIORITY:
        candidate_value = int(candidate)
        if candidate_value == 0:
            supported = filling_mode == 0
        else:
            supported = (filling_mode & candidate_value) != 0
        if supported:
            return candidate
    # Nothing explicitly supported; fall back to RETURN as the safest default.
    return OrderFilling.RETURN


def normalize_trade_request(
    request: TradeRequest,
    info: SymbolInfo,
    *,
    filling: OrderFilling | None = None,
) -> TradeRequest:
    """Return a symbol-validated copy of ``request``.

    Validation:
        * ``volume`` must lie in ``[volume_min, volume_max]`` and align with
          ``volume_step``.
        * ``sl``/``tp`` of ``0.0`` mean unset and are preserved; any non-zero
          stop/take-profit must be finite (finiteness is checked separately).
        * Prices are snapped to ``trade_tick_size`` (or ``digits`` when no
          tick size is available).

    Filling:
        * When ``filling`` is given, it is kept as-is (explicit choice).
        * When ``filling`` is None and the request uses the default ``FOK``
          (i.e. the caller did not force one), the mode is auto-resolved from
          ``info.filling_mode`` in priority order ``FOK -> IOC -> RETURN``.
        * Any other explicitly-set filling mode is preserved.

    Args:
        request: The trade request to normalize.
        info: Symbol specification from ``symbol_info``.
        filling: Explicit filling mode, or None to auto-resolve the default.

    Returns:
        A new :class:`TradeRequest` with validated/normalized values.

    Raises:
        TradeRequestError: If volume is out of bounds or off-step.
    """
    volume = request.volume
    if not (info.volume_min <= volume <= info.volume_max):
        raise TradeRequestError(
            f"volume {volume} outside ["
            f"{info.volume_min}, {info.volume_max}] for {info.name}"
        )
    if not _is_step_aligned(volume, info.volume_step):
        raise TradeRequestError(
            f"volume {volume} not aligned to step {info.volume_step} for {info.name}"
        )

    tick_size = info.trade_tick_size

    def _snap(value: float) -> float:
        if value == 0.0:
            return 0.0
        if tick_size > 0:
            return round(value / tick_size) * tick_size
        return round(value, info.digits)

    if filling is not None:
        resolved_filling = filling
    elif request.type_filling == OrderFilling.FOK:
        resolved_filling = _resolve_filling(info.filling_mode)
    else:
        resolved_filling = request.type_filling

    return request.model_copy(
        update={
            "volume": volume,
            "price": _snap(request.price),
            "stoplimit": _snap(request.stoplimit),
            "sl": _snap(request.sl),
            "tp": _snap(request.tp),
            "type_filling": resolved_filling,
        }
    )
