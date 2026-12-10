"""No terminal needed: typed failure injection with ``InMemoryAdapter``."""

from syntiq_mt5 import MT5, MT5CallError, OrderType, TradeAction, TradeRequest
from syntiq_mt5.testing import InMemoryAdapter

adapter = InMemoryAdapter()
adapter.fail_next("order_send", code=10006, message="broker rejected the request")

request = TradeRequest(
    action=TradeAction.DEAL,
    symbol="EURUSD",
    volume=0.01,
    type=OrderType.BUY,
)
with MT5(adapter=adapter) as mt5:
    try:
        mt5.order_send(request)
    except MT5CallError as exc:
        print(exc.operation, exc.code)  # order_send 10006

assert [name for name, _, _ in adapter.calls].count("order_send") == 1
