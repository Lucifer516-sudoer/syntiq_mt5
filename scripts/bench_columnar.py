"""Measure columnar build time and peak memory at 100k rows.

Run with: uv run python scripts/bench_columnar.py

This is a recording aid for release notes, not a CI threshold.
"""

import tracemalloc
from time import perf_counter

from syntiq_mt5.columnar import CandleColumns
from syntiq_mt5.market.candles import Candle

ROWS = 100_000


def main() -> None:
    """Build 100k candle rows both ways and print timings and peak memory."""
    base = 1_700_000_000
    dict_rows = [
        {
            "time": base + 60 * i,
            "open": 1.1,
            "high": 1.2,
            "low": 1.0,
            "close": 1.15,
            "tick_volume": 10,
            "spread": 2,
            "real_volume": 0,
        }
        for i in range(ROWS)
    ]
    start = perf_counter()
    columns = CandleColumns.from_rows(dict_rows)
    dict_seconds = perf_counter() - start

    models = [Candle.model_validate(row) for row in dict_rows]
    start = perf_counter()
    from_models = CandleColumns.from_candles(models)
    model_seconds = perf_counter() - start

    tracemalloc.start()
    rebuilt = CandleColumns.from_rows(dict_rows)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    storage = sum(
        view.nbytes
        for view in (
            columns.time,
            columns.open,
            columns.high,
            columns.low,
            columns.close,
            columns.tick_volume,
            columns.spread,
            columns.real_volume,
        )
    )
    print(f"rows:                     {ROWS}")
    print(f"from_rows:                {dict_seconds:.3f} s")
    print(f"from_candles (models):    {model_seconds:.3f} s")
    print(f"peak traced (from_rows):  {peak / 1024 / 1024:.2f} MiB")
    print(f"columnar storage:         {storage / 1024 / 1024:.2f} MiB")
    print(f"rows preserved:           {len(from_models) == len(rebuilt) == ROWS}")


if __name__ == "__main__":
    main()
