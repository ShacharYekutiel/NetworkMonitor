"""[infra-S5] S5-Q0 — pytest fixtures for the TDS stub (tests/sim/tds; README.md there).

Loaded from ``tests/conftest.py`` (``pytest_plugins``). The stub runs in this process on threads
(standard library ``ssl`` + ``cryptography`` for the per-instance CA), so a test sets faults and
reads the request log directly. Not marked ``mssql``: these tests run in every shard.

Fixtures:
  ``tds_sim_factory``  ``start(version="2022", *, addresses=("127.0.0.1",), statements=None,
                       profile="readonly", port=0)`` → :class:`TdsStub`; every stub started is
                       stopped at teardown. ``statements``: ``{query_id: (text, [columns])}`` (the
                       shipped catalog texts come with ``mssql_instance.yaml``, S5-05).
  ``tds_sim``          one 2022 stub on 127.0.0.1, empty catalog
  ``loopback_addresses``  ``take(n)`` → n distinct 127.0.0.x addresses this host can bind (skips
                       where only 127.0.0.1 exists, e.g. macOS)

The login password is generated per stub (``secrets.token_urlsafe``) and handed to the test as
``stub.password``; it is never logged and never stored in the repository.
"""

from __future__ import annotations

import socket
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[2]
TDS_DIR = REPO / "tests" / "sim" / "tds"
if str(TDS_DIR) not in sys.path:
    sys.path.insert(0, str(TDS_DIR))

from tds_stub import TdsStub  # noqa: E402


@pytest.fixture
def tds_sim_factory(tmp_path: Path) -> Iterator[Callable[..., TdsStub]]:
    started: list[TdsStub] = []

    def start(version: str = "2022", **kw: Any) -> TdsStub:
        kw.setdefault("state_dir", tmp_path / f"tds-{len(started)}")
        stub = TdsStub(version, **kw).start()
        started.append(stub)
        return stub

    yield start
    for stub in started:
        stub.stop()


@pytest.fixture
def tds_sim(tds_sim_factory: Callable[..., TdsStub]) -> TdsStub:
    return tds_sim_factory()


@pytest.fixture
def loopback_addresses() -> Callable[[int], list[str]]:
    def take(n: int) -> list[str]:
        out: list[str] = []
        for last in range(2, 250):
            addr = "127.0.0." + str(last)  # loopback only (never "" / all interfaces)
            s = socket.socket()
            try:
                s.bind((addr, 0))
            except OSError:
                pytest.skip("this host has no 127.0.0.x loopback addresses beyond 127.0.0.1")
            finally:
                s.close()
            out.append(addr)
            if len(out) == n:
                return out
        pytest.skip("not enough loopback addresses")

    return take
