# Decision log

## 2026-12-10 — Broker clock: IANA per-timestamp conversion, raw SymbolTick probe (Workstream A)

**Context.** MT5 encodes broker server wall-clock time as UTC epoch values.
A single fixed `server_offset` is wrong for any range spanning a DST
transition (UTC+2 <-> UTC+3), and converting with *today's* offset corrupts
historical rows. There is also no way to convert a timestamp that was
already normalised.

**Decision.** The primary path is `server_timezone="<IANA name>"`
(`ZoneClock`): each broker timestamp is converted with the UTC offset in
effect at that instant (`wall.replace(tzinfo=zone).astimezone(UTC)`), and
each query bound is converted the inverse way at its own instant.
`server_offset` remains for fixed-offset brokers (`FixedOffsetClock`),
refreshed only explicitly via `refresh_server_offset(symbol)` — no implicit
tick calls before reads/trades. `symbol_info_tick()` deliberately stays
raw broker wall clock: it is the probe `detect_server_offset()` derives
offsets from, so normalising it would be circular. Windows gets the IANA
database via the Windows-only `tzdata` dependency.

**Rejected alternatives.** Implicit TTL auto-refresh of a fixed offset
(extra tick call before every read/write; still wrong for historical DST
spans); normalising `SymbolTick` like every other model (breaks detection).

**Consequences.** Long-running sessions survive DST without drifting an
hour. Fall-back repeated wall-clock hours remain ambiguous in MT5's
encoding; conversion uses `fold=0` (first occurrence), documented as a
limitation.

## 2026-12-10 — History query inputs shifted to broker wall time (Workstream A)

**Context.** `history_orders_get` / `history_deals_get` date bounds were
sent as true UTC (`_range`) while returned `Deal` / `HistoricalOrder`
timestamps were normalised back to true UTC — inputs and outputs disagreed
by the broker offset, silently querying the wrong window.

**Decision.** `_history_query` is an instance method and shifts both
bounds through the same broker-clock conversion as rates/ticks
(`_server_range`), so query windows match normalised outputs.

**Consequences.** History windows now align with rates/ticks behaviour in
both fixed-offset and timezone modes. Unit-verified; live-terminal
confirmation is part of the pending Windows gate before tagging 0.5.0.

## 2026-12-10 — Idempotency: prefixed comment tag + bridge cache on its own lock (Workstream B)

**Context.** A remote `order_send` timeout leaves the broker outcome
unknown (the bridge may have filled it), and MT5 has no client-supplied
idempotency key or `external_id` on requests. The bridge serialises all
backend calls behind one RLock, so a naive dedup check placed under that
lock would make duplicate in-flight retries wait for the terminal call
instead of failing fast.

**Decision.** Two cooperating layers, both opt-in via kw-only
`idempotency_key`: (1) a deterministic 12-character tag
(`~` + base64url of `blake2s(key, digest_size=8)`) **prefixed** to the
MT5 comment — prefix so broker-appended suffixes (`[sl]`, `[tp]`, partial
fills) can never truncate it; the composed comment must fit 31 characters
and 31 UTF-8 bytes or `TradeRequestError` is raised before sending, never
truncating user text. (2) A bridge-side dedup cache for `order_send`
guarded by its *own lightweight lock*, claimed before the backend RLock:
in-flight duplicates get an immediate `409`, completed keys replay the
cached response, same-key/different-payload is a `409` conflict. Keys on
transport errors ride along as `MT5TransportError.idempotency_key`;
`reconcile_order()` covers the bridge-restart case from broker state.

**Rejected alternatives.** Content-hash auto-dedup (two legitimately
identical orders would collapse into one); suffix tag (truncatable by
broker suffixes); dedup under the backend RLock (in-flight duplicates
block instead of returning 409 immediately).

**Consequences.** Same-key retries are safe while the bridge lives
(10-minute TTL, 1024 entries); after a restart, reconciliation — not
replay — is the recovery path. Keyed sends cannot combine with
`max_requote_retries > 0` because each resend changes the payload.

## 2026-12-10 — Columnar storage: contiguous stdlib array + memoryview (Workstream C)

**Context.** Tuple APIs build one Pydantic model per row (~108 MiB peak
for 100k candles). Columnar exports must stay low-RAM on small machines
and must not make NumPy/Polars hard dependencies.

**Decision.** `CandleColumns` / `TickColumns` store contiguous stdlib
`array` buffers (`'q'` signed time/`time_msc`/`spread`, `'Q'` unsigned
`tick_volume`/`real_volume`/`volume`/`flags` matching native MT5 dtypes,
`'d'` floats) exposed as read-only memoryviews. Exporters feed those
buffers directly (`np.frombuffer`, buffer protocol) — never
`.tolist()` intermediate Python object lists. NumPy is only the optional
`columnar` extra; pandas/Polars/PyArrow are lazily imported by their own
exporter.

**Rejected alternative.** Storing rows as tuples/dicts and converting on
export (rebuilds the object graph the columnar path exists to avoid).

**Consequences.** 100k rows build in ~0.23s using ~6.1 MiB; the fetch
methods bypass Pydantic entirely while keeping identical clock
normalisation.

## 2026-12-10 — Columnar exporter typing (Workstream C)

**Context.** `CandleColumns`/`TickColumns` export to NumPy, pandas, Polars,
and PyArrow. None of those libraries may become a hard dependency, and
`mypy --strict` must pass in environments where they are not installed
(the base dev environment and Linux CI). On Windows CI, NumPy arrives
transitively via the MetaTrader5 dependency, so a fix must work whether
or not the libraries are present.

**Decision.** Exporters are annotated `-> Any` (documented structured
dtype / DataFrame / Table return shapes) and import their library lazily
inside the method. `mypy.ini` gains per-module
`ignore_missing_imports = True` overrides for `numpy.*`, `pandas.*`,
`polars.*`, and `pyarrow.*`. The libraries are loaded with
`importlib.import_module` rather than static imports: on Windows CI NumPy
2.5 (transitive via MetaTrader5) is installed, and its stubs use PEP 695
`type` statements that this package's `python_version = 3.11` target
cannot parse — and no per-module mypy option (`follow_imports`,
`ignore_errors`, `exclude`) prevents mypy from parsing a statically
imported stub, so the imports are simply never static.

**Rejected alternative.** `# type: ignore[import-not-found]` on the lazy
imports: under strict mode's unused-ignore checking it fails on Windows,
where NumPy is installed and the ignore becomes unused.

**Consequences.** Base installs stay dependency-free beyond Pydantic;
`pip install "syntiq-mt5[columnar]"` adds NumPy for `to_numpy()`. pandas,
Polars, and PyArrow remain user-installed and are imported only by their
own exporter.
