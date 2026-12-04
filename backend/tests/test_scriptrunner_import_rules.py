"""[infra-S8] Static rules of the script runner and the app side (architecture § IT.13.1, IT.13.3;
NL-4′, NL-S), by AST scan and by a fresh interpreter:

1. `netmon.scriptrunner.*` imports the Python standard library and itself only: nothing else of
   netmon (database, models, settings, secrets, services ...), no third-party library;
2. no remote-execution import under `netmon/scriptrunner/` or `netmon/infra/scripts/`;
3. the app side (`netmon/infra/scripts/`) contains no executor (IT.13.3: never a fallback to
   running a script in the app's process);
4. NL-4′ no write path: no call that writes a file by path in either package, except the few
   listed below, each with its reason (none of them can reach the scripts directory: cgroup
   control files, the run's private temp directory, the socket, the runner's own probe that
   fails `hello` when it succeeds).
"""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

NETMON = Path(__file__).resolve().parents[1] / "netmon"
RUNNER = NETMON / "scriptrunner"
APP_SIDE = NETMON / "infra" / "scripts"

RUNNER_FILES = sorted(RUNNER.glob("*.py"))
APP_FILES = sorted(APP_SIDE.glob("*.py"))

THIRD_PARTY_FORBIDDEN = ("sqlalchemy", "asyncpg", "httpx", "cryptography", "pydantic", "fastapi")
REMOTE_EXEC = (
    "paramiko",
    "asyncssh",
    "pypsrp",
    "psrpcore",
    "spnego",
    "winrm",
    "netmon.infra.winrm",
    "netmon.infra.psrp",
)
# IT.13.3: the app contains no executor
EXECUTOR_CALLS = {
    "os.system", "os.popen", "os.fork", "os.forkpty", "os.execv", "os.execve", "os.execl",
    "os.execle", "os.execlp", "os.execlpe", "os.execvp", "os.execvpe", "os.spawnl", "os.spawnle",
    "os.spawnlp", "os.spawnlpe", "os.spawnv", "os.spawnve", "os.spawnvp", "os.spawnvpe",
    "os.posix_spawn", "os.posix_spawnp", "asyncio.create_subprocess_exec",
    "asyncio.create_subprocess_shell", "pty.spawn",
}  # fmt: skip
# NL-4′: calls that write or change a file system entry by path
PATH_WRITERS = {
    "os.rename", "os.replace", "os.renames", "os.link", "os.symlink", "os.mkdir", "os.makedirs",
    "os.chmod", "os.lchmod", "os.chown", "os.lchown", "os.truncate", "os.unlink", "os.remove",
    "os.rmdir", "os.removedirs", "os.mkfifo", "os.mknod", "os.utime", "shutil.copy",
    "shutil.copy2", "shutil.copyfile", "shutil.copytree", "shutil.move", "shutil.rmtree",
    "tempfile.mkdtemp", "tempfile.mkstemp", "tempfile.NamedTemporaryFile",
    "tempfile.TemporaryFile", "tempfile.TemporaryDirectory",
}  # fmt: skip
PATH_METHODS = {
    "write_text", "write_bytes", "touch", "mkdir", "rmdir", "unlink", "rename", "replace",
    "symlink_to", "hardlink_to", "chmod", "lchmod",
}  # fmt: skip
WRITE_FLAGS = {"O_WRONLY", "O_RDWR", "O_CREAT", "O_APPEND", "O_TRUNC", "O_TMPFILE"}

# (module, function) → the writes it may make, and why
ALLOWED: dict[tuple[str, str], tuple[set[str], str]] = {
    ("cgroup", "_write"): ({"os.open"}, "cgroup control files of the delegated subtree"),
    ("cgroup", "detect"): ({".mkdir", ".rmdir"}, "the runner's leaf and a probe cgroup"),
    ("cgroup", "RunCgroup.__init__"): ({".mkdir"}, "the run's cgroup"),
    ("cgroup", "RunCgroup.remove"): ({".rmdir"}, "the run's cgroup"),
    ("selftest", "scripts_dir_not_writable_by_runner"): (
        {"os.open", "os.unlink"},
        "probe create, only after os.access said no; removed at once and fails `hello`",
    ),
    ("server", "_ensure_stdio"): ({"os.open"}, "/dev/null on fds 0-2"),
    ("server", "_listen_posix"): ({"os.unlink", "os.chmod"}, "a stale socket; the socket's mode"),
    ("server", "serve_posix"): ({"os.unlink"}, "the runner's own socket at stop"),
    ("exec_posix", "_execute"): (
        {"tempfile.mkdtemp", "shutil.rmtree"},
        "the run's private temp dir",
    ),
    ("exec_posix", "_force_remove"): ({"os.chmod"}, "inside the run's temp dir, to remove it"),
    ("runstate", "RunState.open"): ({".mkdir", "os.chmod"}, "the runner's own state directory"),
    ("runstate", "RunState._write_json"): (
        {"os.open", "os.replace"},
        "run records / lost_runs in the state directory",
    ),
    ("runstate", "RunState.remove_record"): ({"os.unlink"}, "a run record, after the reply"),
    ("runstate", "RunState.take_delivered"): ({"os.unlink"}, "lost_runs, once delivered"),
    ("runstate", "startup_sweep"): ({"os.unlink"}, "a swept run record"),
    ("exec_windows", "run_script"): (
        {"tempfile.mkdtemp", "shutil.rmtree"},
        "the run's private temp dir",
    ),
}


