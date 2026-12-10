# SPEC — syntiq_mt5 0.5.0

**Status:** Draft for approval
**Target version:** 0.5.0
**Baseline:** 311 tests passing, `ruff check` clean, `mypy src` strict clean
**Delivery shape:** Four additive workstreams, one release; no public removals or renames

---

## 1. Summary

0.5.0 closes four gaps that appear when `syntiq_mt5` is used for production-style
research and trading:

1. **Broker clock correctness across DST.** A fixed `server_offset` silently
   becomes wrong when the broker changes between UTC+2 and UTC+3. Add an IANA
   `server_timezone` path with per-timestamp conversion, keep fixed offsets for
   brokers that do not observe DST, and make history-query inputs consistent with
   normalized outputs.
2. **Unknown remote order outcome after a timeout.** `order_send` is correctly
   never retried, but the caller currently has no first-class way to find out
   whether the bridge filled the order. Add opt-in idempotency keys, bridge-side
   response replay, and a strict three-state reconciler.
3. **High-volume data ergonomics.** A 100k-row `tuple[Candle, ...]` costs roughly
   0.65 s and 108 MB in Pydantic construction alone. Add array-backed
   `CandleColumns` / `TickColumns` with lazy NumPy/Pandas/Polars/Arrow exporters
   and session fetch methods that bypass Pydantic.
4. **Onboarding trust.** The homepage comparison table names real failure modes
   but gives no runnable fixes, and several facts are stale. Put tested snippets
   next to the top three failure modes and correct the docs.

The release is additive: existing constructors, methods, return types, and error
classes keep working.

---

## 2. Goals

| ID | Goal |
|---|---|
| G1 | A session configured with `server_timezone` normalizes every broker timestamp using the offset in effect at that timestamp, including ranges that cross a DST transition. |
| G2 | A caller can submit an order with an opt-in `idempotency_key`, retry safely against the same bridge cache, and reconcile a timed-out order into exactly one of `FILLED`, `NOT_FILLED`, or `UNKNOWN`. |
| G3 | A caller can fetch 100k+ candles or ticks into contiguous stdlib `array` buffers and export to NumPy, Pandas, Polars, or Arrow without any of those libraries becoming hard dependencies. |
| G4 | The top three failure modes in the comparison table each have a tested, copy-pasteable snippet; stale claims and broken examples are fixed; `mkdocs build --strict` passes. |

---

## 3. Non-goals

| ID | Non-goal | Rationale |
|---|---|---|
| N1 | True exactly-once execution at the broker | MT5 exposes no client-supplied order ID; the bridge can deduplicate only while its in-memory cache lives. |
| N2 | Persistent or distributed bridge idempotency cache | The bridge is a single-process stdlib server; restart/crash recovery is reconciliation, not replay. |
| N3 | Automatic retries of `order_send` in the client or adapter | At-most-once transport behavior is intentional; retries require an explicit key and caller decision. |
| N4 | Adding a client-order-ID field to `TradeRequest` | The tag lives in `comment`; changing the native request shape is out of scope. |
| N5 | Column-oriented bridge wire format / Arrow IPC / streaming | The remote codec stays row-major in 0.5.0; columnar benefits decode/build/memory after transport. |
| N6 | Hard dependencies on NumPy, Pandas, Polars, or PyArrow | They are lazy, optional exporters only. NumPy is an optional extra, not a core dependency. |
| N7 | Detecting the broker timezone automatically | The user supplies an IANA zone. `detect_server_offset` remains a fixed-offset probe. |
| N8 | Disambiguating repeated wall-clock times during a DST fall-back | MT5's broker timestamps do not carry enough information; `fold=0` is used and documented. |
| N9 | Fixing or supporting MT5 under Wine | The incomplete Wine Dockerfile is removed; Windows VPS + SSH/Tailscale remains the documented path. |
| N10 | Reworking unrelated APIs, models, or docs | Only the changes listed here. |

---

## 4. Users and jobs

| User | Job |
|---|---|
| Quant developer on a Windows VPS/bridge | Place orders remotely, survive timeouts, and know whether an order filled. |
| Research engineer | Pull 100k–1M bars/ticks into Polars/Pandas without 100+ MB of Pydantic objects. |
| Backtest/test author on Linux/macOS | Exercise trading and failure paths with `InMemoryAdapter`, no terminal, no network. |
| Library maintainer | Keep the typed public API, docs, CI, and release process trustworthy. |

Assumed baseline knowledge: Python 3.11+, MT5 order lifecycle, UTC vs broker wall
clock, and basic Pydantic v2.

---

## 5. Constraints and compatibility

- Python 3.11+; Windows and Linux/macOS.
- Hexagonal boundary is preserved: session → `MT5Adapter` → native/remote/in-memory.
  New session logic must not import `MetaTrader5`.
- The bridge remains stdlib-only (`http.server`, `json`, `hashlib`, `hmac`, etc.).
- Public models remain frozen Pydantic v2 models; new public APIs are fully typed.
- No new hard runtime dependency except `tzdata` on Windows (needed for `ZoneInfo`).
- `remote` extra remains `httpx>=0.27`; new `columnar` extra is `numpy>=1.26`.
- The process-global session lease and single-client assumption are unchanged.
- `SyntiqMT5` is not thread-safe; the bridge idempotency cache is thread-safe.
- All changes are additive. Existing tests are updated only where they encode the
  old, incorrect history-boundary assumption.
- `ruff format --check`, `ruff check`, `mypy src` (strict), `pytest`, and
  `mkdocs build --strict` must pass. CI already covers Ubuntu + Windows and
  Python 3.11–3.13; keep it green.

---

## 6. Workstream A — Broker clock and DST

### 6.1 Current behavior and gaps

- `SyntiqMT5` stores an immutable `_server_offset`; there is no refresh path.
- `_server_utc` / `_server_range` shift query boundaries by that one offset.
- `_true_utc` subtracts that one offset from returned Candle, Tick, Position,
  Order, HistoricalOrder, and Deal timestamps.
