"""Broker server-clock conversions.

MT5 encodes timestamps in the broker's server wall clock as if they were UTC.
A :class:`BrokerClock` converts between that encoding and true UTC. Fixed
offsets convert with one constant; zone clocks convert with the IANA offset in
effect at each individual timestamp, which keeps long sessions correct across
DST transitions.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


class BrokerClock(Protocol):
    """Convert between broker wall-clock epochs and true-UTC epochs."""

    def to_utc(self, server_epoch_seconds: int) -> int:
        """Return the true-UTC epoch for a broker wall-clock epoch."""
        ...

    def to_utc_ms(self, server_epoch_ms: int) -> int:
        """Return the true-UTC epoch milliseconds for a broker wall-clock value."""
        ...

    def to_server(self, utc_epoch_seconds: int) -> int:
        """Return the broker wall-clock epoch for a true-UTC epoch."""
        ...

    def to_server_datetime(self, utc_value: datetime) -> datetime:
        """Return the broker wall-clock equivalent of an aware UTC datetime."""
        ...

    def server_now(self) -> datetime:
        """Return the current broker wall clock labeled as UTC."""
        ...

    def offset_at(self, utc_epoch_seconds: int) -> timedelta:
        """Return the broker offset from UTC in effect at a true-UTC epoch."""
        ...


class FixedOffsetClock:
    """Broker clock with one constant offset from UTC (no DST handling)."""

    __slots__ = ("offset",)

    def __init__(self, offset: timedelta) -> None:
        """Create a fixed-offset clock.

        Args:
            offset: Constant broker offset from true UTC.
        """
        self.offset = offset

    def _seconds(self) -> int:
        return int(self.offset.total_seconds())

    def to_utc(self, server_epoch_seconds: int) -> int:
        """Return the true-UTC epoch for a broker wall-clock epoch."""
        return server_epoch_seconds - self._seconds()

    def to_utc_ms(self, server_epoch_ms: int) -> int:
        """Return the true-UTC epoch milliseconds for a broker wall-clock value."""
        return server_epoch_ms - self._seconds() * 1000

    def to_server(self, utc_epoch_seconds: int) -> int:
        """Return the broker wall-clock epoch for a true-UTC epoch."""
        return utc_epoch_seconds + self._seconds()

    def to_server_datetime(self, utc_value: datetime) -> datetime:
        """Return the broker wall-clock equivalent of an aware UTC datetime."""
        return utc_value + self.offset

    def server_now(self) -> datetime:
        """Return the current broker wall clock labeled as UTC."""
        return datetime.now(UTC) + self.offset

    def offset_at(self, utc_epoch_seconds: int) -> timedelta:
        """Return the constant broker offset from UTC."""
        return self.offset


class ZoneClock:
    """Broker clock backed by an IANA time zone (DST-correct per timestamp)."""

    __slots__ = ("zone",)

    def __init__(self, zone: ZoneInfo) -> None:
        """Create a zone clock.

        Args:
            zone: IANA zone describing the broker server clock.
        """
        self.zone = zone

    def to_utc(self, server_epoch_seconds: int) -> int:
        """Return the true-UTC epoch for a broker wall-clock epoch.

        The broker epoch's UTC fields are the local wall-clock fields; attach
        the zone (``fold=0``) and convert to UTC. Repeated fall-back wall times
        therefore resolve to their first occurrence.
        """
        wall = datetime.fromtimestamp(server_epoch_seconds, UTC)
        local = wall.replace(tzinfo=self.zone)
        return int(local.astimezone(UTC).timestamp())

    def to_utc_ms(self, server_epoch_ms: int) -> int:
        """Return the true-UTC epoch milliseconds for a broker wall-clock value."""
        seconds, remainder_ms = divmod(server_epoch_ms, 1000)
        return self.to_utc(seconds) * 1000 + remainder_ms

    def to_server(self, utc_epoch_seconds: int) -> int:
        """Return the broker wall-clock epoch for a true-UTC epoch."""
        local = datetime.fromtimestamp(utc_epoch_seconds, self.zone)
        wall = local.replace(tzinfo=UTC)
        return int(wall.timestamp())

    def to_server_datetime(self, utc_value: datetime) -> datetime:
        """Return the broker wall-clock equivalent of an aware UTC datetime."""
        epoch = int(utc_value.timestamp())
        server_epoch = self.to_server(epoch)
        wall = datetime.fromtimestamp(server_epoch, UTC)
        if utc_value.microsecond:
            wall = wall + timedelta(microseconds=utc_value.microsecond)
        return wall

    def server_now(self) -> datetime:
        """Return the current broker wall clock labeled as UTC."""
        return datetime.now(self.zone).replace(tzinfo=UTC)

    def offset_at(self, utc_epoch_seconds: int) -> timedelta:
        """Return the broker offset from UTC in effect at a true-UTC epoch."""
        offset = datetime.fromtimestamp(utc_epoch_seconds, self.zone).utcoffset()
        if offset is None:  # pragma: no cover - zoneinfo always reports an offset
            return timedelta(0)
        return offset


def _load_zone(name: str) -> ZoneInfo:
    if not name:
        raise ValueError(
            "server_timezone must be a non-empty IANA time zone name "
            "(for example 'Europe/Athens')"
        )
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(
            f"unknown server_timezone {name!r}: not an IANA time zone name. "
            "On Windows, install the tzdata package (pip install tzdata) "
            "so ZoneInfo can resolve IANA names"
        ) from exc
    except ValueError as exc:
        raise ValueError(f"invalid server_timezone {name!r}: {exc}") from exc


def make_clock(
    *,
    server_offset: timedelta | None,
    server_timezone: str | ZoneInfo | None,
) -> BrokerClock | None:
    """Build the broker clock for a session, or ``None`` for pure UTC.

    Raises:
        ValueError: If both options are supplied, or the zone name is unknown
            or invalid.
    """
    if server_offset is not None and server_timezone is not None:
        raise ValueError(
            "pass only one of server_offset and server_timezone: "
            "server_timezone is the DST-safe option, server_offset is a "
            "constant offset"
        )
    if server_timezone is not None:
        zone = (
            server_timezone
            if isinstance(server_timezone, ZoneInfo)
            else _load_zone(server_timezone)
        )
        return ZoneClock(zone)
    if server_offset is not None:
        return FixedOffsetClock(server_offset)
    return None
