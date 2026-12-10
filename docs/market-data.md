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

Two session options map true-UTC inputs to broker server time. Prefer the
IANA timezone — it is the only DST-safe choice for long-running sessions:

```python
from datetime import UTC, datetime
from syntiq_mt5 import SyntiqMT5

# Primary path: the broker's IANA timezone. Every timestamp is converted
# with the offset that applied at that instant, so ranges spanning a DST
# transition (e.g. Europe/Athens UTC+2 <-> UTC+3) stay correct all year.
mt5 = SyntiqMT5(credentials, server_timezone="Europe/Athens")

bars = mt5.copy_rates_range(
    "EURUSD",
    constants.TIMEFRAME_H1,
    datetime(2026, 1, 1, tzinfo=UTC),
    datetime(2026, 2, 1, tzinfo=UTC),
)

# Current broker server time, expressed as an aware UTC datetime.
now = mt5.server_now()
```

For brokers on a fixed offset (no DST), keep the classic form and refresh it
explicitly when the broker changes its clock:

```python
from datetime import timedelta

mt5 = SyntiqMT5(credentials, server_offset=timedelta(hours=2))
mt5.refresh_server_offset("EURUSD")  # re-derive from the latest tick
```

When either option is configured, returned timestamps are normalised back to
true UTC per timestamp: `Position.time`/`time_update`,
`Order.time_setup`/`time_done`, `Deal.time`, `Candle.time`, and `Tick.time`
(plus their `*_msc` companions). History query bounds
(`history_orders_get` / `history_deals_get`) are shifted to broker server
time the same way, so inputs and normalised outputs agree. Subtracting a
server-encoded position time from `datetime.now(UTC)` therefore measures
real elapsed time instead of drifting by the broker offset.

One deliberate exception: `symbol_info_tick()` timestamps stay **raw broker
wall clock**. That is the probe behind `detect_server_offset()` — deriving
an offset from an already-normalised tick would be circular. Do not compare
`SymbolTick.time` against true UTC without converting it yourself.

`server_offset=None` (the default, with no `server_timezone`) preserves
pure-UTC behaviour exactly, and returned timestamps pass through untouched.
Passing both `server_offset` and `server_timezone` raises `ValueError`.
Use `SyntiqMT5.detect_server_offset("EURUSD", tick)` to derive a fixed
offset from the latest tick timestamp, rounded to whole-hour or half-hour
increments. All date inputs must be timezone-aware; naive datetimes are
rejected.

DST limits: during the autumn fall-back, one wall-clock hour repeats and
MT5 epochs cannot distinguish the two occurrences; conversion uses the
first (`fold=0`). A fixed `server_offset` also cannot correctly normalise
a historical range that spans a DST transition — use `server_timezone`
for those. On Windows the IANA database comes from the installed `tzdata`
package (a Windows-only dependency of this library).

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

## High-volume columnar data

Building 100k+ Pydantic models just to hand the numbers to NumPy/Polars is
wasteful. The `*_columnar` fetches return contiguous stdlib `array` buffers
(`CandleColumns` / `TickColumns`) built straight from the raw adapter
payload — no per-row model construction — with the same broker-clock
normalisation as the tuple APIs:

```python
cols = mt5.candles_columnar("EURUSD", constants.TIMEFRAME_M1, 100_000)
frame = cols.to_polars()   # or .to_numpy() / .to_pandas() / .to_arrow()
```

`numpy` is an optional extra (`pip install "syntiq-mt5[columnar]"`);
`pandas`, `polars`, and `pyarrow` are detected lazily if you already have
them installed and are never hard dependencies. Signed/unsigned array
typecodes match the native MT5 dtypes, so exports need no casts.

## Market depth

Subscriptions are resources. Use the managed context so release happens even
when strategy code raises:

```python
with mt5.market_book("EURUSD"):
    snapshot = mt5.market_book_get("EURUSD")
```

Not every broker or symbol supports market depth.