- `_history_query` uses `_range` (true UTC), not `_server_utc`, while returned
  history timestamps are normalized. Inputs and outputs disagree.
- `SymbolTick` is not in `_BROKER_TIME_FIELDS`; `symbol_info_tick()` returns raw
  broker wall time. This is required for `detect_server_offset`, but undocumented.
- A single fixed offset cannot normalize a multi-month range that crosses a DST
  transition.

### 6.2 Public API

```python
class SyntiqMT5:
    def __init__(
        self,
        credentials: LoginCredential | None = None,
        *,
        adapter: MT5Adapter | None = None,
        server_offset: timedelta | None = None,
        server_timezone: str | ZoneInfo | None = None,
        auto_reconnect: bool = False,
        reconnect_attempts: int = 1,
    ) -> None: ...

    @property
    def server_offset(self) -> timedelta | None: ...

    @property
    def server_timezone(self) -> ZoneInfo | None: ...

    def refresh_server_offset(self, symbol: str) -> timedelta: ...

    # existing
    def server_now(self) -> datetime: ...
    @classmethod
    def detect_server_offset(
        cls,
        symbol: str,
        tick: SymbolTick | datetime | int | None = None,
    ) -> timedelta | None: ...
```

Rules:

- `server_offset` and `server_timezone` are mutually exclusive; passing both
  raises `ValueError`.
- `server_timezone` accepts an IANA name or a `ZoneInfo`. An unknown zone raises
  `ValueError` with the zone name and an install hint for Windows.
- With neither option, no conversion is performed (current default behavior).
- There is no implicit TTL auto-refresh: fixed-offset sessions refresh only when
  the caller explicitly invokes `refresh_server_offset(symbol)` (§6.4).
- `server_offset` / `server_timezone` properties are read-only snapshots.
- `refresh_server_offset(symbol)` requires an active session and fixed-offset
  mode. It reads a raw `symbol_info_tick`, runs the existing detection logic, and
  updates the offset. It raises `MT5StateError` in timezone mode or when the
  offset cannot be detected.
- `detect_server_offset` remains a classmethod and keeps its current semantics.

### 6.3 Conversion rules

An internal `BrokerClock` protocol provides:

```python
class BrokerClock(Protocol):
    def to_utc(self, server_epoch_seconds: int) -> int: ...
    def to_utc_ms(self, server_epoch_ms: int) -> int: ...
    def to_server(self, utc_epoch_seconds: int) -> int: ...
    def server_now(self) -> datetime: ...
    def offset_at(self, utc_epoch_seconds: int) -> timedelta: ...
```

`FixedOffset(timedelta)`:

- `to_utc(s) = s - offset_seconds`
- `to_utc_ms(ms) = ms - offset_ms`
- `to_server(s) = s + offset_seconds`
- `server_now() = datetime.now(UTC) + offset`
- `offset_at(_) = offset`

`ZoneClock(ZoneInfo)`:

- `to_utc(server_s)`:
  1. `wall = datetime.fromtimestamp(server_s, UTC)` — fields equal the broker
     wall clock.
  2. `local = wall.replace(tzinfo=zone)` — interpret those fields as local time.
  3. `return int(local.astimezone(UTC).timestamp())`
- `to_utc_ms(ms)` uses the same conversion at `ms // 1000`, preserving the
  remainder milliseconds.
- `to_server(utc_s)`:
  1. `local = datetime.fromtimestamp(utc_s, zone)`
  2. `wall = local.replace(tzinfo=UTC)`
  3. `return int(wall.timestamp())`
- `server_now() = datetime.now(zone).replace(tzinfo=UTC)` — returns the broker
  wall clock labeled UTC, matching the existing `server_now` contract.
- `offset_at(utc_s) = datetime.fromtimestamp(utc_s, zone).utcoffset()`.

Normalization:

- Every returned broker timestamp is converted with the offset in effect **at
  that timestamp**, not the session's current offset.
- `time_msc` fields use `to_utc_ms`; `time` fields use `to_utc`.
- Fields: Candle (`time`), Tick (`time`, `time_msc`), Position (`time`,
  `time_update`, `time_msc`, `time_update_msc`), Order and HistoricalOrder
  (`time_setup`, `time_done`, `time_setup_msc`, `time_done_msc`), Deal (`time`,
  `time_msc`). `SymbolTick` stays raw.
- Zero offsets skip the `model_copy` update, preserving current behavior.

Query boundaries:

- `copy_rates_from`, `copy_rates_range`, `copy_ticks_from`, `copy_ticks_range`,
  and `_history_query` convert each aware UTC boundary through `to_server` at
  that instant.
- `_history_query` changes from `_range` to server conversion, so history
  date inputs match the same convention as rates/ticks and their normalized
  outputs. This is the one intended behavior change; it gets its own tests and a
  live-terminal verification gate.
- `copy_rates_chunked` inherits correct per-chunk boundaries; no API change.
- Naive datetimes continue to raise `ValueError`; non-datetime inputs continue to
  raise `TypeError`.

### 6.4 Explicit refresh only (no TTL auto-refresh)

There is deliberately **no** `server_offset_ttl` and no implicit tick call before
reads or trades. The DST-safe paths are `server_timezone` (per-timestamp) for
zones with transitions, or a fixed `server_offset` plus an explicit
`refresh_server_offset(symbol)` call from the caller's scheduler when the broker
changes offset. Implicit refresh is rejected for 0.5.0 because it adds a hidden
`symbol_info_tick` call to market-data and trading paths, can race the caller's
own tick fetch, and still cannot make a fixed offset DST-correct for historical
ranges. Docs state that `server_timezone` is the DST-safe path and that a fixed
offset only keeps "now"-relative data honest after an explicit refresh.

### 6.5 DST edge cases

