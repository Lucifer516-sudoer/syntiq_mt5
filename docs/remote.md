# Remote execution

Run `SyntiqMT5` on Linux or macOS against a MetaTrader 5 terminal executing
on a Windows VPS, over HTTP/JSON.

## Architecture

```text
YOUR CODE (Linux / macOS / Windows)
    |
    v  httpx (optional `remote` extra)
RemoteMT5Adapter  --->  HTTP/1.1 keep-alive + Bearer token
    |
    v
syntiq-mt5-bridge  --->  MetaTrader5 terminal (Windows VPS)
```

- `SyntiqMT5` is unchanged — it consumes any `MT5Adapter`.
- `RemoteMT5Adapter` (`syntiq_mt5.remote`) is the client transport: one HTTP
  request per `call()`, no automatic retries (so `order_send` is never
  double-filled), `health()`, `close()` / context manager.
- `syntiq-mt5-bridge` (`syntiq_mt5.bridge`) runs on the Windows host
  next to the MT5 terminal: stdlib `ThreadingHTTPServer` + `MetaTrader5`,
  zero third-party dependencies. `POST /call`, `GET /health`, strict
  `ALLOWED_OPS` allowlist, Bearer token auth via `hmac.compare_digest`.

## Install

On the **client machine** (Linux/macOS/Windows):

```bash
pip install "syntiq-mt5[remote]"
```

On the **bridge host** (Windows; `MetaTrader5` is Windows-only):

```bash
pip install syntiq-mt5   # core package; httpx not required here
```

## Running the bridge

### Default (localhost)

```bash
SYNTIQ_BRIDGE_TOKEN="<strong-random-token>" syntiq-mt5-bridge
```

Binds `127.0.0.1:8765` by default. Override with `SYNTIQ_BRIDGE_HOST` and
`SYNTIQ_BRIDGE_PORT`. `SYNTIQ_BRIDGE_LOCK_TIMEOUT` (default `5` seconds) bounds
how long a request waits for the terminal lock. Keyed `order_send` requests are
deduped by an in-memory idempotency cache: `SYNTIQ_BRIDGE_IDEMPOTENCY_TTL`
(seconds, default `600`; `0` disables keyed requests) and
`SYNTIQ_BRIDGE_IDEMPOTENCY_MAX` (max entries, default `1024`).

### Connecting your client

```python
from syntiq_mt5 import SyntiqMT5, constants
from syntiq_mt5.remote import RemoteMT5Adapter

adapter = RemoteMT5Adapter("http://127.0.0.1:8765", token="<same-token>")
with SyntiqMT5(adapter=adapter) as mt5:
    account = mt5.account_info()
    candles = mt5.candles("EURUSD", constants.TIMEFRAME_H1, count=100)
```

## Deployment options

Running the MT5 terminal under Wine is not supported or documented; use a
Windows VPS (or a Windows workstation you control) next to the bridge.

### Windows VPS (remote client)

Run the bridge as a Windows process/service next to the MT5 terminal, then
reach it from your Linux/macOS machine over:

- **SSH port-forward:** `ssh -L 8765:127.0.0.1:8765 user@vps`, then connect
  the client to `http://127.0.0.1:8765`.
- **Tailscale / WireGuard:** connect both peers to the same private network,
  then bind `SYNTIQ_BRIDGE_HOST` to the VPS's private Tailscale/WireGuard
  interface IP (for example `100.x.y.z`) — not `127.0.0.1` (a remote peer
  cannot reach localhost directly over the tunnel) and not `0.0.0.0`
  (exposes the port to every interface). Connect the client to
  `http://<tailscale-ip>:8765`. Alternatively keep `127.0.0.1` and use SSH
  port-forwarding (`ssh -L 8765:127.0.0.1:8765 user@vps`) or `tailscale serve`.

## Idempotent order sends (timeout recovery)

An unkeyed remote `order_send` that times out leaves the broker outcome
unknown: the bridge may have filled it. Pass an opt-in `idempotency_key`
(kw-only on `order_send`, `buy`, `sell`, `close_position`, `close_all`) to
make retries safe:

--8<-- "snippets/remote_timeout.py"

Semantics:

- **Comment tag.** The session prefixes a deterministic 12-character tag
  (`~...`) derived from the key onto the MT5 comment, before your comment, so
  broker-appended suffixes (`[sl]`, `[tp]`, partial fills) never truncate it.
  The composed comment must fit MT5's 31-character limit in both characters
  and UTF-8 bytes; overflow raises `TradeRequestError` before anything is
  sent — your comment is never silently truncated or clobbered.
