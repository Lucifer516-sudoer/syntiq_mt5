"""Broker-clock drift: IANA server timezone is the DST-safe path.

MT5 reports bar/tick timestamps in the broker's server wall clock encoded
as UTC. A fixed ``server_offset`` cannot follow a DST transition; an IANA
``server_timezone`` converts every timestamp with the offset that applied
at that instant. ``symbol_info_tick()`` stays raw on purpose: it is the
clock probe used to derive or refresh a fixed offset.
"""

from datetime import UTC, datetime

from syntiq_mt5 import MT5, SymbolTick
from syntiq_mt5.testing import InMemoryAdapter

adapter = InMemoryAdapter()
broker_now = int(datetime.now(UTC).timestamp()) + 2 * 3600  # raw server wall clock
adapter.set_ticks(
    "EURUSD",
    SymbolTick(
        time=broker_now,
        bid=1.1000,
        ask=1.1002,
        last=0.0,
        volume=0,
        time_msc=broker_now * 1000,
        flags=6,
        volume_real=0.0,
    ),
)

with MT5(adapter=adapter, server_timezone="Europe/Athens") as mt5:
    print(mt5.server_now())  # broker wall clock, labelled UTC
    tick = mt5.symbol_info_tick("EURUSD")
    print(tick.time == broker_now)  # raw probe: never normalised
    print(mt5.detect_server_offset("EURUSD", tick))  # derived fixed offset, ~2h here
