"""[infra-F0] Import rule of the collector code (architecture § IT.3.2): `netmon.infra.kinds.*`
and `netmon.infra.collector.sessions` (plus the pure modules they use) never import the
database layer or the runtime, directly (AST scan) or indirectly (a fresh interpreter imports
them and the forbidden modules must not be loaded)."""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

NETMON = Path(__file__).resolve().parents[1] / "netmon"
FORBIDDEN = ("netmon.db", "netmon.models", "sqlalchemy", "asyncpg", "netmon.runtime")

# collector code and the pure modules it is built on
RULED = sorted(
    [
        *(NETMON / "infra" / "kinds").glob("*.py"),
        *(NETMON / "infra" / "vsphere").glob("*.py"),  # [infra-S1] collector code (IT.6.1)
        *(NETMON / "infra" / "rest").glob("*.py"),  # [infra-S2] collector code (IT.7.1)
        *(NETMON / "infra" / "winrm").glob("*.py"),  # [infra-S3] collector code (IT.8.1)
        *(NETMON / "infra" / "linux").glob("*.py"),  # [1.11 stage E] collector code
        *(NETMON / "infra" / "redfish").glob("*.py"),  # [1.11 stage E] collector code
        *(  # [1.11 stage E] collector code; conntest.py is the API side
            p for p in (NETMON / "infra" / "ipmi").glob("*.py") if p.name != "conntest.py"
        ),
        *(  # [infra-S5] collector code (IT.10.1); store.py / ag.py are the database side
            p
            for p in (NETMON / "infra" / "sql").glob("*.py")
            if p.name not in ("store.py", "ag.py")
        ),
        NETMON / "infra" / "collector" / "sessions.py",
        NETMON / "infra" / "collector" / "cache.py",  # [F0-03] pure: QueryResults only
        NETMON / "infra" / "collector" / "interface.py",
        NETMON / "infra" / "collector" / "cluster.py",  # [infra-S4] S4-05 pure: plans, results
        NETMON / "infra" / "collector" / "__init__.py",
        NETMON / "infra" / "__init__.py",
        NETMON / "infra" / "denylist.py",
        NETMON / "infra" / "sqlcheck.py",
    ]
)


def _module_name(path: Path) -> str:
    rel = path.relative_to(NETMON.parent).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _imports(path: Path) -> list[str]:
    return _imports_of(path.read_text(encoding="utf-8"), _module_name(path), path.name)


def _imports_of(source: str, module: str, filename: str) -> list[str]:
    tree = ast.parse(source, filename)
    pkg = module.split(".")
    if filename != "__init__.py":
        pkg = pkg[:-1]
    out: list[str] = []
    for node in ast.walk(tree):  # also imports inside functions (lazy imports count)
        if isinstance(node, ast.Import):
            out.extend(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = pkg[: len(pkg) - node.level + 1]
                mod = ".".join(base + ([node.module] if node.module else []))
            else:
                mod = node.module or ""
            out.append(mod)
            out.extend(f"{mod}.{a.name}" for a in node.names)
    return out


def _forbidden(name: str) -> bool:
    return any(name == f or name.startswith(f + ".") for f in FORBIDDEN)


def test_rule_covers_files() -> None:
    existing = [p for p in RULED if p.exists()]
    assert NETMON / "infra" / "kinds" / "__init__.py" in existing
    assert NETMON / "infra" / "kinds" / "http_get.py" in existing
    assert NETMON / "infra" / "vsphere" / "client.py" in existing  # [infra-S1]


@pytest.mark.parametrize("path", [p for p in RULED if p.exists()], ids=lambda p: p.name)
def test_no_forbidden_import_in_source(path: Path) -> None:
    bad = [m for m in _imports(path) if _forbidden(m)]
    assert bad == [], f"{path.relative_to(NETMON.parent)} imports {bad}"


def test_ast_scan_detects_a_forbidden_import() -> None:
    """The scanner itself works (absolute, relative and lazy imports)."""
    src = (
        "from sqlalchemy import select\n"
        "def f():\n    import netmon.runtime\n"
        "from ..collector import interface\n"
        "from .. import models\n"
    )
    found = _imports_of(src, "netmon.infra.kinds.probe", "probe.py")
    assert "sqlalchemy" in found and "netmon.runtime" in found
    assert "netmon.infra.collector.interface" in found
    assert "netmon.infra.models" in found  # relative: resolved against the package
    assert [m for m in found if _forbidden(m)] == [
        "sqlalchemy",
        "sqlalchemy.select",
        "netmon.runtime",
    ]


def test_no_forbidden_module_loaded_transitively() -> None:
    mods = sorted({_module_name(p) for p in RULED if p.exists()})
    code = (
        "import importlib, json, sys\n"
        f"for m in {mods!r}:\n    importlib.import_module(m)\n"
        "print(json.dumps(sorted(sys.modules)))\n"
    )
    env = {**os.environ, "PYTHONPATH": str(NETMON.parent)}
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, env=env, check=True
    )
    loaded = json.loads(out.stdout.strip().splitlines()[-1])
    bad = [m for m in loaded if _forbidden(m)]
    assert bad == [], bad
