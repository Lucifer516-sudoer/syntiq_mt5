"""Execute the runnable documentation snippets exactly as users copy them."""

import runpy
import threading
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path

import pytest

from syntiq_mt5.bridge import create_bridge_server
from syntiq_mt5.testing import InMemoryAdapter

DOCS = Path(__file__).resolve().parent.parent / "docs"
SNIPPETS = DOCS / "snippets"


def _run(snippet: str) -> dict[str, object]:
    return runpy.run_path(str(SNIPPETS / snippet), run_name="__main__")


def test_clock_dst_snippet_runs(capsys: pytest.CaptureFixture[str]) -> None:
    namespace = _run("clock_dst.py")
    assert isinstance(namespace["broker_now"], int)
    out = capsys.readouterr().out
    assert "True" in out  # raw tick probe
    assert "2:00:00" in out  # detected fixed offset


def test_inmemory_failure_snippet_runs(capsys: pytest.CaptureFixture[str]) -> None:
    namespace = _run("inmemory_failure.py")
    adapter = namespace["adapter"]
    assert isinstance(adapter, InMemoryAdapter)
    calls = [name for name, _, _ in adapter.calls]
    assert calls.count("order_send") == 1
    assert "order_send 10006" in capsys.readouterr().out


class _BridgeBackend:
    """Adapt an InMemoryAdapter to the bridge's attribute-op protocol."""

    def __init__(self, adapter: InMemoryAdapter) -> None:
        self._adapter = adapter
        self._last_error: tuple[int, str] = (0, "success")

    def __getattr__(self, name: str) -> Callable[..., object]:
        def _op(*args: object, **kwargs: object) -> object:
            reply = self._adapter.call(name, *args, **kwargs)
            self._last_error = (reply.error.code, reply.error.message)
            if reply.failed:
                raise RuntimeError(reply.error.message)
            return reply.data

        return _op

    def last_error(self) -> tuple[int, str]:
        return self._last_error


def test_remote_timeout_snippet_runs_against_local_bridge(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    server = create_bridge_server(
        "127.0.0.1",
        0,
        token="test-secret",
        backend=_BridgeBackend(InMemoryAdapter()),
    )
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/health", timeout=1
                ) as response:
                    if response.status == 200:
                        break
            except OSError:
                time.sleep(0.05)
        else:  # pragma: no cover - startup failure path
            raise AssertionError("local bridge did not come up")

        monkeypatch.setenv("SYNTIQ_BRIDGE_URL", f"http://127.0.0.1:{port}")
        monkeypatch.setenv("SYNTIQ_BRIDGE_TOKEN", "test-secret")
        _run("remote_timeout.py")
        assert "10009" in capsys.readouterr().out
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_snippets_are_included_next_to_the_comparison_table() -> None:
    index = (DOCS / "index.md").read_text(encoding="utf-8")
    for name in ("clock_dst.py", "remote_timeout.py", "inmemory_failure.py"):
        assert f'--8<-- "snippets/{name}"' in index
    remote = (DOCS / "remote.md").read_text(encoding="utf-8")
    assert '--8<-- "snippets/remote_timeout.py"' in remote
