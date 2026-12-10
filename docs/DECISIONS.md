# Decision log

## 2026-12-10 — Columnar exporter typing (Workstream C)

**Context.** `CandleColumns`/`TickColumns` export to NumPy, pandas, Polars,
and PyArrow. None of those libraries may become a hard dependency, and
`mypy --strict` must pass in environments where they are not installed
(the base dev environment and Linux CI). On Windows CI, NumPy arrives
transitively via the MetaTrader5 dependency, so a fix must work whether
or not the libraries are present.

**Decision.** Exporters are annotated `-> Any` (documented structured
dtype / DataFrame / Table return shapes) and import their library lazily
inside the method. `mypy.ini` gains per-module
`ignore_missing_imports = True` overrides for `numpy.*`, `pandas.*`,
`polars.*`, and `pyarrow.*`.

**Rejected alternative.** `# type: ignore[import-not-found]` on the lazy
imports: under strict mode's unused-ignore checking it fails on Windows,
where NumPy is installed and the ignore becomes unused.

**Consequences.** Base installs stay dependency-free beyond Pydantic;
`pip install "syntiq-mt5[columnar]"` adds NumPy for `to_numpy()`. pandas,
Polars, and PyArrow remain user-installed and are imported only by their
own exporter.
