# Development

## Setup

```bash
uv sync --locked --all-groups
```

`uv.lock` is committed so local and CI environments resolve the same toolchain.

## Checks

```bash
uv run ruff format src tests examples scripts
uv run ruff check src tests examples scripts
uv run mypy src
uv run pytest
uv run mkdocs build --strict
uv build --clear
```

## Architecture

`SyntiqMT5` is the external seam. It owns lifecycle, UTC validation, failure
classification, conversion, and resource cleanup. `MT5Adapter` is the public
transport seam used for deterministic tests and alternate transports. The
private `NativeMT5Adapter` is the production adapter around the process-global C
extension.

```python
from syntiq_mt5 import SyntiqMT5, TradeResult
from syntiq_mt5.testing import InMemoryAdapter


adapter = InMemoryAdapter()
adapter.set_symbol(symbol_info)
adapter.set_ticks("EURUSD", tick)
adapter.set_trade_result(
    TradeResult(
        retcode=10009,
        deal=7,
        order=8,
        volume=0.1,
        price=1.11,
        bid=1.09,
        ask=1.11,
        comment="Done",
        request_id=11,
        retcode_external=0,
    )
)

with SyntiqMT5(adapter=adapter) as mt5:
    result = mt5.buy("EURUSD", 0.1)

assert result.retcode == 10009
assert ("order_send", ...) in adapter.calls
```

`InMemoryAdapter` is a typed `MT5Adapter` test double. Use
`adapter.fail_next("order_send", code=10006, message="...")` to test rejection
paths, and `adapter.set_positions(...)`, `adapter.set_candles(...)`,
`adapter.set_account(...)`, and `adapter.set_terminal(...)` to build arbitrary
broker state. Every invocation is recorded in `adapter.calls`, so you can assert
the exact operations and requests your strategy sent — on Linux, macOS,
Windows, or CI, with no live terminal.

This is intentionally one deep module rather than a public collection of thin
services. A fix to native error handling or payload conversion applies to every
caller.

## CI/CD

- CI runs Ruff, mypy, pytest, strict MkDocs, and package smoke tests.
- The matrix covers Linux and Windows on Python 3.11, 3.12, and 3.13.
- `main` deploys the MkDocs site to GitHub Pages.
- `v*` tags rerun all release gates and publish through PyPI trusted publishing.
- Dependabot checks uv and GitHub Actions weekly.

See [CONTRIBUTING.md](https://github.com/Lucifer516-sudoer/syntiq_mt5/blob/main/CONTRIBUTING.md)
for the contribution workflow.
