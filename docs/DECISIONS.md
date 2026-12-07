# docs/DECISIONS.md

Remote execution architecture decisions (syntiq-mt5 v0.3.0)
Status: approved — phase 3 design record
Source of truth: docs/SPEC.md (locked), v0.2.0 contracts (non-negotiable)

## Architecture overview

Single-process client (Linux/macOS/Windows) → sync httpx.Client → HTTP/1.1
keep-alive → bridge server (Windows/Wine host) → MetaTrader5 terminal.

Components:
- `syntiq_mt5.remote.RemoteMT5Adapter` — client transport, implements `MT5Adapter`.
- `syntiq_mt5._internal.codec` — pure-stdlib JSON wire codec shared by both ends.
- `syntiq_mt5.bridge` — stdlib `ThreadingHTTPServer`; `POST /call`, `GET /health`.
- `syntiq_mt5.session.SyntiqMT5` — unchanged; consumes `AdapterReply` from the adapter.

Boundaries:
- Client side: optional `remote` extra (`httpx>=0.27`); nothing else new.
- Bridge side: stdlib + `MetaTrader5` only; zero third-party deps.
- MT5 terminal state stays process-global on the bridge host; bridge is
  effectively single-client (serialized MT5 access).

Data flow (one call): session validates input → adapter `encode(args)` →
`POST /call {"operation","args","kwargs"}` → bridge decodes → `RLock` →
`backend.op(*args, **kwargs)` + `backend.last_error()` atomically →
`200 {"value": encode(result), "error": {...}}` → client `decode(value)` →
`AdapterReply` → session maps `failed` → `MT5CallError` or returns data.

## Data model / wire format

No persistent datastore (stateless bridge; state lives in the MT5 terminal).
The wire format is the data model:

Request `POST /call`: `{"operation": str, "args": [...], "kwargs": {...}}`
Response `200`: `{"value": <encoded>, "error": {"code": int, "message": str}}`
Error responses `400/401/500`: `{"error": {"code": int, "message": str}}`
`GET /health`: `{"status": "ok"}`

Wire tags (codec): `__mt5_dt__`, `__mt5_struct__`, `__mt5_tuple__`,
`__mt5_array__`.

## API contract (new surface)

`RemoteMT5Adapter(base_url, *, token=None, timeout=10.0)`
- `health() -> dict`
- `call(operation, /, *args, **kwargs) -> AdapterReply` (MT5Adapter protocol)
- `close()`, `__enter__`/`__exit__`
- Raises `MT5TransportError(MT5Error)` on transport/auth/protocol failure;
  returns `AdapterReply(failed=True)` for MT5-level errors so `session._call`
  keeps raising `MT5CallError` (v0.2.0 contract preserved).

Bridge: `create_bridge_server(host, port, *, token, backend=None) -> ThreadingHTTPServer`;
`main()` CLI reads `SYNTIQ_BRIDGE_HOST`/`SYNTIQ_BRIDGE_PORT`/`SYNTIQ_BRIDGE_TOKEN`.

Errors: `MT5TransportError` exported from `syntiq_mt5` (`__init__.py`, `__all__`).

## Folder structure

```
src/syntiq_mt5/
  __init__.py        export MT5TransportError (unchanged otherwise)
  adapter.py         unchanged (MT5Adapter protocol, AdapterReply)
  errors.py          + MT5TransportError(MT5Error)
  remote.py          NEW: RemoteMT5Adapter
  bridge.py          NEW: ALLOWED_OPS, create_bridge_server, handler, main
  _internal/
    codec.py         NEW: encode/decode wire tags
  session.py         unchanged
tests/
  test_remote_bridge.py  NEW: fake-backend bridge + real client round trips
pyproject.toml       remote extra, syntiq-mt5-bridge entry point, httpx in dev
docs/
  DECISIONS.md       this file
  remote.md          planned deployment guide (per SPEC acceptance criteria)
```

## Decisions

Each decision: ID, decision, rationale, consequences.

### D-remote-1 — Wire codec: JSON over HTTP/1.1 keep-alive, tag-based envelopes

**Decision:** Pure-stdlib JSON wire codec in `src/syntiq_mt5/_internal/codec.py`, shared by bridge and client. Envelope tags:
- `datetime` → `{"__mt5_dt__": "<isoformat>"}` (tz-aware only)
- MT5 namedtuple (`hasattr(v, "_asdict")`) → `{"__mt5_struct__": {field: encode(v)}}`
- `tuple` → `{"__mt5_tuple__": [encode(x), ...]}` (checked after namedtuple)
- NumPy structured array (`hasattr(v,"dtype") and v.dtype.names`, duck-typed, no numpy import) → `{"__mt5_array__": {"cols": [...], "rows": [[...], ...]}}`, scalars via `.item()`
- `list`/`dict` recurse; `str/int/float/bool/None` passthrough; numpy scalars via `.item()`; anything else → `TypeError`.

