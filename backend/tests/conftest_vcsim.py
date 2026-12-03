"""[infra-S1] S1-Q0 — pytest fixtures for the vSphere simulator (vcsim, govmomi v0.56.2)
and the privilege shim.

Loaded from ``tests/conftest.py`` (``pytest_plugins``). The harness lives in
``tests/sim/vcsim/`` (README.md there): ``vcsimctl.py run`` is started with this interpreter
(stdlib only), prints one ``READY {json}`` line and stops on SIGTERM. Tests that need vcsim
are marked ``vcsim`` and skip with a reason naming the missing binary and ``fetch.sh`` — a
missing tool never fails a developer's run.

Fixtures:
  ``vcsim_bin``      path of the vcsim binary (session; skips when missing)
  ``vcsim_factory``  ``start(version="default", shim=None, about=None, esx=False, args=(),
                     any_login=False)`` → :class:`VcsimInstance`; everything started is
                     stopped at teardown
  ``vcsim``          one default instance (generated vCenter model, no shim)
  ``vcsim_python``   an interpreter that can ``import pyVmomi`` (this one, else
                     ``$VCSIM_PYTHON``; skips otherwise)
"""

from __future__ import annotations

import importlib.util
import json
import os
import queue
import shutil
import signal
import ssl
import subprocess
import sys
import threading
import time
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[2]
VCSIM_DIR = REPO / "tests" / "sim" / "vcsim"
VCSIMCTL = VCSIM_DIR / "vcsimctl.py"
FETCH_SH = VCSIM_DIR / "fetch.sh"
START_TIMEOUT_S = 40.0