- Spring-forward nonexistent wall times: Python's zone rules map them; document
  that the broker should not produce them.
- Fall-back repeated wall times: `fold=0` selects the first occurrence. Two
  distinct UTC instants can share a wall clock; MT5 data cannot distinguish them.
  Document as a known limitation.
- A timezone with a non-hour offset (e.g. `Asia/Kolkata`, +05:30) must work.
- `Etc/GMT-3` means UTC+3 (POSIX sign inversion); document it for fixed +03:00
  brokers.
- A range whose start is before and end is after a transition must still include
  the expected bars; per-timestamp normalization prevents the one-hour jump.

### 6.6 Windows timezone data

Add `tzdata>=2024.1; sys_platform == 'win32'` so `ZoneInfo("Europe/Athens")` works
on Windows. On Linux/macOS the system tz database is used. This is a small data
dependency, not a heavy runtime dependency.

---

## 7. Workstream B — Remote idempotency and reconciliation

### 7.1 Current behavior and gaps

- `RemoteMT5Adapter.call()` makes exactly one HTTP request and never retries.
- `order_send` is in `_NEVER_RETRY_OPS`; the bridge may still have submitted the
  order when the client times out.
- The bridge has no request identity or deduplication.
- `MT5TransportError` carries no key to correlate a retry or a reconciliation.
- There is no helper that turns broker state into a strict outcome.

### 7.2 Public API

```python
class SyntiqMT5:
    def order_send(
        self,
        request: TradeRequest,
        *,
        idempotency_key: str | None = None,
    ) -> TradeResult: ...

    def buy(
        self,
        symbol: str,
        volume: float,
        *,
        sl: float | None = None,
        tp: float | None = None,
        magic: int = 0,
        comment: str = "",
        deviation: int = ...,
        filling: OrderFilling | None = None,
        max_requote_retries: int = 0,
        idempotency_key: str | None = None,
    ) -> TradeResult: ...

    # sell: same shape as buy
    # close_position: ... idempotency_key: str | None = None
    # close_all:   ... idempotency_key: str | None = None

    def reconcile_order(
        self,
        idempotency_key: str,
        *,
        magic: int | None = None,
        symbol: str | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> OrderReconciliation: ...
```

```python
class OrderOutcome(StrEnum):
    FILLED = "filled"
    NOT_FILLED = "not_filled"
    UNKNOWN = "unknown"


class OrderReconciliation(MT5Model):
    outcome: OrderOutcome
    idempotency_key: str
    tag: str
    reason: str
    historical_orders: tuple[HistoricalOrder, ...] = ()
    active_orders: tuple[Order, ...] = ()
    deals: tuple[Deal, ...] = ()
    position: Position | None = None
    filled_volume: float = 0.0
    checked_from: datetime
    checked_to: datetime
```

`OrderOutcome` and `OrderReconciliation` are exported from `syntiq_mt5` and
`syntiq_mt5.orders`.

### 7.3 Key validation and deterministic tag

- Keys are non-empty, ASCII, contain no whitespace, and are at most 128
  characters. Invalid keys raise `TradeRequestError` (a `ValueError`).
- `digest = hashlib.blake2s(key.encode("ascii"), digest_size=8).digest()`
- `token = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")` → 11 chars
- `tag = f"~{token}"` → 12 chars
- Composition (prefix): `comment = tag + (" " + user_comment if user_comment else "")`.
  The tag is a **prefix**, never a suffix, so broker-appended comment suffixes
  (`[sl]`, `[tp]`, partial-fill markers) cannot truncate or displace it
  server-side.
- Enforce MT5's 31-character limit and, because the native API is byte-oriented,
  also the UTF-8 byte length ≤ 31. On overflow raise `TradeRequestError` with a
  message that tells the caller to shorten the comment or omit the key. Never
  truncate or overwrite the user comment.
- The same key produces the same tag in any process and on any platform.
- If `idempotency_key is None`, the request and comment are untouched.
- The tag is deliberately not a user-facing checksum; docs call it an
  "idempotency tag".

### 7.4 Session and adapter plumbing

- `order_send` validates the key, composes the tagged request, validates
  finiteness as today, and calls `_call("order_send", ..., idempotency_key=key)`.
- Trading helpers pass the key through to `order_send`.
- `close_all` requires a base key only when the caller supplies one; it derives
  `f"{key}:{ticket}"` per position. If a derived key exceeds 128 characters, it
  raises `TradeRequestError`. Each close is a separate order and therefore a
  separate key.
- **`close_all` partial-timeout recovery (must be documented):** if `close_all`
  raises `MT5TransportError`, closes already submitted stay submitted and later
  positions are not attempted. The exception's `idempotency_key` is the derived
  key for the ticket whose close timed out. Recovery is: (1) call
  `reconcile_order(exc.idempotency_key, magic=...)` for that ticket; (2) if the
  position is gone/still open as reported, call `close_all` again with a **fresh
  base key** — it recomputes the still-open set from `positions()`, so
  already-closed positions are skipped and remaining positions close under new
  derived keys. Never reuse the original base key to "resume": its derived keys
  would replay/conflict against the first attempt.
- `idempotency_key` + `max_requote_retries > 0` raises `TradeRequestError`
  upfront. A requote resend changes price/payload, which would conflict with the
  same key or replay the wrong attempt. Callers who need requote retries should
  omit the key and reconcile with a new key per attempt.
- Add a runtime-checkable `IdempotentAdapter` protocol in `adapter.py`:

```python
@runtime_checkable
class IdempotentAdapter(Protocol):
    def call_idempotent(
        self,
        operation: str,
        idempotency_key: str,
        /,
        *args: Any,
        **kwargs: Any,
    ) -> AdapterReply: ...
```

- `RemoteMT5Adapter` implements `call_idempotent` by setting the
  `Idempotency-Key` header and making the same single request. No automatic
  retry. `NativeMT5Adapter` and `InMemoryAdapter` need not implement it.
