# Spec: syntiq-mt5 v0.2.0 architectural hardening

**Status:** Proposed (awaiting approval)
**Owner:** Tech lead
**Scope:** Release v0.2.0 (first tagged release, `pyproject.toml` version `0.2.0`, dated `2026-12-07`)

## Goals

1. **Broker server-clock awareness** — correct live-market-data timestamps when MT5 encodes bar/tick time in the broker's server wall clock as UTC (e.g. UTC+2/UTC+3), preventing silent 2-3 hour shifts in `copy_rates_range()` / `copy_ticks_range()`.
2. **Execution safety guards & high-level order intents** — reject NaN/inf/-inf prices/volumes/SL/TP at the adapter seam, reject ambiguous `sl=0`/`tp=0` sentinels in high-level helpers, and add `buy`/`sell`/`close_position`/`close_all` built on `order_send()`/`order_check()`.
3. **First-party `InMemoryAdapter`** — a typed, exportable test double in `syntiq_mt5.testing` replacing hand-rolled `FakeAdapter` boilerplate.
4. **Python floor `>=3.11`** — drop `>=3.12`, add 3.11 to CI, align `mypy.ini` / `ruff.toml`.
5. **Documentation & release readiness** — homepage/README comparison table, new feature docs, CHANGELOG for v0.2.0, green full verification suite.
6. **Zero contract regressions** — existing `tests/` must remain green unchanged where possible; no new adaptation calls that would break existing `FakeAdapter`-based tests.

## Non-goals

- No async/three-party broker transport.
- No automatic tagging, PyPI upload, or remote pushes (all release steps remain local; user runs them).
- No change to `TradeRequest.sl`/`tp` defaults (`0.0`) or `order_send()`/`order_check()` signatures.
- No live-terminal dependency for unit/CI tests.

## Users

- Algo-trading developers writing MT5 bots who need deterministic tests on Linux CI without a terminal.
- Live traders who need correct broker-time timestamps and execution pre-flight guards.

## Constraints / invariants (must hold)

- `py.typed` present; 100% strict typing on public API; mypy strict passes.
- Single process-global session ownership (`_lease` lock, `MT5StateError` on re-entry).
- Locked native calls with atomic `last_error()` capture (`NativeMT5Adapter` under `RLock`).
- `None` vs `()` separation preserved (empty tuple is valid success).
- `MT5Error` vs `TradeResult` separation preserved (transport failure raises; broker rejection returns typed model).
- `candles()` excludes forming bar `0` by default.
- Naive datetimes strictly rejected (already, and still).
- `requires-python >=3.11`; CI matrix includes 3.11 and 3.12 (drop 3.13 or keep both — decided below).
- No hidden extra `symbol_info()` adapter calls inside `order_send()`/`order_check()`.
- `MT5` alias remains `SyntiqMT5`; `__all__` stable.
- Top-level namespace stays clean: `InMemoryAdapter` exported only from `syntiq_mt5.testing`.

## API / data model changes

### 1. Broker server-clock support (`session.py`)

New constructor keyword-only param:

```python
server_offset: timedelta | None = None
```

`None` = current behavior (no change).

New helpers:

```python
def server_now(self) -> datetime
```
Return `datetime.now(UTC) + self._server_offset`, or `datetime.now(UTC)` when offset is `None`. Always aware UTC.

```python
@classmethod
def detect_server_offset(cls, symbol: str, tick: SymbolTick | None = None) -> timedelta | None
```
Pure helper (no adapter call unless a tick is supplied). Given a latest tick timestamp `t` (Unix seconds, server wall clock encoded as UTC) compare to `datetime.now(UTC)`, round the difference to the nearest standard whole-hour offset (e.g. +1..+3), return `timedelta` or `None` when within tolerance. Implementation detail decided in design phase.

Market-data normalization:

```python
def _server_utc(self, value: datetime) -> datetime
```
Convert an aware UTC input to the broker-server instant: `value + self._server_offset` (offset applied to the wall-clock encoding). Used by `copy_rates_from`, `copy_rates_range`, `copy_ticks_from`, `copy_ticks_range`. `_utc()` (naive rejection + UTC normalization) is kept and run first.

Docstrings updated in `session.py` and `docs/market-data.md` explaining true UTC → broker server time mapping; naive datetimes still rejected.

Contract tests: positive offset, negative offset, DST-style shift boundary, naive rejection, `server_offset=None` passthrough, `server_now()`, `detect_server_offset()`.

### 2. Execution guards (`session.py`, new `orders/validation.py` or `_internal/`)

Shared pre-flight normalizer (module-level function, e.g. `syntiq_mt5._internal.trading.normalize_trade_request` or a method on `SyntiqMT5`):

