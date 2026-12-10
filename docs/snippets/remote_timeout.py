"""Remote timeout recovery: opt-in key, same-key retry, reconciliation.

Run the bridge first (see the Remote Execution guide), then export:

    SYNTIQ_BRIDGE_URL=http://127.0.0.1:8765
    SYNTIQ_BRIDGE_TOKEN=<the token the bridge was started with>

A client timeout does not mean the order failed: the bridge may already
have filled it. The deterministic comment tag plus the bridge dedup cache
make a same-key retry safe while the bridge lives; after a bridge restart,
``reconcile_order`` reports FILLED / NOT_FILLED / UNKNOWN from broker state.
"""

import os

from syntiq_mt5 import MT5, OrderType, TradeAction, TradeRequest
from syntiq_mt5.errors import MT5TransportError
from syntiq_mt5.remote import RemoteMT5Adapter

adapter = RemoteMT5Adapter(
    os.environ["SYNTIQ_BRIDGE_URL"],
    token=os.environ["SYNTIQ_BRIDGE_TOKEN"],
    timeout=5.0,
)
request = TradeRequest(
    action=TradeAction.DEAL,
    symbol="EURUSD",
    volume=0.01,
    type=OrderType.BUY,
)
with MT5(adapter=adapter) as mt5:
    try:
        result = mt5.order_send(request, idempotency_key="deploy-2026-001")
        print(result.retcode)
    except MT5TransportError as exc:
        print(exc.idempotency_key)  # the key that was in flight
        outcome = mt5.reconcile_order(exc.idempotency_key)
        print(outcome.outcome)  # filled | not_filled | unknown
