# Implementation Plan — syntiq-mt5 remote execution (v0.3.0)

Ordered tasks. Each task has an associated test (written first, per TDD). Mark a task done only when its test passes and checks are green. Planning files (`SPEC.md`, `DECISIONS.md`, `PLAN.md`) are intentionally excluded from `mkdocs.yml` `nav` and must not leak onto GitHub Pages.

## Phase 1: Error type (task 1)

**T1 — Add `MT5TransportError(MT5Error)` and export it**
- `src/syntiq_mt5/errors.py`: add `class MT5TransportError(MT5Error)` inheriting `(operation, code, message)`; no new members.
- `src/syntiq_mt5/__init__.py`: import `MT5TransportError` from errors and add to `__all__` (grouped with the other error subclasses).
- Test (`tests/test_remote_bridge.py` or focused): import + `issubclass(MT5TransportError, MT5Error)`; construct `(operation, code, message)` and assert `.operation/.code/.message`; present in `syntiq_mt5.__all__`.

## Phase 2: Wire codec (task 2)

**T2 — Implement `src/syntiq_mt5/_internal/codec.py` `encode`/`decode`**
- `encode(value) -> Any`: datetime→`{"__mt5_dt__": isoformat}`; namedtuple (`_asdict`)→`{"__mt5_struct__": {...}}`; tuple→`{"__mt5_tuple__": [...]}`; list/dict recurse; numpy structured array (duck-typed `.dtype.names`)→`{"__mt5_array__": {"cols":[...], "rows":[[...]...]}}`, scalars via `.item()`; primitives passthrough; else `TypeError`.
- `decode(value) -> Any`: inverse mapping; struct→`types.SimpleNamespace`; tuple→`tuple`; array→`list[dict]`; datetime→`datetime.fromisoformat`; containers recurse; primitives passthrough.
- Test: round-trip datetime, namedtuple→struct, tuple, numpy structured array→list[dict], nested structures; `TypeError` on unencodable; decode output digestible by a hand-rolled `_mapping`-like check (Mapping / `__dict__` / tuple branches).

## Phase 3: Bridge server (task 3)

**T3 — Implement `src/syntiq_mt5/bridge.py`**
- `ALLOWED_OPS: frozenset[str]` (34 entries incl. `login`).
- `create_bridge_server(host, port, *, token, backend=None) -> ThreadingHTTPServer`; `backend=None` resolves `import_module("MetaTrader5")` inside the factory (never module import).
- Handler (`ThreadingHTTPServer`, `protocol_version="HTTP/1.1"`, server attrs `token`/`backend`/`lock`, `log_message` silenced): `GET /health`→`200 {"status":"ok"}`; `POST /call` → Bearer token `hmac.compare_digest` (401), `operation in ALLOWED_OPS` (400), decode args/kwargs, `with server.lock:` → `backend.op(*args,**kwargs)` + `backend.last_error()`, `200 {"value": encode(result), "error": {...}}`; backend exception → structured 500; malformed JSON → 400; every path catches `Exception` → 500 (server thread never crashes); `Content-Length` always set.
- `main() -> None`: reads `SYNTIQ_BRIDGE_HOST` (default `127.0.0.1`), `SYNTIQ_BRIDGE_PORT` (default `8765`), `SYNTIQ_BRIDGE_TOKEN` (required; missing/empty → fail fast, stderr + non-zero exit before binding).
- Test: fake backend (dict of callables + `last_error`); health 200; `/call` round-trip encode/decode; 401 wrong token; 400 disallowed op; 400 malformed JSON; 500 backend exception; server thread survives all error paths; missing token → startup exit != 0; `Content-Length` present; 127.0.0.1 default bind.

## Phase 4: Remote adapter (task 4)

