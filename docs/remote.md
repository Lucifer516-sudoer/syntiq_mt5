# Remote execution

Run `SyntiqMT5` on Linux or macOS against a MetaTrader 5 terminal executing
on a Windows/Wine host or a Windows VPS, over HTTP/JSON.

## Architecture

```text
YOUR CODE (Linux / macOS / Windows)
    |
    v  httpx (optional `remote` extra)
RemoteMT5Adapter  --->  HTTP/1.1 keep-alive + Bearer token
    |
    v
syntiq-mt5-bridge  --->  MetaTrader5 terminal (Windows / Wine)
```

- `SyntiqMT5` is unchanged — it consumes any `MT5Adapter`.
- `RemoteMT5Adapter` (`syntiq_mt5.remote`) is the client transport: one HTTP
  request per `call()`, no automatic retries (so `order_send` is never
  double-filled), `health()`, `close()` / context manager.
- `syntiq-mt5-bridge` (`syntiq_mt5.bridge`) runs on the Windows/Wine host
  next to the MT5 terminal: stdlib `ThreadingHTTPServer` + `MetaTrader5`,
  zero third-party dependencies. `POST /call`, `GET /health`, strict
  `ALLOWED_OPS` allowlist, Bearer token auth via `hmac.compare_digest`.

## Install

On the **client machine** (Linux/macOS/Windows):

```bash
pip install "syntiq-mt5[remote]"
```

On the **bridge host** (Windows or Wine; `MetaTrader5` is Windows-only):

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
how long a request waits for the terminal lock.

### Connecting your client

```python
from syntiq_mt5 import SyntiqMT5
from syntiq_mt5.remote import RemoteMT5Adapter

adapter = RemoteMT5Adapter("http://127.0.0.1:8765", token="<same-token>")
with SyntiqMT5(adapter=adapter) as mt5:
    account = mt5.account_info()
    candles = mt5.candles("EURUSD", constants.TIMEFRAME_H1, count=100)
```

## Deployment options

### Linux/macOS client + Wine bridge (local)

Run the bridge inside a pinned Wine container on the same machine:

```dockerfile
FROM ubuntu:24.04
RUN apt-get update && apt-get install -y --no-install-recommends \
        wine64 python3 python3-pip && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY . .
RUN pip install syntiq-mt5
ENV SYNTIQ_BRIDGE_TOKEN="<strong-random-token>"
EXPOSE 8765
CMD ["syntiq-mt5-bridge"]
```

Then forward `127.0.0.1:8765` from your strategy container (Docker
networking or `localhost` on the host) and connect the client to it.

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
- **No retries:** `order_send` (and every operation) crosses the adapter seam
  at most once. A timeout raises `MT5TransportError` and leaves the broker
  outcome unknown — reconcile via `positions()` / `history_deals_get()` on
  the next call.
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