- Session `_call` uses `call_idempotent` when a key is supplied and the adapter
  supports the protocol; otherwise it falls back to `call`. In the fallback the
  comment tag still enables reconciliation. The `MT5Adapter` protocol is
  unchanged.
- Export `IdempotentAdapter` additively.

### 7.5 `MT5TransportError` key attachment

`MT5TransportError` gains a keyword-only `idempotency_key: str | None = None`
attribute. `RemoteMT5Adapter` sets it for all timeout, connection, HTTP-status,
and protocol failures on a keyed call. Non-keyed calls keep `None`. Native and
in-memory adapters do not raise transport errors.

Bridge-side error codes surfaced by the remote adapter:

| HTTP | Error code | `MT5TransportError.code` |
|---|---|---|
| 400 | `invalid_idempotency_key` / `idempotency_not_supported` | `-32012` |
| 409 | `idempotency_conflict` | `-32010` |
| 409 | `idempotency_in_progress` | `-32011` |
| 503 | `idempotency_cache_full` | `-32013` |
| 503 | `bridge_busy` | existing `-32000` |

The exception message includes the bridge's message; the key attribute is
always set for keyed calls.

### 7.6 Bridge idempotency cache

Only `POST /call` with operation `order_send` accepts `Idempotency-Key`. A header
on any other operation is rejected with 400 `idempotency_not_supported`.

Cache entry:

```text
key -> {
  fingerprint: str,        # sha256 of canonical JSON {operation,args,kwargs}
  state: IN_FLIGHT | DONE,
  status: int,             # cached HTTP status
  body: str,               # exact JSON response body
  expires_at: float,       # time.monotonic() based
}
```

Flow:

1. Authenticate and parse as today.
2. If a key header is present, validate it and the operation.
3. Compute the fingerprint from the decoded operation/args/kwargs with sorted
   JSON keys and compact separators. `order_send` payloads are JSON primitives.
4. `begin(key, fingerprint)`:
   - new key → insert `IN_FLIGHT`, run the backend;
   - same key + same fingerprint + `IN_FLIGHT` → `409 idempotency_in_progress`
     with `Retry-After: 1`, do not run the backend;
   - same key + same fingerprint + `DONE` and not expired → replay the cached
     status/body with `Idempotent-Replay: true`, do not run the backend;
   - same key + different fingerprint → `409 idempotency_conflict`, do not run;
   - expired entry → remove and treat as new;
   - no capacity and all entries in flight → `503 idempotency_cache_full`.
5. On success or backend exception, `complete(key, status, body)` stores the exact
   response. On lock-timeout `503 bridge_busy`, `abort(key)` removes the in-flight
   entry so a retry can run.
6. The cache is in-memory only. Bridge restart/crash loses it; the caller falls
   back to `reconcile_order`. Docs state this explicitly.

Configuration:

- `create_bridge_server(..., idempotency_ttl=600.0, idempotency_max_entries=1024)`
- `SYNTIQ_BRIDGE_IDEMPOTENCY_TTL` (seconds, default 600; `0` disables the
  feature and rejects keyed requests with 400)
- `SYNTIQ_BRIDGE_IDEMPOTENCY_MAX` (entries, default 1024)
- Validate both at startup; fail fast on invalid/non-positive values.
- Lazy cleanup on `begin`; no background thread.
- `time.monotonic()` for expiry; injectable clock for tests.

The replay is transparent to the client: the same `TradeResult` JSON is decoded
as a normal success. `Idempotent-Replay` is informational and is not exposed in
`AdapterReply` in 0.5.0.

### 7.7 Reconciliation semantics

`reconcile_order(key, ...)` computes the tag, resolves the window
(`since = now - 1h`, `until = now + 5min` by default; the 5-minute forward
buffer tolerates VPS/terminal clock skew), and queries:

- `history_orders_get(date_from=since, date_to=until)`
- `history_deals_get(date_from=since, date_to=until)`
- `orders_get()` (active orders)
- `positions()` (open positions)

All inputs are aware UTC; naive datetimes raise `ValueError`. History bounds are
converted through the broker clock. Rows are matched by `tag in comment`, then
optionally filtered by `magic` and exact `symbol`. Active orders/positions are
also filtered to the window by their setup/open time.

Strict outcome rules:

| Outcome | Condition |
|---|---|
| `FILLED` | At least one matching filled historical order (`state == FILLED`), matching deal with `volume > 0`, or matching open position. Partial fills count as `FILLED`; `filled_volume` reports the filled amount. |
| `NOT_FILLED` | No fill evidence and at least one matching historical order in `{CANCELED, REJECTED, EXPIRED}`. |
| `UNKNOWN` | No matching rows; only pending/request states; mixed fill + terminal-reject evidence; multiple ambiguous matches; or any non-conclusive combination. A matching **active (resting pending) order** in `orders_get()` with no fill/terminal evidence is `UNKNOWN` with a reason naming the pending order (ticket/state) — never `NOT_FILLED`. |

Additional rules:

- `filled_volume` = sum of matching deal volumes, or `volume_initial -
  volume_current` for a filled historical order, or the open position volume.
- `position` is the matched open position, if any.
- `historical_orders`, `active_orders`, and `deals` are the matching rows.
- `reason` is a short human-readable explanation (e.g. `"matching filled order
  123"`, `"order 456 rejected"`, `"no matching rows in window"`).
- If no tag matches and `magic`/`symbol` are supplied, a unique row matching the
  filters and window may be used as a fallback; anything non-unique is `UNKNOWN`.
- Query/transport errors propagate; they are not converted to `UNKNOWN`.
- SLTP/modify requests may not produce a deal. A matching historical order with
  `state == FILLED` is the success signal; otherwise the result is `UNKNOWN`.
