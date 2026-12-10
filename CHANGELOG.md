# Changelog

All notable changes to this project are documented in this file.

This project follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.5.0] - 2026-12-10

### Added

- DST-safe broker clock: `SyntiqMT5(..., server_timezone="Europe/Athens")`
  converts every broker timestamp per instant (and every query bound), so
  long-running sessions survive UTC+2 <-> UTC+3 transitions without
  drifting an hour. Fixed `server_offset` remains, with explicit
  `refresh_server_offset(symbol)`; `server_offset`/`server_timezone`
  properties; mutually exclusive constructor options. `symbol_info_tick()`
  stays raw broker wall clock as the documented clock probe.
- Opt-in remote idempotency: kw-only `idempotency_key` on `order_send()`,
  `buy()`, `sell()`, `close_position()`, and `close_all()` prefixes a
  deterministic tag to the MT5 comment (31-character/byte validated,
  never truncating user text), sends an `Idempotency-Key` header through
  the new `IdempotentAdapter.call_idempotent`, and rides on
  `MT5TransportError.idempotency_key` when a keyed call fails in transit.
- Bridge dedup cache (`Idempotency-Key` on `POST /call`, `order_send`
  only): in-flight duplicates get an immediate `409` (cache lock separate
  from the terminal lock), completed keys replay the cached response,
  same-key/different-payload is a `409` conflict;
  `SYNTIQ_BRIDGE_IDEMPOTENCY_TTL` (default 600s, `0` disables) and
  `SYNTIQ_BRIDGE_IDEMPOTENCY_MAX` (default 1024).
- `reconcile_order()` returns a strict three-state `OrderReconciliation`
  (`OrderOutcome`: `FILLED` / `NOT_FILLED` / `UNKNOWN`) from broker state
  by comment tag — the recovery path after timeouts and bridge restarts,
  including the documented `close_all` partial-timeout recovery rule.
- Columnar market data: `candles_columnar()`, `copy_rates_from_columnar()`,
  `copy_rates_range_columnar()`, `copy_ticks_from_columnar()`, and
  `copy_ticks_range_columnar()` return array-backed `CandleColumns` /
  `TickColumns` (stdlib `array` + read-only memoryviews, signed/unsigned
  typecodes matching native MT5 dtypes) built without per-row Pydantic
  models, with lazy `.to_numpy()` / `.to_pandas()` / `.to_polars()` /
  `.to_arrow()` exporters and an optional `columnar` extra (NumPy);
  pandas/Polars/PyArrow stay user-installed. 100k rows: ~0.23s, ~6.1 MiB
  (vs ~108 MiB for the model path).
- Documentation: comparison table aligned across README/homepage with
  three tested, runnable failure-mode snippets (broker clock, remote
  timeout, InMemoryAdapter failure injection); idempotency, columnar,
  and clock semantics documented across the guides and API reference.

### Changed

- History query bounds (`history_orders_get` / `history_deals_get`) are
  now shifted to broker server time like rates/ticks, matching the
  normalised true-UTC timestamps returned in `Deal`/`HistoricalOrder`.
- Bumped version `0.4.0` -> `0.5.0`.

## [0.4.0] - 2026-12-08

### Added

- `SyntiqMT5.copy_rates_chunked()` fetches long history ranges in sequential
  windows (3 days for M1, 14 for M2-M15, 60 for M30-H4, 365 for D1+ by
  default), tolerates empty weekend/holiday windows, deduplicates boundary
  bars, and returns one sorted tuple.
- `SyntiqMT5.resolve_symbol()` maps a base name (`"EURUSD"`) to the broker's
  exact symbol (`"EURUSD.ecn"`, `"EURUSDm"`) with case-insensitive prefix
  matching, Market Watch selection, and clear errors on zero or ambiguous
  matches.
- Universal UTC normalisation: with `server_offset` configured, returned
  `Position`, `Order`, `HistoricalOrder`, `Deal`, `Candle`, and `Tick`
  timestamps are converted back to true UTC (`*_msc` companions included).
- Opt-in `auto_reconnect` for reads: `-10004` / `-10005` failures on read
  operations run `shutdown()` -> `initialize()` (-> `login()` when credentials
  exist) and retry once, bounded by `reconnect_attempts`. Writes are never
  replayed.
- Bounded fresh-quote retries: `buy()`, `sell()`, and `close_position()` accept
  `max_requote_retries` (default `0`) and only resend on `10004` (REQUOTE),
  `10020` (PRICE_CHANGED), and `10021` (PRICE_OFF), re-fetching the tick each
  time.
- `PositionCostSummary` and `SyntiqMT5.position_cost_summary()` pair the deals
  of one position and report gross profit, commission, swap, fee, and net
  profit.
- Bridge backpressure: `POST /call` waits at most `SYNTIQ_BRIDGE_LOCK_TIMEOUT`
  (default 5s) for the terminal lock and answers `503 {"error":
  "bridge_busy"}` before invoking the backend. `GET /health?deep=1` reports
  `terminal_connected`; client disconnects no longer raise tracebacks.

### Changed

- Bumped version `0.3.0` -> `0.4.0`.

## [0.3.0] - 2026-12-07

