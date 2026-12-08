# Trading

!!! danger "Use a demo account first"
    This library cannot make an incorrect strategy safe. Verify symbol settings,
    volume, prices, filling policy, and broker behavior before live execution.

## Build a request

```python
from syntiq_mt5 import OrderFilling, OrderType, TradeAction, TradeRequest

request = TradeRequest(
    action=TradeAction.DEAL,
    symbol="EURUSD",
    volume=0.01,
    type=OrderType.BUY,
    type_filling=OrderFilling.FOK,
    deviation=20,  # points, not pips
    comment="syntiq demo",
)
```

The required fields vary by action and symbol execution mode. Do not hard-code a
filling policy without checking the symbol's capabilities.

## Check, then send

```python
check = mt5.order_check(request)
if not check.accepted:
    raise RuntimeError(f"Check rejected: {check.retcode} {check.comment}")

result = mt5.order_send(request)
if not result.is_successful:
    raise RuntimeError(f"Broker response: {result.retcode} {result.comment}")
```

`order_check()` does not submit and does not guarantee later execution.
`TradeResult.is_successful` recognizes placed, done, and partial-fill responses.
Unknown broker return codes remain available as integers.

## Execution safety guards

`order_send()` and `order_check()` run a pre-flight finiteness guard on the
request fields (`price`, `stoplimit`, `sl`, `tp`, `volume`) before the request
crosses the adapter seam. `NaN`, `inf`, and `-inf` are rejected with a typed
`TradeRequestError` (a `ValueError`) so invalid requests never reach the
terminal. The guards are symbol-agnostic: no `symbol_info` call is made here.

For symbol-aware validation, the high-level helpers normalize each request
against `symbol_info(symbol)`:

- `volume` must lie in `[volume_min, volume_max]` and align with `volume_step`;
- prices are snapped to `trade_tick_size` (or `digits` when no tick size is
  available);
- `sl`/`tp` of `None` mean unset; any non-`None` stop must be a positive finite
  number;
- when no filling mode is forced, it is auto-resolved from
  `symbol_info.filling_mode` in priority order `FOK` → `IOC` → `RETURN`.

## High-level execution helpers

Built cleanly on top of `order_send()` — `order_send()` and `order_check()`
themselves are unchanged for low-level control.

```python
from syntiq_mt5 import OrderFilling, SyntiqMT5

with SyntiqMT5() as mt5:
    # BUY at the current ask; sl/tp unset (wired as 0.0).
    result = mt5.buy("EURUSD", 0.1)

    # SELL with explicit stops; None means unset, 0.0 means a real level.
    result = mt5.sell("EURUSD", 0.2, sl=1.05, tp=1.20)

    # Close a single position by ticket.
    result = mt5.close_position(ticket=7)

    # Close only positions opened by this bot (magic is required).
    results = mt5.close_all(magic=12345)
```

- `buy` / `sell`: source the execution price from `symbol_info_tick` (ask /
  bid). `sl`/`tp` of `None` are wired as `0.0`; any non-`None` stop must be a
  positive finite number.
- `close_position(ticket)`: sends the opposing market deal for the full
  position volume at the current price (bid to close a buy, ask to close a
  sell). Raises `ValueError` when no position matches the ticket.
- `close_all(*, magic=int, ...)`: `magic` is required and keyword-only so bots
  cannot accidentally close manual trades (`magic == 0`) unless explicitly
  intended. Returns an empty tuple when no position matches.

### Bounded requote retries

`buy()`, `sell()`, and `close_position()` accept `max_requote_retries`
(default `0`, so existing behaviour is unchanged):

```python
result = mt5.buy("EURUSD", 0.1, max_requote_retries=2)
```

- Only `10004` (`REQUOTE`), `10020` (`PRICE_CHANGED`), and `10021`
  (`PRICE_OFF`) trigger a resend; each attempt re-fetches `symbol_info_tick`
  so the price is fresh.
- `10012` (`TIMEOUT`), `10031` (`CONNECTION`), `MT5TransportError`, and every
  other retcode send exactly once. Inspect `result.retcode` yourself when a
  retry budget is exhausted.
- Each resend is a real order send: keep the budget small.

## Calculations

```python
margin = mt5.order_calc_margin(OrderType.BUY, "EURUSD", 0.1, 1.1000)
profit = mt5.order_calc_profit(OrderType.BUY, "EURUSD", 0.1, 1.1000, 1.1050)
```

These methods accept `OrderType`, not `TradeAction`.

## Cost telemetry

`position_cost_summary()` pairs every deal belonging to a position in a date
window (entry plus exit) and reports realised costs in account currency:

```python
summary = mt5.position_cost_summary(7, date_from=start, date_to=end)
summary.gross_profit, summary.commission, summary.swap, summary.fee
summary.net_profit  # gross + commission + swap + fee
```