- **Pending-order scope:** the helper is specified for market/immediate orders.
  A resting pending order that matches the tag is reported as `UNKNOWN`
  ("pending order NNNN still resting") until it fills, cancels, rejects, or
  expires, at which point a later reconcile returns `FILLED`/`NOT_FILLED`.
  No fourth `PENDING` outcome is added in 0.5.0; callers that need to distinguish
  "resting" inspect `active_orders` / `reason`.
- The helper does not consult the bridge cache; it is broker-state based and works
  after a bridge restart.

### 7.8 Idempotency limitations (must be documented)

- Exactly-once at the broker is impossible without broker support.
- If the bridge crashes after submitting the order but before caching the
  response, a retry can duplicate the order; use `reconcile_order`.
- The cache TTL bounds the replay window. A retry after TTL executes again.
- The cache is per bridge process; multi-worker or restarted bridges do not share
  it.
- Comment tags can be truncated by a broker/plugin; the magic/time fallback is
  best-effort only.
- A key must not be reused for a different request; the bridge returns 409.
- Keys + requote retries are rejected because each resend changes the payload.
- `close_all` timeout recovery: reconcile the failed ticket via
  `MT5TransportError.idempotency_key`, then re-call `close_all` with a fresh base
  key for the remaining open positions (§7.4).

---

## 8. Workstream C — Columnar data

### 8.1 Public API

New module `syntiq_mt5.columnar`:

```python
class CandleColumns:
    # read-only memoryview properties
    time: memoryview
    open: memoryview
    high: memoryview
    low: memoryview
    close: memoryview
    tick_volume: memoryview
    spread: memoryview
    real_volume: memoryview

    def __len__(self) -> int: ...
    @classmethod
    def empty(cls) -> CandleColumns: ...
    @classmethod
    def from_candles(cls, candles: Iterable[Candle]) -> CandleColumns: ...
    @classmethod
    def from_rows(cls, rows: Iterable[Mapping[str, object]]) -> CandleColumns: ...
    @classmethod
    def from_structured(cls, array: Any) -> CandleColumns: ...
    def to_models(self) -> tuple[Candle, ...]: ...
    def to_numpy(self) -> Any: ...
    def to_pandas(self) -> Any: ...
    def to_polars(self) -> Any: ...
    def to_arrow(self) -> Any: ...


class TickColumns:
    time: memoryview
    bid: memoryview
    ask: memoryview
    last: memoryview
    volume: memoryview
    time_msc: memoryview
    flags: memoryview
    volume_real: memoryview

    # same protocol as CandleColumns, with Tick models
```

Storage:

- Private contiguous `array.array` buffers with typecodes aligned to the native
  MT5 dtypes so `to_numpy()` / `to_polars()` need no signedness casts:
  - signed `'q'` (int64): `time`, `time_msc`, `spread`
  - unsigned `'Q'` (uint64): `tick_volume`, `real_volume`, `volume`, `flags`
  - float `'d'` (double): all price/volume-real float fields
  Constructors reject negative values for unsigned fields.
- Constructors validate equal column lengths and copy inputs once.
- Public properties return `memoryview(buf).toreadonly()`; callers cannot mutate
  the underlying buffers.
- `__len__` returns the common length; empty objects return 0.

Exporters:

| Method | Lazy import | Dtype/notes |
|---|---|---|
| `to_numpy()` | `numpy` | structured dtype matching MT5, see below |
| `to_pandas()` | `pandas` | `DataFrame` from the structured array/columns |
| `to_polars()` | `polars` | `pl.DataFrame` with one column per field |
| `to_arrow()` | `pyarrow` | `pa.Table` with one column per field |

MT5-compatible NumPy dtypes to verify against native output:

```python
CANDLE_DTYPE = [
    ("time", "<i8"),
    ("open", "<f8"),
    ("high", "<f8"),
    ("low", "<f8"),
    ("close", "<f8"),
    ("tick_volume", "<u8"),
    ("spread", "<i4"),
    ("real_volume", "<u8"),
]
TICK_DTYPE = [
    ("time", "<i8"),
    ("bid", "<f8"),
    ("ask", "<f8"),
    ("last", "<f8"),
    ("volume", "<u8"),
    ("time_msc", "<i8"),
    ("flags", "<u4"),
    ("volume_real", "<f8"),
]
```

- Missing optional library → `ImportError` with the exact install command
  (`pip install numpy`, `pip install pandas`, etc.).
- `pandas`, `polars`, and `pyarrow` are not required by `to_numpy`; each exporter
  imports only its own library.
- `to_models()` is the explicit bridge back to the Pydantic API and is allowed to
  be slower.

### 8.2 Session fetch methods

```python
class SyntiqMT5:
    def candles_columnar(
        self, symbol: str, timeframe: int, count: int, *, include_current: bool = False
    ) -> CandleColumns: ...
    def copy_rates_from_columnar(
        self, symbol: str, timeframe: int, date_from: datetime, count: int
    ) -> CandleColumns: ...
    def copy_rates_range_columnar(
        self, symbol: str, timeframe: int, date_from: datetime, date_to: datetime
    ) -> CandleColumns: ...
    def copy_ticks_from_columnar(
        self, symbol: str, date_from: datetime, count: int, flags: int
    ) -> TickColumns: ...
    def copy_ticks_range_columnar(
        self, symbol: str, date_from: datetime, date_to: datetime, flags: int
    ) -> TickColumns: ...
```

- They use the same validation and query-boundary conversion as their tuple
  counterparts.
- They consume raw adapter payloads (`_rows`) and build columns directly.
  They must not call `Candle.model_validate` / `Tick.model_validate`.
- Timestamps are normalized with the broker clock (fixed or zone) per row.
- Empty result → empty columns. Malformed raw rows → `MT5PayloadError`.
- Existing tuple-returning methods are unchanged.
- `copy_rates_chunked_columnar` is a non-goal in 0.5.0.

### 8.3 Packaging and typing