```python
def _validate_request_finiteness(request: TradeRequest) -> None
```
Raise a typed `ValueError` (subclass or message) when any of `price`, `stoplimit`, `sl`, `tp`, `volume` is NaN/inf/-inf. Called inside `order_send()` and `order_check()` **before** the adapter call, using request fields only — no `symbol_info` call.

High-level helpers on `SyntiqMT5`:

```python
def buy(self, symbol, volume, *, sl=None, tp=None, magic=0, comment="", deviation=..., filling=None) -> TradeResult
def sell(self, symbol, volume, *, sl=None, tp=None, magic=0, comment="", deviation=..., filling=None) -> TradeResult
def close_position(self, ticket, *, deviation=..., comment="") -> TradeResult
def close_all(self, *, magic: int, deviation=..., comment="") -> tuple[TradeResult, ...]
```

`sl: float | None = None`, `tp: float | None = None`: `None` → no stop/take-profit (wire value `0.0`); any non-`None` value must be `> 0` and finite, else typed `ValueError`.

`deviation` default: pulled from `symbol_info` when available, else `20` (documented).

Filling resolution: when `filling` is `None`, inspect `symbol_info(symbol).filling_mode` bitmask and auto-select a supported mode (`FOK` → `IOC` → `RETURN` preference order, bitwise AND against `filling_mode`). When `filling` is given, use it as-is.

Volume validation: `volume_min <= volume <= volume_max`, and `(volume - volume_min) % volume_step == 0` (with tolerance), else typed `ValueError`.

Price snap/validate against `trade_tick_size` / `digits`: snap price to nearest tick multiple, or validate within tolerance.

Tests: every guard (NaN, inf, -inf), sl/tp None vs 0 vs invalid, filling bitmask combinations (single + multi-bit masks), volume bounds/step, price snapping, high-level helpers end-to-end via `InMemoryAdapter` / `FakeAdapter`, `close_all` magic scoping.

### 3. `InMemoryAdapter` (`src/syntiq_mt5/testing.py`)

```python
class InMemoryAdapter:
    def __init__(self) -> None
    @property calls(self) -> list[tuple[str, tuple, dict]]
    def set_account(self, ...) -> None
    def set_terminal(self, ...) -> None
    def set_symbol(self, ...) -> None
    def set_positions(self, ...) -> None
    def set_candles(self, ...) -> None
    def set_ticks(self, ...) -> None
    def fail_next(self, operation, *, code=..., message=...) -> None
    def set_trade_result(self, ...) -> None
    def call(self, operation, /, *args, **kwargs) -> AdapterReply
```

Implements `MT5Adapter` protocol. Call recording for assertions. Stateful queue per operation.

Refactor at least one Development docs example to use `InMemoryAdapter` instead of hand-rolled `FakeAdapter`.

### 4. Python version floor

- `pyproject.toml`: `requires-python = ">=3.11"`, classifiers add `3.11` (keep 3.12, drop or keep 3.13 — decided below)
- `mypy.ini`: `python_version = 3.11`
- `ruff.toml`: `target-version = "py311"`
- CI matrix: add `3.11`, keep `3.12`; decide on `3.13`
- No new 3.12+ syntax introduced (already none found: uses `datetime.UTC` 3.11+, no PEP 695).

## Acceptance criteria

1. `pytest` passes on existing + new tests (Linux; Windows CI parity via adapter seam).
2. `mypy --strict src` passes.
3. `ruff format --check` and `ruff check` pass on `src tests examples scripts`.
4. `mkdocs build --strict` passes.
5. `uv build` + `scripts/check_wheel.py dist/*.whl` passes; wheel contains `py.typed`.
6. CHANGELOG v0.2.0 entry dated `2026-12-07` enumerates all new features.
7. No existing contract test modified/broken.
8. `InMemoryAdapter` importable as `from syntiq_mt5.testing import InMemoryAdapter`.
9. `server_offset=None` → identical behavior to current code (existing datetime tests untouched).
10. `close_all` requires keyword-only `magic`.

## Decisions needed from user

- CI matrix: keep Python 3.13 alongside 3.11/3.12, or drop to 3.11+3.12 only? (Recommended: 3.11, 3.12, 3.13 to match current CI breadth minus nothing; the floor drops only the *minimum*.)
- Where should the shared pre-flight normalizer live: `syntiq_mt5._internal.trading` (new module) or a method on `SyntiqMT5`? (Recommended: new `_internal/trading.py` module with a public-ish function `validate_and_normalize_request`.)

## Open questions

- `detect_server_offset` rounding granularity: nearest whole hour only, or also half-hour offsets (e.g. UTC+5:30)? (Recommended: whole-hour + common half-hour.)
- `deviation` default source: `symbol_info` doesn't expose deviation; keep constant `20` documented, overridable.

---

Please review and approve the spec, or request changes. Once approved I will write `docs/DECISIONS.md` and `docs/PLAN.md`, then begin implementation.