def _load_credentials() -> Any:
    spec = importlib.util.spec_from_file_location("vcsim_credentials", VCSIM_DIR / "credentials.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# the simulator login: TEST-ONLY constants of tests/sim/vcsim/credentials.py (the READY line,
# ready.json and the env file never carry them)
_CRED = _load_credentials()
VCSIM_TEST_ONLY_USERNAME: str = _CRED.VCSIM_TEST_ONLY_USERNAME
VCSIM_TEST_ONLY_PASSWORD: str = _CRED.VCSIM_TEST_ONLY_PASSWORD
SCALED_START_TIMEOUT_S = 660.0  # model size flags (-vm 800 -host 20 builds for ~60 s)


def find_vcsim_binary() -> str | None:
    """``$VCSIM_BIN``, else fetch.sh's cache (``fetch.sh --print-path``); None if neither."""
    env = os.environ.get("VCSIM_BIN")
    if env:
        return env if os.access(env, os.X_OK) else None
    if not shutil.which("bash"):
        return None
    r = subprocess.run(
        ["bash", str(FETCH_SH), "--print-path"], capture_output=True, text=True, check=False
    )
    lines = r.stdout.strip().splitlines()
    return lines[-1] if r.returncode == 0 and lines else None


def missing_reason() -> str:
    where = os.environ.get("VCSIM_BIN") or "the fetch.sh cache"
    return (
        f"vcsim binary not found (looked at {where}): run tests/sim/vcsim/fetch.sh "
        "(govmomi v0.56.2) or set VCSIM_BIN to a vcsim binary"
    )


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers", "vcsim: needs the vSphere simulator (tests/sim/vcsim); skipped without it"
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    marked = [i for i in items if i.get_closest_marker("vcsim")]
    if marked and find_vcsim_binary() is None:
        skip = pytest.mark.skip(reason=missing_reason())
        for item in marked:
            item.add_marker(skip)


@dataclass
class VcsimInstance:
    """A running vcsim (+ shim). ``info`` is the READY JSON (README.md lists the fields)."""

    info: dict[str, Any]
    proc: subprocess.Popen
    state_dir: Path
    started_in_s: float
    _stderr: Any = field(repr=False, default=None)

    @property
    def username(self) -> str | None:
        """The test-only user (None when started with ``any_login``: any pair is accepted)."""
        return VCSIM_TEST_ONLY_USERNAME if self.info.get("login") == "test_only" else None

    @property
    def password(self) -> str | None:
        return VCSIM_TEST_ONLY_PASSWORD if self.info.get("login") == "test_only" else None

    def __getattr__(self, name: str) -> Any:
        try:
            return self.info[name]
        except KeyError:
            raise AttributeError(name) from None

    def ssl_context(self) -> ssl.SSLContext:
        """Verifies with the test CA (names: 127.0.0.1, localhost, ``server_name``)."""
        return ssl.create_default_context(cafile=self.info["ca_file"])

    # ---------------------------------------------------------------- shim control
    def _shim(self, method: str, path: str, body: dict | None = None) -> Any:
        shim = self.info.get("shim")
        if not shim:
            raise RuntimeError(
                "this instance runs without the privilege shim (start it with shim=...)"
            )
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(shim["control_url"] + path, data=data, method=method)
        req.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(req, context=self.ssl_context(), timeout=10) as r:
            return json.loads(r.read())

    def shim_set_profile(self, profile: str | dict) -> None:
        """A profile name of tests/sim/vcsim/privileges/ or an inline fixture dict (same format)."""
        self._shim(
            "PUT",
            "profile",
            {"fixture": profile} if isinstance(profile, dict) else {"profile": profile},
        )

    def shim_calls(self) -> list[dict]:
        return self._shim("GET", "calls")["calls"]

    def shim_clear_calls(self) -> None:
        self._shim("DELETE", "calls")

    # ---------------------------------------------------------------- lifecycle
    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.send_signal(signal.SIGTERM)
            try:
                self.proc.wait(15)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(5)
        if self._stderr is not None:
            self._stderr.close()
            self._stderr = None

    def logs(self) -> str:
        parts = []
        for name in ("runner.err", "vcsim.log", "shim.log"):
            p = self.state_dir / name
            if p.exists():
                parts.append(f"--- {name}\n" + p.read_text(errors="replace")[-4000:])
        return "\n".join(parts)


def start_vcsim(
    state_dir: Path,
    *,
    version: str = "default",
    shim: str | None = None,
    about: str | None = None,
    esx: bool = False,
    args: tuple[str, ...] | list[str] = (),
    any_login: bool = False,
    binary: str | None = None,
) -> VcsimInstance:
    state_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        sys.executable,
        str(VCSIMCTL),
        "run",
        "--state-dir",
        str(state_dir),
        "--version",
        version,
    ]
    if binary:
        cmd += ["--vcsim-bin", binary]
    if shim:
        cmd += ["--shim", shim]
    if about:
        cmd += ["--about", about]
    if esx:
        cmd.append("--esx")
    if any_login:
        cmd.append("--any-login")
    if args:
        cmd += ["--", *args]
    err = open(state_dir / "runner.err", "wb")  # noqa: SIM115 - closed by VcsimInstance.stop
    t0 = time.monotonic()
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=err, stdin=subprocess.DEVNULL, text=True
    )
    lines: queue.Queue[str | None] = queue.Queue()

    def reader() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            lines.put(line)
        lines.put(None)

    threading.Thread(target=reader, daemon=True).start()
    deadline = t0 + (SCALED_START_TIMEOUT_S if args else START_TIMEOUT_S)
    while True:
        try:
            line = lines.get(timeout=max(0.05, deadline - time.monotonic()))
        except queue.Empty:
            line = None
        if line and line.startswith("READY "):
            inst = VcsimInstance(json.loads(line[6:]), proc, state_dir, time.monotonic() - t0, err)
            return inst
        if line is None or time.monotonic() > deadline:
            proc.terminate()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                proc.kill()
            err.close()
            tail = (state_dir / "runner.err").read_text(errors="replace")[-2000:]
            vlog = state_dir / "vcsim.log"
            vtail = vlog.read_text(errors="replace")[-2000:] if vlog.exists() else ""
            raise RuntimeError(f"vcsim did not become ready: {tail}\n{vtail}")


@pytest.fixture(scope="session")
def vcsim_bin() -> str:
    path = find_vcsim_binary()
    if path is None:
        pytest.skip(missing_reason())
    return path


@pytest.fixture
def vcsim_factory(vcsim_bin: str, tmp_path: Path) -> Iterator[Callable[..., VcsimInstance]]:
    started: list[VcsimInstance] = []

    def start(**kw: Any) -> VcsimInstance:
        inst = start_vcsim(tmp_path / f"vcsim{len(started)}", binary=vcsim_bin, **kw)
        started.append(inst)
        return inst

    yield start
    for inst in started:
        inst.stop()


@pytest.fixture
def vcsim(vcsim_factory: Callable[..., VcsimInstance]) -> VcsimInstance:
    return vcsim_factory()


def _imports_pyvmomi(python: str) -> bool:
    r = subprocess.run([python, "-c", "import pyVmomi"], capture_output=True, check=False)
    return r.returncode == 0


@pytest.fixture(scope="session")
def vcsim_python() -> str:
    """An interpreter with pyVmomi for the pyVmomi-side checks (tests/sim/vcsim/smoke.py)."""
    if _imports_pyvmomi(sys.executable):
        return sys.executable
    alt = os.environ.get("VCSIM_PYTHON")
    if alt and _imports_pyvmomi(alt):
        return alt
    pytest.skip(
        "pyVmomi not installed in this interpreter (added by S1-D1) and VCSIM_PYTHON "
        "not set to one that has it"
    )