- Add optional extra: `columnar = ["numpy>=1.26"]`.
- Do not add pandas/polars/pyarrow to project dependencies.
- Mypy strict must pass without optional libraries installed. Use `TYPE_CHECKING`
  imports plus mypy per-module overrides (`ignore_missing_imports = True` for
  `numpy.*`, `pandas.*`, `polars.*`, `pyarrow.*`) or typed `Any` boundaries with
  documented return types. The implementation choice is recorded in
  `docs/DECISIONS.md`.
- Ruff's public-docstring rules apply to the new classes and methods.

### 8.4 Performance acceptance

Reference environment (dev machine, 100k rows):

- `CandleColumns` raw storage ≤ 8 MB; `TickColumns` ≤ 7 MB.
- Total process peak well below the 108 MB Pydantic baseline.
- Build time target < 0.5 s for 100k rows from raw dicts/structured arrays.
- A benchmark script (`scripts/bench_columnar.py`) records build time and peak
  memory. It is not a CI threshold; results are recorded in the PR/release notes.

---

## 9. Workstream D — Documentation and onboarding

### 9.1 Top three failure modes and snippets

Use `pymdownx.snippets` (already enabled) with runnable files under
`docs/snippets/`:

| Failure mode | Snippet file | Shows |
|---|---|---|
| Broker clock/DST drift | `docs/snippets/clock_dst.py` | `server_timezone="Europe/Athens"`, `server_now()`, `detect_server_offset`, raw `symbol_info_tick()` |
| Remote timeout / unknown order | `docs/snippets/remote_timeout.py` | `RemoteMT5Adapter` from env, `MT5TransportError.idempotency_key`, same-key retry, `reconcile_order` with FILLED/NOT_FILLED/UNKNOWN |
| Tests need a terminal | `docs/snippets/inmemory_failure.py` | `InMemoryAdapter.fail_next("order_send", code=10006)`, typed `MT5CallError`, `adapter.calls` assertion |

- Docs include the files with `--8<-- "snippets/<name>.py"`.
- `tests/test_docs_snippets.py` executes the same files. The remote snippet reads
  `SYNTIQ_BRIDGE_URL` / `SYNTIQ_BRIDGE_TOKEN`; the test starts a local
  `create_bridge_server` with `InMemoryAdapter` and sets both env vars.
- Shell-only blocks (bridge install/run) are not executed.
- The snippets are adjacent to the comparison table (e.g. Material tabs or
  `<details>`), not buried in a separate page.

### 9.2 Comparison table and stale facts

- `README.md` comparison table gains the missing remote/Windows row so it matches
  `docs/index.md` (10 rows).
- Link the server-time, remote, and terminal-test rows to their snippets.
- Replace "216 contract tests" with "300+ contract tests" (or the final count).
- `docs/quickstart.md`: Python 3.12+ → 3.11+.
- `docs/remote.md`: import `constants` in the client snippet; remove the
  incomplete Wine Dockerfile; keep the Windows VPS + SSH/Tailscale guidance.
- `docs/api-session.md`: add `MT5TransportError`, `IdempotentAdapter`,
  `OrderOutcome`, `OrderReconciliation`, `CandleColumns`, `TickColumns`, and the
  new session methods.
- `docs/market-data.md`: document `server_timezone`, per-timestamp conversion,
  raw `SymbolTick` as the clock probe, history input conversion, DST limits, and
  columnar fetch methods.
- `docs/trading.md`: document idempotency keys, comment tags, requote restriction,
  bridge replay, and reconciliation.
- `docs/remote.md`: document `Idempotency-Key`, TTL/max env vars, replay/in-flight/
  conflict semantics, bridge restart limits, and the timeout recipe.
- `docs/concepts.md`: update time semantics and add the remote idempotency layer.
- `CHANGELOG.md`: 0.5.0 section covering all four workstreams.

---

## 10. API and data-model changes

| Symbol | Kind | Change | Compatibility |
|---|---|---|---|
| `SyntiqMT5.__init__` | constructor | add `server_timezone` | additive kwargs |
| `SyntiqMT5.server_offset` | property | new read-only fixed offset | additive |
| `SyntiqMT5.server_timezone` | property | new read-only zone | additive |
| `SyntiqMT5.refresh_server_offset` | method | new | additive |
| `SyntiqMT5.order_send` | method | add kw-only `idempotency_key` | additive |
| `SyntiqMT5.buy/sell/close_position/close_all` | methods | add kw-only `idempotency_key` | additive |
| `SyntiqMT5.reconcile_order` | method | new | additive |
| `SyntiqMT5.*_columnar` | methods | five new fetch methods | additive |
| `OrderOutcome` | StrEnum | new | additive |
| `OrderReconciliation` | frozen model | new | additive |
| `CandleColumns` / `TickColumns` | classes | new | additive |
| `IdempotentAdapter` | Protocol | new | additive |
| `MT5TransportError.__init__` | error | add kw-only `idempotency_key` attribute | additive |
| `_history_query` | internal | shift inputs to broker wall time | behavior fix |
| `SymbolTick` | model | unchanged; documented raw | no change |

No fields are removed from `TradeRequest`, `TradeResult`, or any model. The
idempotency tag lives only in `TradeRequest.comment`; no native request field is
added.

---

## 11. Bridge wire contract

| Item | Contract |
|---|---|
| Header | `Idempotency-Key: <key>` on `POST /call` |
| Allowed op | `order_send` only |
| Replay | Original HTTP status/body; `Idempotent-Replay: true` |
| In flight | `409 {"error":"idempotency_in_progress","message":"..."}` + `Retry-After: 1` |
| Conflict | `409 {"error":"idempotency_conflict","message":"..."}` |
| Invalid key | `400 {"error":"invalid_idempotency_key","message":"..."}` |
| Unsupported op | `400 {"error":"idempotency_not_supported","message":"..."}` |
| Cache full | `503 {"error":"idempotency_cache_full","message":"..."}` |
| Busy | Existing `503 {"error":"bridge_busy"}` before the backend; key aborted |
| Success body | Unchanged `{"value": ..., "error": {"code": ..., "message": ...}}` |

