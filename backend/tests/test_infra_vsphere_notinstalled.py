"""[infra-S1] S1-01: the lazy import rule (architecture § IT.6.1). pyVmomi is imported only inside
`netmon.infra.vsphere.client`; with the package hidden (an import hook) the app starts,
`GET /api/infra/kinds` says `installed: false`, a `vsphere` job fails `connect` /
`not_installed` without back-off, the bind preview reports the message, and no `ImportError`
surfaces anywhere. Runs the same whether pyvmomi is installed or not."""

from __future__ import annotations

import ast
import importlib.abc
import json
import os
import subprocess
import sys
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.infra import credentials as cr
from netmon.infra import kinds, texts
from netmon.infra.bindings.preview import Runner
from netmon.infra.collector.interface import (
    CollectJob,
    CredentialHandle,
    DeviceRef,
    ExecCtx,
    ResolvedQuery,
)
from netmon.infra.collector.sessions import SessionPool
from netmon.infra.vsphere import client
from tests.conftest import make_device, requires_db

NETMON = Path(__file__).resolve().parents[1] / "netmon"
HIDDEN = ("pyVmomi", "pyVim", "vmware")
MESSAGE = "Collector not installed: the vSphere library (pyvmomi) is missing from this installation"

# the import hook as source text, for a fresh interpreter (subprocess) too
HOOK_SRC = f"""
import importlib.abc, sys
class _HideVsphere(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in {HIDDEN!r}:
            raise ModuleNotFoundError(f"No module named {{name!r}}", name=name)
        return None
sys.meta_path.insert(0, _HideVsphere())
for _m in [m for m in sys.modules if m.split(".")[0] in {HIDDEN!r}]:
    del sys.modules[_m]
"""


class _Hide(importlib.abc.MetaPathFinder):
    def find_spec(self, name: str, path: Any = None, target: Any = None) -> Any:
        if name.split(".")[0] in HIDDEN:
            raise ModuleNotFoundError(f"No module named {name!r}", name=name)
        return None


@pytest.fixture
def hidden(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """pyVmomi cannot be imported (whether or not it is installed); `installed()` re-evaluated."""
    finder = _Hide()
    for name in [m for m in sys.modules if m.split(".")[0] in HIDDEN]:
        monkeypatch.delitem(sys.modules, name)
    sys.meta_path.insert(0, finder)
    client.installed.cache_clear()
    try:
        yield
    finally:
        sys.meta_path.remove(finder)
        client.installed.cache_clear()


# ------------------------------------------------------------------ the rule, statically
def _imports(path: Path) -> list[tuple[str, bool]]:
    """(module, inside a function) for every import of a file."""
    tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
    out: list[tuple[str, bool]] = []

    def walk(node: ast.AST, in_func: bool) -> None:
        for child in ast.iter_child_nodes(node):
            f = in_func or isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef)
            if isinstance(child, ast.Import):
                out.extend((a.name, f) for a in child.names)
            elif isinstance(child, ast.ImportFrom) and child.module:
                out.append((child.module, f))
            walk(child, f)

    walk(tree, False)
    return out


def test_pyvmomi_imported_only_inside_client_functions() -> None:
    client_py = NETMON / "infra" / "vsphere" / "client.py"
    seen_in_client = False
    for path in NETMON.rglob("*.py"):
        for mod, in_func in _imports(path):
            if mod.split(".")[0] not in HIDDEN:
                continue
            assert path == client_py, f"{path.relative_to(NETMON.parent)} imports {mod}"
            assert in_func, f"{mod} imported at module level in client.py"
            seen_in_client = True
        src = path.read_text(encoding="utf-8")
        if path != client_py:
            assert 'import_module("pyVmomi' not in src and '__import__("pyVmomi' not in src
    assert seen_in_client


def test_nothing_imports_pyvmomi_at_start_up() -> None:
    """A fresh interpreter (pyvmomi present or not) imports the app, the kind registry, the
    collector and the template registry without loading pyVmomi."""
    code = (
        "import json, sys\n"
        "import netmon.app, netmon.infra.kinds, netmon.infra.collector.runtime\n"
        "import netmon.infra.vsphere.client, netmon.infra.vsphere.attrs\n"
        "from netmon.templates import registry\n"
        "registry.build(registry.BUILTIN_DIR, None)\n"
        f"print(json.dumps(sorted(m for m in sys.modules if m.split('.')[0] in {HIDDEN!r})))\n"
    )
    env = {**os.environ, "PYTHONPATH": str(NETMON.parent)}
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, env=env, check=True
    )
    assert json.loads(out.stdout.strip().splitlines()[-1]) == []