def _module(path: Path) -> str:
    rel = path.relative_to(NETMON.parent).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def imports_of(source: str, module: str, is_init: bool) -> list[str]:
    tree = ast.parse(source)
    pkg = module.split(".") if is_init else module.split(".")[:-1]
    out: list[str] = []
    for node in ast.walk(tree):  # lazy imports inside functions count too
        if isinstance(node, ast.Import):
            out.extend(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = pkg[: len(pkg) - node.level + 1]
                mod = ".".join(base + ([node.module] if node.module else []))
            else:
                mod = node.module or ""
            out.append(mod)
    return out


def _under(name: str, prefixes: tuple[str, ...] | list[str]) -> bool:
    return any(name == p or name.startswith(p + ".") for p in prefixes)


def runner_import_violations(names: list[str]) -> list[str]:
    bad = []
    for n in names:
        root = n.split(".")[0]
        if root == "__future__":
            continue
        if root == "netmon":
            if not _under(n, ["netmon.scriptrunner"]) and n != "netmon":
                bad.append(n)
        elif root not in sys.stdlib_module_names:
            bad.append(n)
    return bad


def _dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted(node.value)
        return f"{base}.{node.attr}" if base else f".{node.attr}"
    return ""


class _Scan(ast.NodeVisitor):
    """Calls with their enclosing (Class.)function name."""

    def __init__(self) -> None:
        self.stack: list[str] = []
        self.calls: list[tuple[str, str, ast.Call]] = []

    def _scope(self, node: ast.AST, name: str) -> None:
        self.stack.append(name)
        self.generic_visit(node)
        self.stack.pop()

    def visit_ClassDef(self, node: ast.ClassDef) -> None:  # noqa: N802
        self._scope(node, node.name)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:  # noqa: N802
        self._scope(node, node.name)

    visit_AsyncFunctionDef = visit_FunctionDef  # type: ignore[assignment]  # noqa: N815

    def visit_Call(self, node: ast.Call) -> None:  # noqa: N802
        fn = ".".join(s for s in self.stack if s and s[0].isupper())  # class prefix
        funcs = [s for s in self.stack if not (s and s[0].isupper())]
        scope = ".".join(x for x in [fn, funcs[0] if funcs else ""] if x)
        if fn and funcs:
            scope = f"{fn}.{funcs[0]}"
        elif funcs:
            scope = funcs[0]
        self.calls.append((scope, _dotted(node.func), node))
        self.generic_visit(node)


def _open_mode(call: ast.Call) -> str | None:
    mode = call.args[1] if len(call.args) > 1 else None
    for kw in call.keywords:
        if kw.arg == "mode":
            mode = kw.value
    if mode is None:
        return "r"
    if isinstance(mode, ast.Constant) and isinstance(mode.value, str):
        return mode.value
    return "?"  # not a literal: treated as a write


def write_calls(source: str) -> list[tuple[str, str]]:
    """(scope, kind) of every call that can write a file system entry by path."""
    scan = _Scan()
    scan.visit(ast.parse(source))
    out = []
    for scope, name, call in scan.calls:
        if name in ("open", "io.open", "builtins.open"):
            mode = _open_mode(call)
            if mode is None or any(c in mode for c in "wax+?"):
                out.append((scope, "open"))
        elif name == "os.open":
            flags = {n.attr for n in ast.walk(call) if isinstance(n, ast.Attribute)} | {
                n.id for n in ast.walk(call) if isinstance(n, ast.Name)
            }
            if flags & WRITE_FLAGS:
                out.append((scope, "os.open"))
        elif name in PATH_WRITERS:
            out.append((scope, name))
        elif name.startswith(".") or "." in name:
            method = name.rsplit(".", 1)[-1]
            if method in ("replace", "rename") and len(call.args) + len(call.keywords) != 1:
                continue  # str.replace(old, new): Path.replace / rename take one target
            if method in PATH_METHODS and not name.startswith(("os.", "shutil.")):
                out.append((scope, "." + method))
    return out


def executor_calls(source: str) -> list[str]:
    scan = _Scan()
    scan.visit(ast.parse(source))
    return [
        name
        for _, name, _ in scan.calls
        if name in EXECUTOR_CALLS or name.startswith("subprocess.")
    ]


# --- the rules ---------------------------------------------------------------------------------


def test_rule_covers_the_packages() -> None:
    names = {p.name for p in RUNNER_FILES}
    assert {"protocol.py", "server.py", "listing.py", "selftest.py", "exec_posix.py",
            "exec_windows.py", "masking.py", "cgroup.py", "winapi.py",
            "runstate.py"} <= names  # fmt: skip
    assert APP_SIDE / "contract.py" in APP_FILES


@pytest.mark.parametrize("path", RUNNER_FILES, ids=lambda p: p.name)
def test_runner_imports_stdlib_and_itself_only(path: Path) -> None:
    names = imports_of(path.read_text(encoding="utf-8"), _module(path), path.name == "__init__.py")
    assert runner_import_violations(names) == [], path.name


@pytest.mark.parametrize(
    "path", RUNNER_FILES + APP_FILES, ids=lambda p: f"{p.parent.name}/{p.name}"
)
def test_no_remote_execution_import(path: Path) -> None:
    names = imports_of(path.read_text(encoding="utf-8"), _module(path), path.name == "__init__.py")
    assert [n for n in names if _under(n, REMOTE_EXEC)] == []


@pytest.mark.parametrize("path", APP_FILES, ids=lambda p: p.name)
def test_app_side_has_no_executor(path: Path) -> None:
    src = path.read_text(encoding="utf-8")
    names = imports_of(src, _module(path), path.name == "__init__.py")
    assert "subprocess" not in names and "pty" not in names
    assert executor_calls(src) == []


@pytest.mark.parametrize("path", RUNNER_FILES, ids=lambda p: p.name)
def test_runner_never_starts_a_shell_or_subprocess(path: Path) -> None:
    src = path.read_text(encoding="utf-8")
    names = imports_of(src, _module(path), path.name == "__init__.py")
    assert "subprocess" not in names and "pty" not in names
    bad = [n for n in executor_calls(src) if n not in ("os.fork", "os.execve")]
    assert bad == []


@pytest.mark.parametrize(
    "path", RUNNER_FILES + APP_FILES, ids=lambda p: f"{p.parent.name}/{p.name}"
)
def test_no_write_path(path: Path) -> None:
    """NL-4′: no write by path, except the allow-listed (module, function) pairs."""
    mod = path.stem
    side = "runner" if path.parent == RUNNER else "app"
    bad = []
    for scope, kind in write_calls(path.read_text(encoding="utf-8")):
        allowed = ALLOWED.get((mod, scope)) if side == "runner" else None
        if not allowed or kind not in allowed[0]:
            bad.append(f"{mod}.{scope}: {kind}")
    assert bad == []


def test_allow_list_is_not_stale() -> None:
    """Every allow-list entry is still used (so it cannot silently cover a new write)."""
    used = set()
    for path in RUNNER_FILES:
        for scope, kind in write_calls(path.read_text(encoding="utf-8")):
            if kind in ALLOWED.get((path.stem, scope), (set(), ""))[0]:
                used.add((path.stem, scope))
    assert used == set(ALLOWED)


def test_scanners_detect_violations() -> None:
    src = (
        "import subprocess\nimport os, sqlalchemy\nfrom netmon.services import settings\n"
        "from ..infra import winrm\n"
        "def f(p, m):\n"
        "    open(p, 'w'); open(p, m); open(p); open(p, mode='rb')\n"
        "    os.open(p, os.O_WRONLY | os.O_CREAT)\n    os.open(p, os.O_RDONLY)\n"
        "    p.write_text('x'); shutil.copy(p, p); os.replace(p, p)\n"
        "    p.replace(q); s.replace('a', 'b')\n"
        "    os.system('x'); asyncio.create_subprocess_exec('x'); subprocess.run(['x'])\n"
    )
    names = imports_of(src, "netmon.scriptrunner.x", False)
    assert runner_import_violations(names) == ["sqlalchemy", "netmon.services", "netmon.infra"]
    assert "netmon.infra" in [n for n in names if _under(n, ["netmon.infra"])]
    assert write_calls(src) == [
        ("f", "open"), ("f", "open"), ("f", "os.open"), ("f", ".write_text"),
        ("f", "shutil.copy"), ("f", "os.replace"), ("f", ".replace"),
    ]  # fmt: skip
    assert executor_calls(src) == ["os.system", "asyncio.create_subprocess_exec", "subprocess.run"]


def test_fresh_interpreter_loads_nothing_of_the_app() -> None:
    mods = sorted(_module(p) for p in RUNNER_FILES)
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
    app = [m for m in loaded if m.startswith("netmon.") and not m.startswith("netmon.scriptrunner")]
    assert app == []
    assert [m for m in loaded if _under(m, THIRD_PARTY_FORBIDDEN + REMOTE_EXEC)] == []