`decode` inverts: dt → `datetime.fromisoformat`; struct → `types.SimpleNamespace(**dict)`; tuple → `tuple`; array → `list[dict]`; containers recurse. Single-tag-key dicts only; a dict field literally named `__mt5_dt__`/etc. would collide (accepted risk — MT5 field names never use that prefix).

No pickle/RPyC/gRPC/WebSocket (spec non-goal).

**Rationale:** JSON is the lowest common denominator across Linux client / Windows bridge; stdlib-only on the bridge is a hard spec requirement; tags make round-trip typing explicit rather than relying on positional conventions.

**Consequences:** Bridge must `encode` every native return before `json.dumps` (numpy scalars → `.item()`); client must `decode` before handing results to `session`, which expects native-shaped payloads (namedtuples → SimpleNamespace → `vars()` → `_mapping`). One round of encoding on each side adds small CPU cost, negligible vs MT5 round-trip.

### D-remote-2 — ALLOWED_OPS contents

**Decision:** `ALLOWED_OPS` is the SPEC §6.2 set **plus `login`**:

initialize, shutdown, version, login, account_info, terminal_info,
positions_get, positions_total, symbols_get, symbols_total, symbol_select,
symbol_info, symbol_info_tick, copy_rates_from, copy_rates_from_pos,
copy_rates_range, copy_ticks_from, copy_ticks_range, market_book_add,
market_book_get, market_book_release, orders_get, orders_total, order_check,
order_send, order_calc_margin, order_calc_profit, history_orders_get,
history_deals_get, history_orders_total, history_deals_total, last_error

(34 entries; `frozenset[str]`.)

**Rationale:** SPEC §6.2's list omits `login`, but `SyntiqMT5.login()` unconditionally calls `_call_bool("login", ...)` — without it, `SyntiqMT5(adapter=RemoteMT5Adapter(...)).login()` would get `400`. `last_error` is included for completeness/debugging even though the session never calls it directly (the adapter owns `last_error`).

**Consequences:** Any operation outside this set → bridge `400` → client `MT5TransportError(400)`. The allowlist is the bridge's only authorization boundary for MT5 surface area.

### D-remote-3 — MT5TransportError code mapping

**Decision:**

| Situation | HTTP | Client-side exception | `.code` | `.message` |
|---|---|---|---|---|
| Missing/invalid Bearer token | 401 | `MT5TransportError` | 401 | auth detail |
| Operation not in ALLOWED_OPS | 400 | `MT5TransportError` | 400 | disallowed op |
| Malformed JSON request body | 400 | `MT5TransportError` | 400 | parse detail |
| Backend operation raises exception | 500 | `MT5TransportError` | 500 | exception detail |
| Connect refused / timeout / network | — | `MT5TransportError` | -32000 | transport detail |
| Non-JSON / unexpected response body | — | `MT5TransportError` | -32001 | protocol detail |
| MT5 returns error sentinel (bridge `200` + error field) | 200 | `MT5CallError` via `session._call` | `last_error.code` | `last_error.message` |

`MT5TransportError(MT5Error)` inherits `(operation, code, message)`; no new constructor.

**Rationale:** SPEC §8 wants transport failures as `MT5TransportError` with preserved `.operation/.code/.message`. But v0.2.0's `session._call` maps `AdapterReply.failed=True` → `MT5CallError` — that contract is non-negotiable. Splitting by layer: bridge HTTP/transport/protocol problems → `MT5TransportError` raised directly from `RemoteMT5Adapter.call()` (session never sees them); genuine MT5 failures → bridge returns `200` with an `error` field → client returns `AdapterReply(failed=True, error=ErrorInfo(...))` → `session._call` raises `MT5CallError` exactly as the native adapter does. Both preserve `.operation/.code/.message`.

`order_send` over remote: invoked at most once per `call()`; a timeout raises `MT5TransportError(-32000)` — the broker outcome is unknown to the caller (spec non-goal: no retry, prevents double fills).

**Consequences:** Users catching `MT5CallError` for MT5 failures see no behavior change on remote. Users must catch `MT5TransportError` separately for network/auth problems. Code 500 means "bridge backend exploded", not "MT5 rejected the trade".

### D-remote-4 — Token resolution order

**Decision:**
- Bridge (`main`): `SYNTIQ_BRIDGE_TOKEN` required; missing or empty → fail fast on startup (stderr + non-zero exit) before binding the port.
- Client (`RemoteMT5Adapter.__init__`): explicit `token=` kwarg wins; else `SYNTIQ_BRIDGE_TOKEN` env; else raise `ValueError` at construction time (not at import).
- Verification: `hmac.compare_digest` on the bearer value against the configured token; `Authorization: Bearer <token>` header; missing/wrong → `401`.

