# Spec: Cross-Platform Remote Execution (syntiq-mt5 remote)

**Status:** Draft — awaiting approval  
**Version:** 0.3.0 (next minor after v0.2.0)  
**Author:** Staff Engineer / Tech Lead

## 1. Problem

Linux and macOS users cannot run `SyntiqMT5` natively because the official `MetaTrader5` Python package is Windows-only (`sys_platform == 'win32'`). A trader running a strategy on Linux/macOS against a MetaTrader 5 terminal executing in Wine/Docker (local) or on a Windows VPS (remote) has no supported path.

Goal: add a cross-platform remote execution layer so `SyntiqMT5` can drive a remote MT5 terminal over HTTP/JSON without `pickle`, RPyC, or third-party dependencies inside Wine/Windows.

## 2. Users & problem (from Phase 1)

| User | Use case | Default answer |
|---|---|---|
| Linux/macOS developer | MT5 in local Wine/Podman container, bridge on localhost | Supported |
| Linux/macOS developer | MT5 on remote Windows VPS, reached via SSH port-forward / Tailscale | Supported |
| Scale | Single client process; MT5 calls serialized (process-global constraint) | Single client, serialized calls |
| Auth | Single static `SYNTIQ_BRIDGE_TOKEN`, `hmac.compare_digest` | Single static token |
| Client | Sync `httpx.Client` only (no async) | Sync only |
| Token input | Explicit `token=` kwarg + `SYNTIQ_BRIDGE_TOKEN` env fallback | Explicit + env fallback |

## 3. Goals

1. Linux/macOS users can instantiate `SyntiqMT5(adapter=RemoteMT5Adapter(...))` and run the full public session API against a remote MT5 terminal.
2. Bridge server runs on Windows/Wine with **zero third-party dependencies** (stdlib + `MetaTrader5` only).
3. Client side is lightweight on Windows: `httpx>=0.27` is an optional `remote` extra; importing `RemoteMT5Adapter` without it raises a clear `ImportError` (`pip install "syntiq-mt5[remote]"`).
4. Security by default: bind `127.0.0.1:8765`, Bearer token auth verified with `hmac.compare_digest`, strict `ALLOWED_OPS` allowlist, fail-fast on missing/empty token.
5. No automatic retry on `order_send` (or any transport/timeout) — prevents double fills.
6. All HTTP/network/timeout/auth failures map cleanly to `MT5Error` (new `MT5TransportError(MT5Error)` subclass) preserving `.operation`, `.code`, `.message`.
7. 100% strict static typing on the public API; all existing v0.2.0 contracts preserved.
8. Tests run on Linux and Windows CI without a live MT5 terminal (injectable fake backend).
9. Docs: `docs/remote.md`, wired into `mkdocs.yml`; brief mentions in `README.md` and `docs/index.md`.

## 4. Non-goals

- Async client (`httpx.AsyncClient`) — sync only per user decision.
- Per-client tokens or token rotation — single static token only.
- Automatic retries of any kind, especially `order_send`.
- Exposing the bridge port directly to the public internet (docs will warn against it).
- Native MT5 access on Linux/macOS (still Windows-only).
- Pickle / RPyC / gRPC / WebSocket transports — JSON over HTTP/1.1 only.

## 5. Contracts to preserve (from v0.2.0, non-negotiable)

- `py.typed` present; strict mypy passes on `src/`.
- Single process-global session ownership (`SyntiqMT5._lease`).
- Locked native calls with atomic `last_error()` capture.
- `None` vs `()` separation (empty tuple is success, not failure).
- `MT5Error` vs `TradeResult` separation.
- `candles()` excludes forming bar `0` by default.
- Naive datetimes strictly rejected.
- `MT5` alias stable; `__all__` stable.
- No hidden `symbol_info` call inside `order_send`/`order_check`.
- Existing contract tests untouched and still passing.
- No live-terminal dependency in CI tests.

## 6. API surface

### 6.1 `src/syntiq_mt5/_internal/codec.py` (new)

