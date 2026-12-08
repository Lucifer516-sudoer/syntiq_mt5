# Market Data

## Recent completed candles

```python
with SyntiqMT5() as mt5:
    bars = mt5.candles("EURUSD", constants.TIMEFRAME_M15, 200)
```

`candles()` starts at position `1`; position `0` is MT5's current open bar, so
it is excluded by default to avoid forming-bar lookahead bias. Pass
`include_current=True` to include it.

## Broker server-clock awareness

MT5 stores bar and tick timestamps in the broker's server wall clock encoded as
UTC (for example UTC+2 or UTC+3), not true UTC. Passing pure-UTC datetimes to
`copy_rates_range()` or `copy_ticks_range()` can silently shift history by
2–3 hours in live trading.

Configure a `server_offset` on the session so true-UTC inputs are shifted to
broker server time before the native call:

```python
from datetime import timedelta, UTC, datetime
from syntiq_mt5 import SyntiqMT5

# Broker runs UTC+2.
mt5 = SyntiqMT5(credentials, server_offset=timedelta(hours=2))

bars = mt5.copy_rates_range(
    "EURUSD",
    constants.TIMEFRAME_H1,
    datetime(2026, 1, 1, tzinfo=UTC),
    datetime(2026, 2, 1, tzinfo=UTC),
)

# Current broker server time, expressed as an aware UTC datetime.
now = mt5.server_now()
```

When `server_offset` is configured, returned timestamps are normalised back to
true UTC as well: `Position.time`/`time_update`, `Order.time_setup`/`time_done`,
`Deal.time`, `Candle.time`, and `Tick.time` (plus their `*_msc` companions).
Subtracting a server-encoded position time from `datetime.now(UTC)` therefore
measures real elapsed time instead of drifting by the broker offset.

`server_offset=None` (the default) preserves pure-UTC behaviour exactly, and
returned timestamps pass through untouched. Use
`SyntiqMT5.detect_server_offset("EURUSD", tick)` to derive the offset from the
latest tick timestamp, rounded to whole-hour or half-hour increments. All
date inputs must be timezone-aware; naive datetimes are rejected.

## Historical rates

```python
from datetime import UTC, datetime

with SyntiqMT5() as mt5:
    bars = mt5.copy_rates_range(
        "EURUSD",
        constants.TIMEFRAME_H1,
        datetime(2026, 1, 1, tzinfo=UTC),
        datetime(2026, 2, 1, tzinfo=UTC),
    )
```

Available history is bounded by the terminal's **Max. bars in chart** setting.

### Chunked long-range downloads

A single wide `copy_rates_range()` can time out or memory-spike the terminal.
`copy_rates_chunked()` slices the range into sequential windows, drops empty
weekend/holiday windows, deduplicates bars on overlapping boundaries, and
returns one chronologically sorted tuple:

```python
with SyntiqMT5() as mt5:
    bars = mt5.copy_rates_chunked(
        "EURUSD",
        constants.TIMEFRAME_M5,
        datetime(2025, 1, 1, tzinfo=UTC),
        datetime(2026, 1, 1, tzinfo=UTC),
    )
```

Defaults are 3 days for M1, 14 for M2-M15, 60 for M30-H4, and 365 for D1+.
Override with `chunk_days=`.

### Resolving broker symbol names

Brokers suffix instruments unpredictably. `resolve_symbol()` keeps an exact
name when the terminal knows it, otherwise finds a unique case-insensitive
prefix match, and adds it to Market Watch:

```python
with SyntiqMT5() as mt5:
    symbol = mt5.resolve_symbol("EURUSD")  # -> "EURUSD.ecn"
    bars = mt5.candles(symbol, constants.TIMEFRAME_H1, 100)
```

It raises `MT5CallError` when nothing matches or when several suffixes are
ambiguous (`EURUSD.ecn` vs `EURUSD.r`) — pass the exact broker name then.

## Ticks

Use `COPY_TICKS_ALL`, `COPY_TICKS_INFO`, or `COPY_TICKS_TRADE`:

```python
ticks = mt5.copy_ticks_from("EURUSD", start, 10_000, constants.COPY_TICKS_ALL)
```

## Market depth

Subscriptions are resources. Use the managed context so release happens even
when strategy code raises:

```python
with mt5.market_book("EURUSD"):
    snapshot = mt5.market_book_get("EURUSD")
```

Not every broker or symbol supports market depth.