def test_app_starts_with_pyvmomi_hidden() -> None:
    """With the package hidden: every netmon module imports (no ImportError anywhere), the app
    is built, and the kind reports `installed: false` with the job / preview message."""
    code = HOOK_SRC + (
        "import importlib, json, pkgutil, netmon\n"
        "errors = []\n"
        "for m in pkgutil.walk_packages(netmon.__path__, 'netmon.'):\n"
        "    if '.migrations.versions.' in m.name:\n"
        "        continue\n"
        "    try:\n"
        "        importlib.import_module(m.name)\n"
        "    except ImportError as exc:\n"
        "        errors.append([m.name, str(exc)])\n"
        "from netmon.app import create_app\n"
        "from netmon.config import load_settings\n"
        "app = create_app(load_settings())\n"
        "from netmon.infra import kinds\n"
        "from netmon.infra.vsphere import client\n"
        "try:\n"
        "    client.import_pyvmomi()\n"
        "    raised = None\n"
        "except client.NotInstalled as exc:\n"
        "    raised = [exc.step, exc.error_class, str(exc)]\n"
        "print(json.dumps({'errors': errors, 'installed': kinds.REGISTRY['vsphere'].is_installed(),"
        " 'raised': raised, 'app': type(app).__name__}))\n"
    )
    env = {
        **os.environ,
        "PYTHONPATH": str(NETMON.parent),
        "NETMON_DATABASE_URL": "postgresql+asyncpg://u:p@127.0.0.1:1/none",
    }
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, env=env, check=False
    )
    assert out.returncode == 0, out.stderr[-2000:]
    assert "pyVmomi" not in out.stderr
    res = json.loads(out.stdout.strip().splitlines()[-1])
    assert res["errors"] == []
    assert res["installed"] is False
    assert res["raised"] == ["connect", "not_installed", MESSAGE]
    assert res["app"] == "FastAPI"


# ------------------------------------------------------------------ pure, in process
def test_not_installed_with_hook(hidden: None) -> None:
    assert client.installed() is False
    assert kinds.REGISTRY["vsphere"].is_installed() is False
    with pytest.raises(client.NotInstalled) as e:
        client.import_pyvmomi()
    assert (e.value.step, e.value.error_class, str(e.value)) == (
        "connect",
        "not_installed",
        MESSAGE,
    )
    assert not isinstance(e.value, ImportError)  # never an ImportError to the caller
    err = e.value.collect_error()
    assert (err.step, err.cls, err.message) == ("connect", "not_installed", MESSAGE)


def test_installed_is_evaluated_once(monkeypatch: pytest.MonkeyPatch) -> None:
    client.installed.cache_clear()
    calls = []
    monkeypatch.setattr(client, "_available", lambda: calls.append(1) or False)
    try:
        assert client.installed() is False and client.installed() is False
        assert calls == [1]
    finally:
        client.installed.cache_clear()


def test_installed_when_sys_modules_holds_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "pyVmomi", None)
    assert client._available() is False  # noqa: SLF001 - find_spec raises ValueError here
    with pytest.raises(client.NotInstalled):
        client.import_pyvmomi()


def _job(cred: CredentialHandle | None = CredentialHandle("vsphere", "node:7")) -> CollectJob:
    return CollectJob(
        job_id=CollectJob.new_id(),
        source="vsphere",
        device=DeviceRef(1, "vc", "vc.example.test"),
        binding_ids=[3],
        queries=[
            ResolvedQuery(3, "about", "vsphere", {"mode": "about"}),
            ResolvedQuery(3, "hosts", "vsphere", {"mode": "alarms", "exclude": []}),
        ],
        credential=cred,
        deadline_s=5,
    )


async def _open_credential(_h: CredentialHandle) -> dict[str, Any]:
    return {"username": "ro", "password": "x"}