Pure-stdlib JSON wire codec shared by bridge and client.

- `encode(value) -> Any`: recursively encodes Python values into JSON-safe structures:
  - `datetime` → `{"__mt5_dt__": "<isoformat>"}` (tz-aware required)
  - MT5 C namedtuple (`hasattr(val, "_asdict")`) → `{"__mt5_struct__": <dict>}`
  - `tuple` → `{"__mt5_tuple__": [...]}`
  - NumPy structured array (`hasattr(val, "dtype")` and `dtype.names`) → `{"__mt5_array__": {"cols": [...], "rows": [...]}}` (scalars via `.item()`)
  - `list` → `[encode(x) for x in ...]`; `dict` → `{k: encode(v) ...}`; primitives passthrough.
- `decode(value) -> Any`: inverse mapping:
  - `{"__mt5_dt__": ...}` → `datetime.fromisoformat(...)` (tz-aware)
  - `{"__mt5_struct__": ...}` → `types.SimpleNamespace(**dict)`
  - `{"__mt5_tuple__": [...]}` → `tuple(decode(x) ...)`
  - `{"__mt5_array__": {"cols": [...], "rows": [...]}}` → `list[dict[str, Any]]`
  - containers recurse.

### 6.2 `src/syntiq_mt5/bridge.py` (new)

Zero-third-party bridge server.

- `ALLOWED_OPS: frozenset[str]` — strict allowlist of MT5 operations `SyntiqMT5` actually uses (initialize, shutdown, version, account_info, terminal_info, positions_get, positions_total, symbols_get, symbols_total, symbol_select, symbol_info, symbol_info_tick, copy_rates_from, copy_rates_from_pos, copy_rates_range, copy_ticks_from, copy_ticks_range, market_book_add, market_book_get, market_book_release, orders_get, orders_total, order_check, order_send, order_calc_margin, order_calc_profit, history_orders_get, history_deals_get, history_orders_total, history_deals_total, last_error).
- `create_bridge_server(host, port, *, token, backend=None) -> ThreadingHTTPServer`: factory; `backend` defaults to the real `MetaTrader5` module, injectable for tests. Fail-fast on startup if `token` missing/empty.
- `main() -> None`: CLI entrypoint; reads `SYNTIQ_BRIDGE_HOST` (default `127.0.0.1`), `SYNTIQ_BRIDGE_PORT` (default `8765`), `SYNTIQ_BRIDGE_TOKEN` (required).
- `POST /call`: validate Bearer token (`401`), validate `operation in ALLOWED_OPS` (`400`), decode args/kwargs, execute `getattr(backend, op)(*args, **kwargs)` + `backend.last_error()` atomically inside a single `threading.RLock()`, return `200 {"value": ..., "error": {"code": ..., "message": ...}}`.
- `GET /health -> 200 {"status": "ok"}`.
- Malformed JSON → `400`; unexpected backend exceptions → `500` structured JSON; server thread never crashes.

### 6.3 `src/syntiq_mt5/remote.py` (new)

- `class MT5TransportError(MT5Error)`: transport/auth/timeout failure subclass.
- `class RemoteMT5Adapter` implementing `MT5Adapter`:
  - `__init__(self, base_url: str, *, token: str | None = None, timeout: float = 10.0)`
  - Token resolution: explicit `token` wins; else `SYNTIQ_BRIDGE_TOKEN` env; else raise `ImportError`? No — raise `ValueError` at init if no token resolvable. ImportError only at module import when `httpx` missing.
  - `health() -> dict`: `GET /health`.
  - `call(operation, /, *args, **kwargs) -> AdapterReply`: encode args, POST to `/call`, decode reply, map failures to `MT5TransportError` (no retry).
  - `__enter__`/`__exit__` and `.close()` to clean up `httpx.Client`.
- Module-level import guard: `httpx` imported lazily inside `RemoteMT5Adapter.__init__`; if missing, raise `ImportError('pip install "syntiq-mt5[remote]"')`.

