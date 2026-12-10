# syntiq-mt5

A typed, testable Python interface for MetaTrader 5.

[Documentation](https://lucifer516-sudoer.github.io/syntiq_mt5/) | [Changelog](https://github.com/Lucifer516-sudoer/syntiq_mt5/blob/main/CHANGELOG.md) | [Contributing](https://github.com/Lucifer516-sudoer/syntiq_mt5/blob/main/CONTRIBUTING.md)

> Project status: alpha. Validate every trading workflow against a demo account before using it with live funds.

## Why it exists

The native `MetaTrader5` package exposes a process-global terminal connection,
global error state, loosely typed records, and operation-specific failure
sentinels. `syntiq-mt5` puts those details behind one managed session:

- direct typed return values, not `Result.data | None`;
- typed exceptions with the operation, MT5 code, and message;
- a lazy, serialized adapter around the global native extension;
- immutable tuple snapshots where an empty tuple is a valid result;
- UTC-aware date validation with optional broker server-clock mapping;
- separate `TradeCheckResult` and `TradeResult` models;
- deterministic market-book and terminal cleanup;
- pre-flight trade-request validation (non-finite prices/volumes, ambiguous
  zero stops, volume bounds, price snapping, filling-mode resolution);
- ergonomic high-level execution helpers (`buy`, `sell`, `close_position`,
  `close_all`);
- `InMemoryAdapter`, a typed test double so strategy tests run on Linux,
  macOS, Windows, and CI without a live terminal;
- remote execution over HTTP/JSON (`RemoteMT5Adapter` +
  `syntiq-mt5-bridge`) so Linux/macOS clients can drive a Windows/Wine or
  Windows VPS terminal — see `docs/remote.md`.

## Requirements

- Python 3.11+
- Windows for native terminal access
- MetaTrader 5 terminal and the official `MetaTrader5` Python package

Models and `InMemoryAdapter` tests work on any platform. Only native terminal
access is Windows-specific.

## Install

```bash
pip install syntiq-mt5
```

## Quickstart

```python
import os

from pydantic import SecretStr

from syntiq_mt5 import LoginCredential, SyntiqMT5

credentials = LoginCredential(
    login=int(os.environ["MT5_LOGIN"]),
    password=SecretStr(os.environ["MT5_PASSWORD"]),
    server=os.environ["MT5_SERVER"],
)

with SyntiqMT5(credentials) as mt5:
    account = mt5.account_info()
    positions = mt5.positions()
    print(account.login, account.balance, len(positions))
```

The context manager initializes and authenticates in one native call and always
shuts down. A second active session in the same process is rejected because the
underlying extension is process-global.

`SyntiqMT5` is the canonical public class. `MT5` is provided as a concise alias:

```python
from syntiq_mt5 import MT5, SyntiqMT5

assert MT5 is SyntiqMT5
```

## Broker server-clock awareness

MT5 stores bar and tick timestamps in the broker's server wall clock encoded as
UTC (for example UTC+2 or UTC+3), not true UTC. Passing pure-UTC datetimes to
`copy_rates_range()` or `copy_ticks_range()` can silently shift history by
2–3 hours in live trading.

Configure a `server_offset` on the session so true-UTC inputs are shifted to
broker server time before crossing the adapter seam:

```python
from datetime import timedelta, UTC, datetime
from syntiq_mt5 import SyntiqMT5

# Broker runs UTC+2.
mt5 = SyntiqMT5(credentials, server_offset=timedelta(hours=2))

# True-UTC input is shifted to server time for the native call.
bars = mt5.copy_rates_range(
    "EURUSD",
    constants.TIMEFRAME_H1,
    datetime(2026, 1, 1, tzinfo=UTC),
    datetime(2026, 2, 1, tzinfo=UTC),
)

# Current broker server time, as an aware UTC datetime.
now = mt5.server_now()
```

`server_offset=None` (the default) preserves pure-UTC behaviour exactly. Use
`SyntiqMT5.detect_server_offset("EURUSD", tick)` to derive the offset from the
latest tick timestamp, rounded to whole-hour or half-hour increments. Naive
datetimes are always rejected.

## Errors

```python
from syntiq_mt5 import MT5Error, SyntiqMT5

try:
    with SyntiqMT5() as mt5:
        quote = mt5.symbol_info_tick("UNKNOWN")
except MT5Error as error:
    print(error.operation, error.code, error.message)
```

Transport and payload failures raise. A valid broker rejection does not:
`order_check()` and `order_send()` return their response models so you can
inspect `retcode`, `comment`, and acceptance status.

## Safe candles

```python
from syntiq_mt5 import SyntiqMT5, constants

with SyntiqMT5() as mt5:
    # Position 0 is the still-forming bar, so it is excluded by default.
    candles = mt5.candles("EURUSD", constants.TIMEFRAME_H1, count=100)
```

## Trading (high-level helpers)

`order_send()` and `order_check()` remain available for low-level control. For
day-to-day execution, use the high-level helpers, which run pre-flight
validation (non-finite prices/volumes, volume bounds, price snapping) and
auto-resolve the filling mode from `symbol_info.filling_mode`:

```python
from syntiq_mt5 import OrderFilling, SyntiqMT5

with SyntiqMT5() as mt5:
    # BUY at the current ask; sl/tp unset (wired as 0.0).
    result = mt5.buy("EURUSD", 0.1)

    # SELL with explicit stops; None means unset, 0.0 means a real level.
    result = mt5.sell("EURUSD", 0.2, sl=1.05, tp=1.20)

    # Close a single position by ticket.
    result = mt5.close_position(ticket=7)

    # Close only positions opened by this bot (magic is required).
    results = mt5.close_all(magic=12345)
```

- `buy` / `sell`: source the execution price from `symbol_info_tick` (ask /
  bid). `sl`/`tp` of `None` are wired as `0.0`; any non-`None` stop must be a
  positive finite number.
- `close_position(ticket)`: sends the opposing market deal for the full
  position volume at the current price. Raises `ValueError` when no position
  matches the ticket.
- `close_all(*, magic=int, ...)`: `magic` is required and keyword-only so bots
  cannot accidentally close manual trades (`magic == 0`) unless explicitly
  intended. Returns an empty tuple when no position matches.

## Testing without a terminal

`InMemoryAdapter` is a typed `MT5Adapter` test double. Populate broker state,
inject failures, then assert on the recorded calls:

```python
from syntiq_mt5 import SyntiqMT5, TradeResult
from syntiq_mt5.testing import InMemoryAdapter

adapter = InMemoryAdapter()
adapter.set_symbol(symbol_info)
adapter.set_ticks("EURUSD", tick)
adapter.set_trade_result(trade_result)

with SyntiqMT5(adapter=adapter) as mt5:
    result = mt5.buy("EURUSD", 0.1)

assert result.retcode == 10009
assert ("order_send", ...) in adapter.calls
```

Use `adapter.fail_next("order_send", code=10006, message="...")` to test
rejection paths, and `adapter.set_positions(...)`, `adapter.set_candles(...)`,
`adapter.set_account(...)`, and `adapter.set_terminal(...)` to build arbitrary
broker state.

## Raw `MetaTrader5` vs `syntiq_mt5`

| Failure mode with raw `MetaTrader5` | How `syntiq-mt5` prevents it |
|---|---|
| `last_error()` is overwritten by the next call — you lose the real error. | Every call captures `last_error()` atomically, locked to the session. |
| Empty results and failures both look like falsy/`None`. | Empty is an explicit `tuple` (`()`); failures raise typed `MT5Error`. |
| `copy_rates_range()` / `copy_ticks_range()` shift 2–3 hours live because MT5 timestamps are broker server time, not true UTC. | `server_timezone="Europe/Athens"` (IANA) converts per timestamp across DST; fixed `server_offset` + `refresh_server_offset()` covers non-DST brokers. |
| `candles()` position `0` is the still-forming bar — lookahead bias in backtests. | `candles()` starts at position `1` by default; opt in to `include_current=True`. |
| `sl=0` / `tp=0` silently mean "no stop" but are indistinguishable from a real zero level. | High-level helpers use `None` for unset stops; `0` is a real, wired level. |
| Non-finite prices/volumes reach the terminal and fail opaquely. | Pre-flight guard rejects `NaN`/`inf`/`-inf` before the request is sent. |
| Picking a `OrderFilling` mode the symbol doesn't support rejects the trade. | Filling mode auto-resolves from `symbol_info.filling_mode` (FOK → IOC → RETURN). |
| Strategy tests need a live MT5 terminal or hand-rolled string-matching fakes. | `InMemoryAdapter` is a typed, stateful test double with call recording and failure injection. |
| `MetaTrader5` is Windows-only — Linux/macOS clients can't run a local terminal. | `RemoteMT5Adapter` + `syntiq-mt5-bridge` drive a Windows VPS terminal over HTTP/JSON; opt-in idempotency keys make timeout retries safe. |
| Tests can accidentally close manual (`magic == 0`) trades. | `close_all(*, magic=int)` requires an explicit magic. |

## Development

```bash
uv sync --locked --all-groups
uv run ruff format src tests examples scripts
uv run ruff check src tests examples scripts
uv run mypy src
uv run pytest
uv run mkdocs build --strict
uv build --clear
```

CI runs these checks on Linux and Windows with Python 3.11, 3.12, and 3.13.
Tagged releases are built, verified, and published through PyPI trusted
publishing.

## License

MIT. See [LICENSE](LICENSE).