The existing unauthenticated `/health` and authenticated `/call` shapes are
unchanged for non-keyed requests.

---

## 12. Error model

| Situation | Error |
|---|---|
| Invalid key/comment/tag or key+requote combination | `TradeRequestError` (ValueError) |
| Invalid constructor combinations / unknown zone | `ValueError` |
| Refresh in timezone mode or detection failure | `MT5StateError` |
| Remote timeout/HTTP/protocol on a keyed call | `MT5TransportError` with `idempotency_key` |
| Malformed columnar raw rows | `MT5PayloadError` |
| Missing optional exporter | `ImportError` with install hint |
| Reconcile query errors | Propagate the underlying `MT5Error` subclass |
| Bridge validation/idempotency errors | HTTP 4xx/5xx + JSON; mapped by the client as above |

---

## 13. Edge cases

### Clock

- Both `server_offset` and `server_timezone` → `ValueError`.
- Unknown zone → `ValueError`; include the zone name and Windows `tzdata` hint.
- Naive datetime input to any query/reconcile window → `ValueError`.
- Non-datetime query input → `TypeError`.
- DST spring-forward and fall-back transitions; +05:30 zone; fixed +03:00 zone.
- A range crossing a transition; a chunked range crossing a transition.
- `symbol_info_tick()` remains raw in both modes.
- No implicit refresh on any read/trade path; explicit `refresh_server_offset`
  raises on detection failure and leaves the previous offset unchanged.
- Offline/no adapter: existing `MT5StateError` behavior unchanged.

### Idempotency

- Same key, same request: one backend execution; subsequent calls replay.
- Same key, different request: 409, backend not executed.
- Concurrent same-key requests: one executes; the other gets 409 in-progress.
- Client timeout after backend success: retry with same key replays the result.
- Bridge restart: cache empty; retry executes; reconcile uses broker state.
- TTL expiry: retry executes again; docs warn.
- Cache full: 503 before backend; in-flight entries are not evicted.
- Backend exception: 500 cached and replayed until TTL.
- Key on non-`order_send` op: 400.
- Key + requote retries: rejected before any network call.
- Comment exactly at the 31-character/byte boundary; one over → `TradeRequestError`.
- Non-ASCII key → `TradeRequestError`; non-ASCII comment uses byte-length check.
- `close_all` derives per-ticket keys; one failing close leaves others unaffected
  until the caller retries/reconciles.
- Reconciliation: filled order, filled deal, open position, partial fill, pending
  order, rejected/canceled/expired order, empty window, mixed evidence,
  duplicate matches, magic/symbol filters, naive datetime.

### Columnar

- Empty result; one row; 100k rows.
- Raw list[dict], numpy structured array, tuple rows.
- DST zone normalization parity with tuple methods.
- `time_msc` preserved.
- Read-only properties reject mutation.
- Missing each optional library → `ImportError`.
- Malformed row → `MT5PayloadError` with row context.
- No Pydantic validation calls in the columnar path.
- Non-contiguous / mismatched column lengths rejected by constructors.

### Docs

- Snippets run from a clean checkout with no terminal.
- Remote snippet uses a local bridge in tests; public snippet uses env vars.
- `mkdocs build --strict` catches broken snippet includes and links.
- Stale numbers and Python version corrected.

---

## 14. Test plan

| File | Coverage |
|---|---|
| `tests/test_broker_clock.py` (extend) | constructor validation, fixed offset regression, zone mode, properties, refresh |
| `tests/test_broker_clock_dst.py` (new) | per-timestamp normalization across spring/fall transitions, +05:30, ranges, chunked |
| `tests/test_utc_normalization.py` (extend) | zone normalization for all models; SymbolTick stays raw |
| `tests/test_history_query.py` (new/extend) | history inputs shifted like rates/ticks; orders/deals/position filters; naive rejection |
| `tests/test_idempotency.py` (new) | key validation, deterministic tag, comment composition/limits, helper pass-through, close_all derivation, requote rejection |
| `tests/test_reconcile.py` (new) | FILLED/NOT_FILLED/UNKNOWN matrix, partial, pending, mixed, empty, filters, windows |
| `tests/test_remote_bridge.py` (extend) | header validation, replay, in-flight, conflict, TTL, cache full, backend exception, restart, keyed timeout |
| `tests/test_columnar.py` (new) | buffers, read-only views, constructors, exporters, dtype/shape, empty, malformed, no Pydantic |
| `tests/test_docs_snippets.py` (new) | executes the three snippet files; local bridge for remote |
| Existing 311 tests | must remain green; only history-boundary expectations updated where required |

Test style follows the repo: `pytest`, `pytest.mark.parametrize` where useful,
`monkeypatch` for datetime/clock, `InMemoryAdapter` for state, no network except
a loopback bridge, no sleeps where an injectable clock works.

---

## 15. Release and rollout

1. Implement Workstream A + tests; run the full quality gate.
2. Implement Workstream B + tests; run the gate.
3. Implement Workstream C + tests; run the gate.
4. Implement Workstream D + docs/snippet tests; run `mkdocs build --strict`.
5. Add `docs/DECISIONS.md` entries (clock model, tag format, bridge cache,
   columnar typing, history-input change).
6. Update `CHANGELOG.md`, bump `pyproject.toml` to 0.5.0, refresh `uv.lock`.
7. Run on Ubuntu and Windows; confirm CI matrix and docs job.
8. Manual gates on a real Windows MT5 terminal/bridge (below).
9. Commit in small concerns; tag `v0.5.0` only after the gates pass.

No Dockerfile is added: this is a library plus a stdlib bridge, and the existing
CI package/docs jobs are the production gates. The incomplete Wine Dockerfile is
removed rather than presented as supported.