### 6.4 Packaging (`pyproject.toml`)

- Add `[project.optional-dependencies] remote = ["httpx>=0.27"]`.
- Add `[project.scripts] syntiq-mt5-bridge = "syntiq_mt5.bridge:main"`.
- Keep `MetaTrader5>=5.0.5735; sys_platform == 'win32'` as a core dependency (needed by the bridge backend on Windows).

## 7. Data model / wire format

`/call` request body: `{"operation": str, "args": [...], "kwargs": {...}}`  
`/call` success response: `{"value": <encoded>, "error": {"code": int, "message": str}}`  
`/call` failure response: HTTP 400/401/500 with JSON body `{"error": {"code": int, "message": str}}`.

`/health` response: `{"status": "ok"}`.

## 8. Error mapping

| Situation | HTTP | Client-side exception | `.code` | `.message` |
|---|---|---|---|---|
| Missing/invalid Bearer token | 401 | `MT5TransportError` | 401 | auth message |
| Operation not in ALLOWED_OPS | 400 | `MT5TransportError` | 400 | disallowed op |
| Malformed JSON request | 400 | `MT5TransportError` | 400 | parse message |
| Backend raises / MT5 failure | 500 | `MT5TransportError` | 500 | backend message |
| Connection refused / timeout | — | `MT5TransportError` | -32000 (transport) | network message |
| Non-JSON / unexpected body | — | `MT5TransportError` | -32001 (protocol) | protocol message |

`order_send` is invoked at most once per `call()`; no retry on timeout.

## 9. Tests

`tests/test_remote_bridge.py` — runs on Linux and Windows CI without a live MT5 terminal (injectable fake backend).

- Bridge spins up on ephemeral port (`127.0.0.1, 0`) in a background thread.
- Real `SyntiqMT5(adapter=RemoteMT5Adapter(...))` client connected to it.
- Round trips:
  - Session lifecycle: `initialize`, `login`, `account_info`, `shutdown`.
  - Market data: `candles`, `copy_rates_range` (tz-aware datetimes), `copy_ticks_range` (structured-array payloads → `list[dict]`).
  - Positions & trading: `positions`, `order_check`, `order_send`, `buy`, `sell`, `close_position`.
- Security & error paths:
  - Wrong/missing Bearer token → `401` → `MT5TransportError`.
  - Disallowed operation → `400`.
  - Malformed JSON → `400`.
  - Connection refused / timeout → `MT5TransportError`; `order_send` called at most once.

## 10. Acceptance criteria

1. `pytest` passes (216 v0.2.0 tests + new remote suite), on Linux and Windows CI, no live terminal.
2. `mypy --config-file mypy.ini src` clean (strict).
3. `ruff check` and `ruff format --check` clean.
4. `mkdocs build --strict` clean (includes `docs/remote.md`).
5. `uv build` succeeds; wheel contains `py.typed`, `syntiq_mt5/remote.py`, `syntiq_mt5/bridge.py`, `syntiq_mt5/_internal/codec.py`; `remote` extra metadata present.
6. `twine check dist/*` passes.
7. Importing `RemoteMT5Adapter` without `httpx` raises `ImportError` mentioning `pip install "syntiq-mt5[remote]"`.
8. Bridge starts with default bind `127.0.0.1:8765` and configurable `SYNTIQ_BRIDGE_HOST`/`SYNTIQ_BRIDGE_PORT`.
9. Bridge fails fast on startup when `SYNTIQ_BRIDGE_TOKEN` missing/empty.
10. `order_send` over remote is called at most once on timeout (no retry).
11. Docs mention remote Linux/macOS support in `README.md` and `docs/index.md`; full guide in `docs/remote.md`.

## 11. Open decisions (none blocked)

None — all design decisions are locked per the task. Proceed to design/plan once this spec is approved.

---

Please review and approve this spec (or request changes) before I proceed to Phase 3 (design & plan with @architect) and Phase 4 (build).