**T4 — Implement `src/syntiq_mt5/remote.py` `RemoteMT5Adapter`**
- `__init__(self, base_url, *, token=None, timeout=10.0)`: lazy `httpx` check → `ImportError('pip install "syntiq-mt5[remote]"')` if absent; token explicit→env→`ValueError`; `httpx.Client(base_url=..., timeout=...)` (no retries).
- `health() -> dict`: `GET /health` parsed JSON; non-JSON → `MT5TransportError(-32001)`.
- `call(operation, /, *args, **kwargs) -> AdapterReply`: encode args/kwargs, POST `/call` with `Authorization: Bearer <token>`; `httpx.HTTPError` → `MT5TransportError(operation, -32000, ...)` no retry; status ≥400 → `MT5TransportError(operation, status, message)`; non-JSON body → `MT5TransportError(operation, -32001, ...)`; 200 envelope with `error.code != 0` → `AdapterReply(failed=True, error=ErrorInfo(...))`; else `AdapterReply(data=decode(value), ...)`.
- `close()` idempotent; `__enter__`/`__exit__`.
- Test: ImportError without httpx (message check); token resolution explicit/env/missing→ValueError; round-trip through live bridge thread on ephemeral port; timeout → `MT5TransportError(-32000)` with handler recording call count (order_send at most once); `close()` idempotent.

## Phase 5: Integration suite (task 5)

**T5 — `tests/test_remote_bridge.py` end-to-end against real `SyntiqMT5`**
- Spin up `create_bridge_server("127.0.0.1", 0, token="test-secret", backend=fake)` in a background thread.
- Real `SyntiqMT5(adapter=RemoteMT5Adapter(url, token="test-secret"))` client.
- Round trips: `initialize`/`login`/`account_info`/`shutdown` lifecycle; `candles`; `copy_rates_range` (tz-aware datetimes); `copy_ticks_range` (structured-array → list[dict] → Candle/Tick models); `positions`; `order_check`; `order_send`; `buy`; `sell`; `close_position`.
- Security/error paths: wrong/missing Bearer token → 401 → `MT5TransportError`; disallowed operation → 400 → `MT5TransportError`; connection refused → `MT5TransportError`; `order_send` called at most once on timeout.

## Phase 6: Packaging (task 6)

**T6 — `pyproject.toml`: remote extra, entry point, version 0.3.0**
- version `0.2.0` → `0.3.0`.
- `[project.optional-dependencies] remote = ["httpx>=0.27"]`.
- `[project.scripts] syntiq-mt5-bridge = "syntiq_mt5.bridge:main"`.
- dev group: add `httpx>=0.27`.
- Test: `uv build` succeeds; wheel contains new modules + `py.typed`; `remote` extra metadata present; `scripts/check_wheel.py dist/*.whl` green; `twine check dist/*` passes.

## Phase 7: Documentation (task 7)

**T7 — Docs**
- `docs/remote.md`: architecture overview, running on Linux/macOS via pinned Wine Docker/Podman container (minimal Dockerfile snippet), running against Windows VPS via SSH port-forward/Tailscale, security checklist (localhost binding, strong token, never expose publicly).
- `mkdocs.yml`: wire `docs/remote.md` into nav (Guides section).
- `README.md` and `docs/index.md`: brief mention of remote Linux/macOS support.
- Test: `uv run mkdocs build --strict` clean.

## Success criteria (from SPEC §10)

1. `pytest` passes (216 v0.2.0 tests + new remote suite), Linux and Windows CI, no live terminal.
2. `mypy --config-file mypy.ini src` strict clean.
3. `ruff check` + `ruff format --check` clean.
4. `mkdocs build --strict` clean.
5. `uv build` succeeds; `twine check dist/*` passes.
6. Importing `RemoteMT5Adapter` without `httpx` raises `ImportError` mentioning `pip install "syntiq-mt5[remote]"`.
7. `order_send` over remote called at most once on timeout (no retry).

Suggested commit order: T1→T2→T3→T4→T5→T6→T7, one commit per task, run lint/type/tests after each. Do NOT tag/push/upload locally; print final commands at the end.