---

## 16. Manual verification gates

These cannot be proven on the Linux dev box; record evidence in the release PR.

| Gate | Procedure | Pass condition |
|---|---|---|
| History input semantics | On a Windows MT5 terminal, create/find a deal at a known broker wall time; query a narrow UTC window with `history_deals_get`; compare with raw MT5 and with the returned normalized times. | The query includes the deal and inputs/outputs use one consistent convention. If MT5 expects UTC, stop and amend this spec before merging. |
| Comment/tag limit | Submit orders with 18/19-character comments plus the tag; submit a multi-byte comment; inspect `TradeResult.comment` and raw MT5 order/deal comments. | The tag survives; overflow is rejected before send; no silent truncation of user text. |
| Native dtypes | On Windows, compare `copy_rates_*` / `copy_ticks_*` structured dtypes with `CandleColumns.to_numpy()` / `TickColumns.to_numpy()`. | Field names, order, and dtypes match. |
| Remote timeout replay | Point a client at a local/Windows bridge; block `order_send` past the client timeout; retry with the same key. | Backend runs once; retry returns the cached result; `MT5TransportError.idempotency_key` is set on the timeout. |
| Bridge restart | Complete a keyed order, restart the bridge, retry with the same key. | Retry executes again; `reconcile_order` still reports the broker outcome. |

---

## 17. Definition of done

- [ ] All acceptance criteria below pass.
- [ ] Existing 311 tests plus new tests pass on Ubuntu and Windows, Python 3.11–3.13.
- [ ] `ruff format --check`, `ruff check`, `mypy src` strict, `pytest`, and
      `mkdocs build --strict` pass.
- [ ] No public API removals/renames; old snippets still valid.
- [ ] No hard NumPy/Pandas/Polars/PyArrow dependency; `tzdata` is Windows-only.
- [ ] `uv.lock` updated; CI `--locked` jobs pass.
- [ ] Docs snippets are tested and included via `pymdownx.snippets`.
- [ ] `CHANGELOG.md` and `docs/DECISIONS.md` updated; version is 0.5.0.
- [ ] Manual Windows gates recorded in the release PR.
- [ ] Reviewer and security review completed.

### Acceptance criteria by workstream

**Clock**

- [ ] `server_timezone` normalizes Candle/Tick/Position/Order/HistoricalOrder/Deal
      per timestamp across both DST transitions.
- [ ] Fixed `server_offset` behavior is unchanged; existing tests pass.
- [ ] Constructor validation (mutual exclusion, unknown zone) raises
      `ValueError` with actionable messages.
- [ ] `server_now()` is correct in fixed, zone, and no-clock modes.
- [ ] `symbol_info_tick()` is raw in all modes and documented as the probe.
- [ ] `_history_query` inputs are converted consistently with outputs; tests and
      manual gate cover it.
- [ ] `copy_rates_range` / `copy_ticks_range` boundaries convert per instant;
      `copy_rates_chunked` inherits.
- [ ] `refresh_server_offset` updates fixed mode, raises in zone mode, and raises
      on detection failure.
- [ ] No implicit TTL refresh exists; reads/trades never issue a hidden tick
      call. Explicit refresh behavior is documented.
- [ ] Fall-back ambiguity (`fold=0`) and spring-forward behavior are documented.

**Idempotency**

- [ ] `idempotency_key` is kw-only on `order_send`, `buy`, `sell`,
      `close_position`, and `close_all`; omitting it leaves payloads unchanged.
- [ ] Tags are deterministic, 12 characters, and preserve user comments; overflow
      raises; no silent truncation.
- [ ] `MT5TransportError.idempotency_key` is set on keyed transport/protocol/HTTP
      failures and `None` otherwise.
- [ ] Bridge replays completed keys, rejects in-flight/conflicting keys, validates
      keys/ops, enforces TTL/max entries, and caches backend errors.
- [ ] `IdempotentAdapter` is runtime-checkable; remote implements it; session
      falls back to the comment tag for other adapters.
- [ ] Key + requote retries are rejected before the network call.
- [ ] `close_all` derives per-ticket keys and documents how to reconcile them.
- [ ] `reconcile_order` returns exactly `FILLED`, `NOT_FILLED`, or `UNKNOWN` per
      the table, with tests for every branch.
- [ ] Docs state the exact-once limits, bridge restart behavior, TTL, and
      reconciliation recipe.

**Columnar**

- [ ] `CandleColumns` / `TickColumns` use contiguous `array('q')` (signed:
      `time`/`time_msc`/`spread`), `array('Q')` (unsigned: `tick_volume`/
      `real_volume`/`volume`/`flags`), and `array('d')` buffers aligned with the
      native MT5 dtypes, and expose read-only views.
- [ ] `from_candles`, `from_ticks`, `from_rows`, `from_structured`, `empty`, and
      `to_models` work; mismatched lengths are rejected.
- [ ] `.to_numpy()`, `.to_pandas()`, `.to_polars()`, `.to_arrow()` are lazy,
      return the expected types, and raise clear `ImportError`s when missing.
- [ ] NumPy dtype names/order/types match native MT5 (manual gate).
- [ ] Five session columnar fetch methods match tuple-method behavior, including
      zone normalization, empty results, and malformed-row errors.
- [ ] The columnar path performs no Pydantic model validation.
- [ ] 100k-row benchmark recorded; memory and time targets met or explained.
- [ ] `mypy` strict passes with no optional libraries installed.

**Docs**

- [ ] Top three failure modes each have a tested snippet adjacent to the table.
- [ ] README and homepage tables agree (10 rows) and link to snippets.
- [ ] "216 tests" and Python 3.12 claims are corrected.
- [ ] Remote snippet imports `constants`; Wine Dockerfile is removed.
- [ ] API reference includes all new public symbols.
- [ ] `mkdocs build --strict` passes.
