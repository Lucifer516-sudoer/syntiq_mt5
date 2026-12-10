# Design And Semantics

## Public class name

`SyntiqMT5` is the canonical, package-specific session class. `MT5` is a concise
alias to the same class for scripts where the package context is already clear.
There is one implementation and one operational interface behind both names.

## Process-global ownership

The official extension has one terminal connection and one `last_error()` state
per process. `MT5` therefore allows one active session at a time. Multiple
accounts require separate processes, not multiple client objects.

## Return values

Successful operations return their value directly:

```python
positions: tuple[Position, ...] = mt5.positions()
account: AccountInfo = mt5.account_info()
```

An empty tuple is successful absence. It is not conflated with the `None` failure
sentinel used by the native query functions.

## Failures

| Exception | Meaning |
| --- | --- |
| `MT5StateError` | The session is inactive or another session owns MT5 |
| `MT5PlatformError` | The official native package is unavailable |
| `MT5CallError` | MT5 returned the documented failure sentinel |
| `MT5PayloadError` | MT5 returned data that cannot satisfy its model |
| `MT5TransportError` | Remote transport/auth/protocol failure; keyed sends also carry `idempotency_key` |

All inherit from `MT5Error` and carry `operation`, `code`, and `message`.

The adapter invokes a native operation and reads `last_error()` while holding the
same lock. No wrapper call can overwrite the error between those steps.

## Broker decisions

Transport success is not broker acceptance. A valid `order_send()` response can
contain a rejection, requote, placement, completion, or partial fill. The
response is returned as a `TradeResult`; inspect `retcode` and `is_successful`.

`order_check()` has a different native response shape and returns
`TradeCheckResult`, including projected balance, equity, margin, and free margin.

## Time

- Input datetimes must be timezone-aware.
- Inputs are normalized to UTC.
- Rate ranges use the official inclusive endpoints.
- `copy_rates_from()` selects bars at or before its timestamp, moving into history.
- Recent `candles()` exclude native bar position `0` by default because it is
  still forming. Pass `include_current=True` only when that is intentional.
- MT5 timestamps are broker server wall clock. `server_timezone="<IANA>"`
  converts every timestamp (and every query bound, history included) with
  the offset at that instant, which is the DST-safe path; a fixed
  `server_offset` plus explicit `refresh_server_offset(symbol)` covers
  non-DST brokers. `symbol_info_tick()` stays raw as the clock probe.

## Remote idempotency layer

Exactly-once execution is impossible without broker support, so recovery is
layered. An opt-in `idempotency_key` becomes (1) a deterministic comment
tag the broker preserves, and (2) an `Idempotency-Key` HTTP header the
bridge dedupes on while it lives. Retrying a timed-out send with the same
key replays the bridge's cached response instead of submitting twice;
after a bridge restart, `reconcile_order()` falls back to broker state
(positions/orders/history by tag) and returns FILLED / NOT_FILLED /
UNKNOWN. No layer retries automatically: writes cross the adapter seam
once unless your code asks again with the same key.

## Threading

Native calls are serialized for error integrity. This does not make the terminal
an independently scalable concurrent backend. Run separate terminals in separate
processes when isolation is required.