**Rationale:** Single static token (spec decision); explicit parameter supports scripting/dev; env fallback supports CI and long-running processes; `ValueError` at `__init__` fails fast rather than on first call. Bridge cannot safely run without a token — fail-fast prevents an accidental open bridge on `127.0.0.1`.

**Consequences:** Token rotation requires bridge restart (accepted, per spec non-goal). Client without any resolvable token cannot be constructed — construction is the gate, not first call.

### D-remote-5 — No-retry policy

**Decision:** No automatic retries anywhere: `httpx.Client` uses defaults (no transport retries); `RemoteMT5Adapter.call()` performs exactly one HTTP request; `order_send` and every other operation cross the adapter seam at most once; timeouts, connection errors, and `500` responses raise `MT5TransportError` immediately.

**Rationale:** Prevents double fills on `order_send` and idempotency-unsafe operations (spec non-goal #4, goal #5). Retries belong to the strategy layer, not the transport.

**Consequences:** A `timeout` on `order_send` leaves the broker outcome unknown; callers must reconcile via `positions()`/`history_deals_get()` on the next call. Simpler client code, no retry/backoff configuration surface.

### D-remote-6 — datetime / struct / array encoding

**Decision:** As specified in D-remote-1:
- `datetime`: `isoformat()` on encode; `datetime.fromisoformat()` on decode (Python ≥3.11 round-trips offsets; session guarantees tz-aware inputs before the adapter seam, so naive datetimes never reach the codec from `SyntiqMT5`).
- Namedtuples (all MT5 return shapes: account_info, symbol_info, ticks, candles, trades, etc.) → `SimpleNamespace`; session `_mapping` handles these via `__dict__`/`vars()`.
- Plain tuples (e.g. `version()`) → `tuple`; session unpacks positionally.
- NumPy structured arrays (copy_rates_* / copy_ticks_* payloads) → `list[dict]` with explicit `cols`/`rows`; session `_rows` does `tuple(...)` of dicts; each dict is a `Mapping` for `_mapping`/`model_validate`.

**Rationale:** Preserves every v0.2.0 session ingestion path (`_mapping` accepts `Mapping`, `_asdict`, `__dict__`, dtype-names fallback; `_rows` does `tuple(value)`; `_parse_model` does `model_validate(mapping)`). Duck-typed detection avoids importing numpy on the bridge/client.

**Consequences:** `SimpleNamespace` is not a `Mapping` but has `__dict__` — `_mapping`'s third branch handles it. Dicts from array decoding hit the first branch. Pydantic v2 `model_validate` accepts plain dicts. No session changes required (see D-remote-10).

### D-remote-7 — httpx import: lazy at construction, not module import time

**Decision:** `remote.py` does `try: import httpx except ImportError: httpx = None` at module level; `RemoteMT5Adapter.__init__` raises `ImportError('pip install "syntiq-mt5[remote]"')` when `httpx is None`. The module itself imports cleanly without `httpx`.

**Rationale:** Reconciles SPEC goal 3 ("importing RemoteMT5Adapter ... raises ImportError") with SPEC §6.3 ("lazy httpx import ... in `__init__`") and with `py.typed`/mypy strictness on `src/`: `import syntiq_mt5` and `import syntiq_mt5.remote` must work in environments without `httpx` (e.g. Linux CI that only type-checks), while construction — the first moment a transport is needed — fails with the exact mandated message.

**Consequences:** Type checkers see an optional `httpx`; code guards every use with the `None` check + `assert`/`cast`. The ImportError message is checked by contract test (SPEC acceptance #7).

### D-remote-8 — Bridge backend injectability

**Decision:** `create_bridge_server(host, port, *, token, backend=None)`. `backend=None` resolves `importlib.import_module("MetaTrader5")` **inside the factory**, never at module import. Tests inject a fake backend object exposing the same callable surface + `last_error()`. `bridge.py` imports only stdlib; it imports on Linux without MetaTrader5.

**Rationale:** SPEC §6.2 requires an injectable backend for tests and stdlib-only bridge. Module-level `import MetaTrader5` would break bridge import on non-Windows/CI and contradict "zero third-party deps inside Wine/Windows" being a runtime, not install-time, concern — but keeping the import out of module scope keeps `bridge.py` importable everywhere.

**Consequences:** `main()` calls the factory; if MetaTrader5 is unavailable on the bridge host, startup fails with a clear error. Tests never touch real MT5. The handler closes over `server.backend`, `server.token`, `server.lock`.

### D-remote-9 — Bridge server reliability

**Decision:** `ThreadingHTTPServer` with `protocol_version = "HTTP/1.1"`; one shared `threading.RLock` on the server instance acquired for the whole sequence `backend.op(*args, **kwargs)` + `backend.last_error()` (serializes all MT5 access on the bridge — see risks). Every handler path wrapped so exceptions → structured `500` JSON; malformed JSON → `400`; unknown routes → `400`/`404` structured JSON; `Content-Length` always set so keep-alive works. `log_message` silenced. `main()` blocks on `serve_forever()`; `KeyboardInterrupt` shuts down gracefully.

**Rationale:** The bridge must never crash a server thread (SPEC §6.2); a single server-level RLock makes op + last_error atomic across concurrent callers on the bridge host.

**Consequences:** Bridge serializes all calls (single client assumption honored); no per-connection state beyond the request; errors never leak tracebacks to clients (security + clean contract).

### D-remote-10 — session.py compatibility: zero changes

**Decision:** No changes to `src/syntiq_mt5/session.py`.

**Verification:**
- Inbound args: `SyntiqMT5` already shifts datetimes to server time (`_server_utc`) and rejects naive datetimes before the adapter seam, so codec receives only tz-aware datetimes → ISO strings → bridge decodes to aware datetimes → MT5 native accepts them.
- Outbound results: decode yields `SimpleNamespace` (structs), `tuple` (tuples), `list[dict]` (arrays), primitives — all digestible by `_mapping` (Mapping / `_asdict` / `__dict__` branches) and `_rows` (`tuple(value)`); Pydantic v2 `model_validate` accepts the resulting dicts.
- Error path: MT5-level failures come back as `AdapterReply(failed=True, error=ErrorInfo(...))` → `session._call` raises `MT5CallError` exactly like `NativeMT5Adapter`. Transport failures raise `MT5TransportError` from `call()` itself, propagating through `_call` untouched.

**Consequences:** All 216 v0.2.0 contract tests remain untouched; the remote adapter is a drop-in `MT5Adapter` implementation. Minimal-risk integration.

### D-remote-11 — Packaging

**Decision:** `pyproject.toml`:
- version `0.2.0` → `0.3.0`
- `[project.optional-dependencies] remote = ["httpx>=0.27"]`
- `[project.scripts] syntiq-mt5-bridge = "syntiq_mt5.bridge:main"`
- add `httpx>=0.27` to the `dev` dependency group (so mypy/ruff/tests pass in CI with the remote modules importable)
- keep `MetaTrader5>=5.0.5735; sys_platform == 'win32'` core (bridge backend on Windows)
- wheel must contain `py.typed`, `remote.py`, `bridge.py`, `_internal/codec.py`; `remote` extra metadata present.

**Rationale:** Opt-in client dependency keeps the base package installable on Linux/macOS without `httpx`; console script is the documented bridge entry point; dev group `httpx` enables strict typing/tests of `remote.py`/`bridge.py` on Linux CI.

### D-remote-12 — Network binding and security boundary

**Decision:** Bridge defaults to `127.0.0.1:8765`; `SYNTIQ_BRIDGE_HOST`/`SYNTIQ_BRIDGE_PORT` overridable; bearer token enforced on every `/call`; `GET /health` unauthenticated (readiness only, no state). Docs (`docs/remote.md`) must warn: never bind to `0.0.0.0` or expose the port to the public internet; use SSH port-forward / Tailscale for remote VPS; plain HTTP, no TLS (token is the secret; transport security via network boundary).

**Rationale:** SPEC goal #4 and non-goal #3. Localhost-only by default defends against remote token interception; unauthenticated `/health` is safe because it returns constant status.

## Risks and scaling limits (honest)

- **Single process-global terminal, serialized calls:** The bridge's shared `RLock` makes all MT5 access on the bridge host sequential; concurrent clients are serialized, not parallel. Throughput is bounded by MT5 terminal round-trip latency (ms–tens of ms per call). No batching, no connection pooling beyond keep-alive. Fits the spec's single-client, serialized-calls model; not suitable for multi-tenant or high-frequency fan-out.
- **No retry = unknown outcome on timeout:** `order_send` that times out raises `MT5TransportError(-32000)`; the broker may still have filled the order. Callers must reconcile via `positions()`/`history_deals_get()`. Documented explicitly.
- **Static token, no rotation:** Token changes require a bridge restart. No per-client tokens.
- **Plain HTTP:** Token travels in the Authorization header over localhost/port-forward/Tailscale; no TLS. Binding outside `127.0.0.1` is operator responsibility (documented warning).
- **Bridge host is Windows/Wine only:** `MetaTrader5` is Windows-only; the bridge cannot run natively on Linux/macOS (matches spec scope).
- **Codec collisions:** Dict keys literally named `__mt5_dt__`/`__mt5_struct__`/`__mt5_tuple__`/`__mt5_array__` would be misread as tags; MT5 field names never use this prefix (accepted, documented).
- **NumPy duck typing:** Structured-array detection relies on `.dtype.names` and `.item()`; non-numpy objects quacking the same interface are handled by the same code path (benign).