@pytest.mark.parametrize("cached", [False, True])
async def test_job_fails_not_installed(
    hidden: None, cached: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both paths: `installed()` already false (checked before anything, also before the
    credential check), and `installed()` still cached true from start-up while the import fails
    now (the session's `open()` raises `NotInstalled`)."""
    if cached:
        monkeypatch.setattr(client, "_available", lambda: True)
        assert client.installed() is True
    # cached: a job without a credential stops at `no_credentials` before the session opens
    creds = [CredentialHandle("vsphere", "node:7")] + ([] if cached else [None])
    for cred in creds:
        pool = SessionPool()
        res = await pool.run_job(_job(cred), ExecCtx(), _open_credential)
        assert res.outcome == "failed"
        assert res.error is not None
        assert (res.error.step, res.error.cls, res.error.message) == (
            "connect",
            "not_installed",
            MESSAGE,
        )
        assert res.auth_failed is False and res.results == []
        assert "ImportError" not in json.dumps(res.__dict__, default=str)
        assert pool.opened(1, "vsphere") == 0
        await pool.close()


async def test_preview_reports_every_query(hidden: None) -> None:
    runner = Runner(
        DeviceRef(1, "vc", "vc.example.test"),
        ExecCtx(),
        credentials={"vsphere": CredentialHandle("vsphere", "node:7")},
        open_credential=_open_credential,
    )
    try:
        for qid in ("about", "alarms"):
            r = await runner.run(ResolvedQuery(3, qid, "vsphere", {"mode": "about"}), 5)
            assert (r.status, r.message) == ("error", MESSAGE)
    finally:
        await runner.close()


def test_never_counts_for_backoff_and_texts() -> None:
    now = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    s = cr.BackoffSettings()
    st = cr.PairState(1, None)
    for _ in range(5):
        st = cr.next_state(st, "failed", "not_installed", now, s)
    assert st == cr.PairState(1, None)
    t = texts.collection_error(
        source="vsphere",
        state="failed",
        step="connect",
        cls="not_installed",
        error=MESSAGE,
        pause_until=None,
        now=now,
    )
    assert t == texts.VSPHERE_NOT_INSTALLED
    assert t is not None and t["en"] == MESSAGE and t["he"]
    other = texts.collection_error(
        source="ldap",
        state="failed",
        step="connect",
        cls="not_installed",
        error=None,
        pause_until=None,
        now=now,
    )
    assert other is not None and "LDAP" in other["en"] and "LDAP" in other["he"]


# ------------------------------------------------------------------ database / API
@requires_db
async def test_kinds_endpoint_installed_false(
    rt: Any, admin: httpx.AsyncClient, hidden: None
) -> None:
    # [1.11 stage D] no area toggle: answered with no feature ON (test_infra_off.py)
    r = await admin.get("/api/infra/kinds")
    assert r.status_code == 200, r.text
    rt.features.values["infra_virtualization"] = True
    try:
        r = await admin.get("/api/infra/kinds")
        assert r.status_code == 200, r.text
        items = {i["kind"]: i for i in r.json()["items"]}
        vs = items["vsphere"]
        assert vs["installed"] is False
        assert (vs["source"], vs["safety_class"], vs["user_authorable"]) == (
            "vsphere",
            "R1",
            "yes",
        )
        assert vs["fields"][0] == {
            "name": "mode",
            "type": "enum",
            "required": True,
            "help": {
                "en": "objects | perf | alarms | about",
                "he": "objects | perf | alarms | about",
            },
        }
        assert items["http_get"]["installed"] is True
        assert "synthetic" not in items  # harness-only, harness not loaded
        for i in items.values():
            assert set(i) == {
                "kind",
                "source",
                "safety_class",
                "user_authorable",
                "installed",
                "fields",
            }
    finally:
        rt.features.values.pop("infra_virtualization", None)


@requires_db
async def test_not_installed_result_written_without_backoff(
    rt: Any, admin: httpx.AsyncClient, hidden: None
) -> None:
    from netmon.infra.collector.writer import WriteItem, apply_batch

    d = await make_device(admin, name="vc-not-installed", host="127.0.0.1")
    pool = SessionPool()
    for _ in range(4):
        job = _job()
        job = CollectJob(**{**job.__dict__, "device": DeviceRef(d["id"], "vc", "127.0.0.1")})
        res = await pool.run_job(job, ExecCtx(), _open_credential)
        await apply_batch(rt, [WriteItem(res, [], credential_ref="node:7")])
    async with rt.sessionmaker() as session:
        rows = [
            dict(r._mapping)  # noqa: SLF001
            for r in await session.execute(
                text(
                    "SELECT state, error_step, error_class, error, auth_failures, backoff_until "
                    "FROM infra_collection_state WHERE device_id = :d AND source = 'vsphere'"
                ),
                {"d": d["id"]},
            )
        ]
        paused = (
            await session.execute(text("SELECT count(*) FROM infra_credential_backoff"))
        ).scalar_one()
    assert rows == [
        {
            "state": "failed",
            "error_step": "connect",
            "error_class": "not_installed",
            "error": MESSAGE,
            "auth_failures": 0,
            "backoff_until": None,
        }
    ]
    assert paused == 0
