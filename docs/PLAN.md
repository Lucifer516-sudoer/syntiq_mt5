# Implementation Plan — syntiq-mt5 v0.2.0 hardening

Ordered tasks. Each task has an associated test (written first, per TDD). Mark a task done only when its test passes and checks are green.

## Phase A: Python floor & config (task 1)

**T1 — Lower requires-python to >=3.11 and align tooling**
- `pyproject.toml`: `requires-python = ">=3.11"`, classifiers add 3.11 (keep 3.12, 3.13)
- `mypy.ini`: `python_version = 3.11`
- `ruff.toml`: `target-version = "py311"`
- `.github/workflows/ci.yml` quality matrix: add `3.11` (keep 3.12, 3.13)
- Test: run `uv run ruff check`, `uv run mypy src`, `uv run pytest` — all green; confirm no 3.12-only syntax introduced

## Phase B: Broker server-clock awareness (tasks 2-3)

**T2 — Broker-clock fields + helpers in session.py**
- Constructor: `server_offset: timedelta | None = None` → `self._server_offset`
- `server_now() -> datetime`
- `detect_server_offset(cls, symbol, tick=None) -> timedelta | None` classmethod (whole-hour + half-hour rounding, tolerance ~±5 min)
- `_server_utc(value)` applying offset after `_utc()` in `copy_rates_from`, `copy_rates_range`, `copy_ticks_from`, `copy_ticks_range`
- Docstrings: true-UTC → broker-server mapping; naive datetimes still rejected
- Test: positive offset, negative offset, half-hour offset, naive rejection, `None` passthrough, `server_now()`, `detect_server_offset()`

**T3 — Broker-clock contract tests**
- `copy_rates_range` / `copy_ticks_range` shift by the offset through the adapter seam (verify args passed to adapter are shifted)
- `server_offset=None` → identical behavior to current code (no regression)

## Phase C: Execution guards (tasks 4-5)

**T4 — Finiteness guard in order_send/order_check (no symbol_info call)**
- `_internal/trading.py`: `validate_request_finiteness(request) -> None` raises `ValueError` on NaN/inf/-inf in price/stoplimit/sl/tp/volume
- `order_send()`/`order_check()` call it before the adapter call, using request fields only
- Test: NaN, inf, -inf in each field rejected; valid request passes; no extra adapter call

**T5 — Shared symbol-aware normalizer**
- `_internal/trading.py`: `normalize_trade_request(request, info) -> TradeRequest` — volume bounds/step, price snap to tick_size/digits, sl/tp None→0.0 (non-None must be >0 finite), filling auto-resolve from `filling_mode` bitmask (FOK→IOC→RETURN, bitwise AND), explicit filling kept as-is
- Test: volume below min / above max / off-step rejected; price snapped; sl/tp None vs 0 vs invalid; filling single-bit and multi-bit masks; explicit filling preserved

## Phase D: High-level order intents (tasks 6-9)

**T6 — `buy`/`sell` helpers**
- `buy(symbol, volume, *, sl=None, tp=None, magic=0, comment="", deviation=20, filling=None)` → TradeResult
- `sell(...)` same signature
- Source price from `symbol_info_tick` (ask/bid), run normalizer, build TradeRequest, call `order_send`
- sl/tp None → wire 0.0; non-None must be >0 finite else ValueError
- Test: buy/sell via InMemoryAdapter, price source (ask/bid), sl/tp handling, normalizer applied

**T7 — `close_position` helper**
- `close_position(ticket, *, deviation=20, comment="")` → TradeResult via order_send with TRADE_ACTION... builds close request for the ticket
- Test: closes a known ticket via adapter, returns TradeResult

**T8 — `close_all` helper (magic required keyword-only)**
- `close_all(*, magic: int, deviation=20, comment="") -> tuple[TradeResult, ...]`
- Filters positions by `position.magic == magic`, closes each, returns tuple (empty when none match)
- Test: magic scoping (closes only matching magic, leaves others), empty when none match, magic is keyword-only required

**T9 — Execution contract tests**
- Broker rejection returns TradeResult (does not raise); transport failure raises MT5Error
- Combined guards + helpers end-to-end

## Phase E: InMemoryAdapter (task 10)

**T10 — `src/syntiq_mt5/testing.py`**
- `InMemoryAdapter` implements `MT5Adapter` protocol
- `calls` property recording `(operation, args, kwargs)`
- `set_account`/`set_terminal`/`set_symbol`/`set_positions`/`set_candles`/`set_ticks`
- `fail_next(operation, *, code, message)`, `set_trade_result(...)`
- Per-operation stateful queue
- Test: all setters, fail_next error path, set_trade_result, calls recording

## Phase F: Docs & examples (task 11)

**T11 — Documentation**
- `index.md`: Python 3.11+ badge, broker-clock + high-level helpers + InMemoryAdapter mentions
- `market-data.md`: broker-clock mapping section (true UTC → server time)
- `trading.md`: high-level helpers, guards, filling resolution
- `development.md`: refactor FakeAdapter example → InMemoryAdapter
- `README.md`: Python 3.11+, new features bullets
- Test: `uv run mkdocs build --strict` green

## Phase G: Changelog & release prep (task 12)

**T12 — Release readiness**
- `CHANGELOG.md`: v0.2.0 entry dated 2026-12-07 enumerating all additions
- `uv build` + `scripts/check_wheel.py dist/*.whl` green; wheel contains `py.typed`
- Full suite: pytest + mypy + ruff + mkdocs + wheel check all green
- Do NOT tag/push/upload locally; print final commands