### Added

- Cross-platform remote execution: `RemoteMT5Adapter` (`syntiq_mt5.remote`)
  lets `SyntiqMT5` drive a MetaTrader 5 terminal running on Windows/Wine or a
  Windows VPS over HTTP/JSON, so Linux and macOS clients can trade natively
  without a local terminal.
- `syntiq-mt5-bridge` console entry point (`syntiq_mt5.bridge:main`): a
  zero-third-party bridge server (`ThreadingHTTPServer` + `MetaTrader5`) with
  `GET /health`, `POST /call`, a strict `ALLOWED_OPS` allowlist, Bearer token
  auth (`hmac.compare_digest` against `SYNTIQ_BRIDGE_TOKEN`), default bind
  `127.0.0.1:8765`, and fail-fast startup on a missing/empty token.
- `src/syntiq_mt5/_internal/codec.py`: pure-stdlib JSON wire codec shared by
  bridge and client (`__mt5_dt__`, `__mt5_struct__`, `__mt5_tuple__`,
  `__mt5_array__`), no NumPy import required.
- `MT5TransportError(MT5Error)` for transport/auth/timeout failures, exported
  from the `syntiq_mt5` top-level namespace; `order_send` is invoked at most
  once per call (no automatic retries).
- `[project.optional-dependencies] remote = ["httpx>=0.27"]` so core Windows
  installs stay lightweight; importing `RemoteMT5Adapter` without `httpx`
  raises `ImportError` with install instructions.
- `docs/remote.md`: deployment guide (Wine container, Windows VPS via SSH /
  Tailscale, security checklist).

### Changed

- Bumped version `0.2.0` → `0.3.0`.

## [0.2.0] - 2026-12-07

### Added

- Broker server-clock awareness: optional `server_offset` on `SyntiqMT5`,
  `server_now()`, and `SyntiqMT5.detect_server_offset()` so true-UTC inputs map
  to broker server time for `copy_rates_*()` and `copy_ticks_*()`. Naive
  datetimes remain rejected; `None` offset preserves pure-UTC behaviour.
- Execution safety guards: pre-flight finiteness validation (`NaN`/`inf`/`-inf`
  rejected via typed `TradeRequestError`) for `order_send()` and
  `order_check()`; symbol-aware normalization of volume bounds/step, price
  snapping to `trade_tick_size`/`digits`, and `sl`/`tp` unset-as-`None`.
- Automatic `OrderFilling` resolution (`FOK` → `IOC` → `RETURN`) from
  `symbol_info.filling_mode` when no filling mode is forced.
- High-level execution helpers built on `order_send()`: `buy()`, `sell()`,
  `close_position()`, and `close_all(*, magic=int)` (magic required and
  keyword-only so manual trades are not closed accidentally).
- First-party `InMemoryAdapter` (`syntiq_mt5.testing`): a typed `MT5Adapter`
  test double with `set_account`/`set_terminal`/`set_symbol`/`set_ticks`/
  `set_positions`/`set_candles`, `fail_next()`, `set_trade_result()`, and call
  recording (`adapter.calls`) for deterministic strategy tests without a live
  terminal.
- Python 3.11 support (`requires-python >=3.11`) with 3.11 added to the CI test
  matrix alongside 3.12 and 3.13.

### Changed

- Replaced the public `Result[T]` contract with direct typed return values and
  typed `MT5Error` exceptions.
- Introduced the managed `MT5` session as the primary public interface.
- Removed the legacy Result client, shallow service modules, and compatibility
  operational aliases; `MT5` is now the sole operational interface.
- Moved native access behind an injectable, lazy, process-serialized adapter.
- Made all validated credentials, requests, and terminal snapshots immutable.
- Changed collection results to immutable tuples and kept empty results distinct
  from native failure sentinels.
- Made recent candle retrieval exclude the still-forming current bar by default.
- Required timezone-aware datetimes and normalized them to UTC.
- Replaced the hand-rolled `FakeAdapter` development example with
  `InMemoryAdapter`; upgraded the homepage, README, trading, market-data, and
  development guides with a raw `MetaTrader5` vs `syntiq-mt5` failure-mode
  comparison table.

### Fixed

- Modeled `order_check()` with its real projected-account response shape instead
  of reusing the `order_send()` result.
- Treated `False` from symbol selection and market-book operations as failure.
- Corrected margin and profit calculation parameters to use order types.
- Corrected history group filtering so it accompanies a date range.
- Corrected signed deal-fee handling in `Deal.net_profit`.
- Preserved MT5 trade placement and partial-fill responses as accepted outcomes.

### Project

- Added a committed uv lockfile and Ruff formatting workflow.
- Added Linux and Windows CI on Python 3.11, 3.12, and 3.13.
- Added strict documentation and wheel installation checks.
- Added GitHub Pages deployment and tag-gated PyPI trusted publishing.
- Rebuilt the README, examples, MkDocs journey, and contributor documentation.

## [0.1.0] - 2026-04-30

- Initial release of syntiq-mt5.
- Clean MetaTrader5 client abstraction.
- Result[T] based error handling.
- Typed models for positions and candles.
- Consistent service-based architecture.
- Documentation and examples included.