- **Bridge dedup.** The client sends the key as an `Idempotency-Key` header
  (only valid for `order_send`). While the request is in flight, a duplicate
  gets `409 idempotency_in_progress` immediately (cache lock is separate from
  the terminal lock) with `Retry-After: 1`. After completion, a same-key,
  same-payload retry replays the original response with
  `Idempotent-Replay: true` — the backend runs once. Same key with a
  different payload is `409 idempotency_conflict`. Entries expire after
  `SYNTIQ_BRIDGE_IDEMPOTENCY_TTL` seconds; a full cache of in-flight entries
  answers `503 idempotency_cache_full`.
- **Failures carry the key.** Transport/protocol failures raise
  `MT5TransportError` with `.idempotency_key` set (codes `-32010` conflict,
  `-32011` in progress, `-32012` invalid key, `-32013` cache full), so your
  `except` block knows exactly which key to reconcile or retry.
- **Requote restriction.** A keyed send cannot be combined with
  `max_requote_retries > 0` (each requote resend changes the payload);
  the combination raises `TradeRequestError` upfront.
- **`close_all` recovery.** `close_all(idempotency_key=...)` derives
  `"<key>:<ticket>"` per position. If it times out mid-loop, reconcile the
  failed ticket from `MT5TransportError.idempotency_key`, then call
  `close_all` again with a *fresh* base key for the remaining positions
  (already-closed tickets are skipped because positions are recomputed).

Limits: the bridge cache is in-memory only. A bridge restart (or TTL expiry)
forgets keys, so same-key replay protection ends — fall back to
`reconcile_order(key)`, which reads positions, active orders, and history
by comment tag and returns `FILLED`, `NOT_FILLED`, or `UNKNOWN`.

## Security checklist

- [ ] Bridge binds `127.0.0.1` by default — **do not** set
  `SYNTIQ_BRIDGE_HOST=0.0.0.0` unless you fully understand the exposure.
- [ ] Use a strong, random `SYNTIQ_BRIDGE_TOKEN` (the bearer token is the
  only secret; transport is plain HTTP).
- [ ] Never expose the bridge port directly to the public internet. Use SSH
  port-forwarding or Tailscale for remote access.
- [ ] Token rotation requires a bridge restart (single static token).
- [ ] `GET /health` is unauthenticated but returns constant status only — no
  terminal state leaks.

## Behavior notes

- **Backpressure:** `POST /call` waits at most `SYNTIQ_BRIDGE_LOCK_TIMEOUT`
  for the terminal lock and otherwise answers `503 {"error": "bridge_busy"}`
  *before* the backend runs, so no stale operation lands after the client gave
  up. The client surfaces this as `MT5TransportError`. Retry reads; reconcile
  writes explicitly.
- **Deep healthcheck:** `GET /health` is a fast liveness check. Add `?deep=1`
  to probe `terminal_info()` under a bounded lock wait; the response gains
  `terminal_connected: true|false`.
- **Disconnect safety:** client timeouts and resets no longer produce
  `WinError 10054` tracebacks; the server keeps serving.
- **Read recovery:** `SyntiqMT5(..., auto_reconnect=True)` transparently runs
  `shutdown()` -> `initialize()` (and `login()` when credentials exist) and
  retries a read once when the link drops (`-10004` / `-10005`). Writes never
  reconnect-and-replay.
- **No automatic retries:** every operation crosses the adapter seam at most
  once. A timeout raises `MT5TransportError` and leaves the broker outcome
  unknown. With an opt-in `idempotency_key`, retry the same call (the bridge
  replays the cached response) or call `reconcile_order()`; see
  [Idempotent order sends](#idempotent-order-sends-timeout-recovery).
- **Error layers:** transport/auth/protocol failures raise
  `MT5TransportError`; genuine MT5 failures (rejection sentinels) raise
  `MT5CallError` through `SyntiqMT5`, exactly as with a local terminal.
- **Datetimes:** all date inputs must be timezone-aware; naive datetimes are
  rejected. With no `server_offset` on the session, datetimes cross the wire
  unchanged (pure-UTC behaviour).
- **Single client:** the bridge serializes all MT5 access behind one lock;
  it is designed for one strategy process, not multi-tenant fan-out.

## Reference

- `syntiq_mt5.remote.RemoteMT5Adapter` — client adapter.
- `syntiq_mt5.bridge.create_bridge_server` — bridge factory (injectable
  backend for tests).
- `syntiq_mt5.errors.MT5TransportError` — transport failure type.
