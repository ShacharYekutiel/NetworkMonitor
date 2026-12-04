"""[infra-S8] S8-02: the `hello` self-test (architecture § IT.13.3, IT.13.9, NL-S, NL-7 (c)).

Every check is a probe the runner makes itself; the app trusts none of them blindly (the peer
identity always comes from the kernel, IT.13.3), but a failed one makes the verdict
`not_isolated: <check>`. The modes are reported for display, so a weaker mechanism is never
silent.

`scripts_dir_not_writable_by_runner` tries to create a random name in the scripts directory
only after `os.access` says it cannot write there; a create that succeeds anyway is removed at
once and fails the check (the one write attempt the runner ever makes there).
"""

from __future__ import annotations

import errno
import os
import re
import secrets
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from netmon.scriptrunner.protocol import PROTOCOL, VERSION, HelloRequest

WINDOWS = sys.platform == "win32"
# IT.13.5: names that must not be in the runner's own environment
FORBIDDEN_ENV = ("DATABASE_URL", "NETMON_DATABASE_URL", "NETMON_SECRET_KEY")
SECRET_NAME_RE = re.compile(r"(?i)(password|secret|token|key)$")
RUNNER_ENV_ALLOWED = frozenset(
    {
        "NETMON_SCRIPTS_DIR",
        "NETMON_SCRIPT_RUNNER_SOCKET",
        "NETMON_RUNNER_CLIENT_UID",
        "NETMON_RUNNER_CLIENT_SID",
        "NETMON_RUNNER_CGROUP",
        "NETMON_RUNNER_TMP",
        "NETMON_RUNNER_STATE",
        "NETMON_RUNNER_DB_UID",
        "RUNTIME_DIRECTORY",
        "LANG",
        "TZ",
        "PATH",
    }
)


@dataclass(frozen=True, slots=True)
class Modes:
    exec_mode: str  # sealed_copy | open_fd
    kill_mode: str  # cgroup | subreaper | job_object
    process_limit_mode: str  # cgroup | rlimit | job_object
    memory_limit_mode: str  # cgroup | rlimit_data | job_object


def env_offenders(environ: dict[str, str]) -> list[str]:
    """Names (never values) of app secrets in the runner's own environment."""
    return sorted(
        k
        for k in environ
        if k not in RUNNER_ENV_ALLOWED and (k in FORBIDDEN_ENV or SECRET_NAME_RE.search(k))
    )


def _unreadable(path: Path) -> bool:
    try:
        if path.is_dir() or not path.exists():
            os.listdir(path)
        else:
            with open(path, "rb") as f:
                f.read(1)
    except (PermissionError, FileNotFoundError, NotADirectoryError):
        return True
    except OSError as e:
        return e.errno in (errno.EACCES, errno.ENOENT, errno.EPERM)
    return False


def data_dir_unreadable(data_dir: str) -> bool:
    """IT.13.9: the app's data directory cannot be listed and `secret.key` cannot be opened."""
    d = Path(data_dir)
    return _unreadable(d) and _unreadable(d / "secret.key")


def scripts_dir_not_writable_by_runner(scripts_dir: Path) -> bool:
    if os.access(scripts_dir, os.W_OK):
        return False
    probe = scripts_dir / f".netmon-probe-{secrets.token_hex(8)}"
    try:
        fd = os.open(probe, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except OSError:
        return True
    os.close(fd)
    try:
        os.unlink(probe)
    except OSError:
        pass
    return False


def scripts_dir_not_writable_by_app(scripts_dir: Path) -> bool:
    if WINDOWS:  # pragma: no cover - Windows
        from netmon.scriptrunner import winapi

        owner, can_write = winapi.writers(str(scripts_dir))
        return owner in winapi.ADMIN_SIDS and not (can_write - winapi.ADMIN_SIDS)
    st = os.stat(scripts_dir)
    return st.st_uid == 0 and not st.st_mode & 0o022


def identity() -> dict[str, Any]:
    if WINDOWS:  # pragma: no cover - Windows
        from netmon.scriptrunner import winapi

        return {"sid": winapi.current_sid(), "name": os.environ.get("USERNAME", "")}
    uid = os.getuid()
    try:
        import pwd

        name = pwd.getpwuid(uid).pw_name
    except (KeyError, ImportError):
        name = str(uid)  # a DynamicUser= / container UID with no passwd entry
    return {"uid": uid, "gid": os.getgid(), "name": name}


def separate_identity(req: HelloRequest) -> bool:
    if WINDOWS:  # pragma: no cover - Windows
        from netmon.scriptrunner import winapi

        sid = winapi.current_sid()
        bad = {winapi.SID_SYSTEM, winapi.SID_LOCAL_SERVICE, winapi.SID_NETWORK_SERVICE}
        return sid != req.app_sid and sid not in bad and not winapi.is_admin()
    uid = os.getuid()
    return uid != 0 and req.app_uid is not None and uid != req.app_uid


def hello(
    req: HelloRequest,
    scripts_dir: Path,
    modes: Modes,
    sealed: tuple[bool, str],
    environ: dict[str, str] | None = None,
    lost_runs: list[dict[str, Any]] | None = None,
    dedication: tuple[bool, str] = (False, "not checked"),
) -> dict[str, Any]:
    environ = dict(os.environ) if environ is None else environ
    present = scripts_dir.is_dir()
    offenders = env_offenders(environ)
    checks = {
        "separate_identity": separate_identity(req),
        "data_dir_unreadable": data_dir_unreadable(req.data_dir),
        "scripts_dir_not_writable_by_runner": present
        and scripts_dir_not_writable_by_runner(scripts_dir),
        "scripts_dir_not_writable_by_app": present and scripts_dir_not_writable_by_app(scripts_dir),
        "scripts_dir_present": present,
        "runner_env_clean": not offenders,
        "sealed_copy_available": sealed[0],
        "uid_dedicated": dedication[0],
    }
    reason = dedication[1]
    if (
        checks["uid_dedicated"]
        and not WINDOWS
        and req.app_uid is not None
        and req.app_uid == os.getuid()
    ):
        checks["uid_dedicated"], reason = False, f"the runner's UID {req.app_uid} is the app's"
    if checks["uid_dedicated"] and WINDOWS and req.app_sid is not None:  # pragma: no cover
        from netmon.scriptrunner import winapi

        if winapi.current_sid() == req.app_sid:
            checks["uid_dedicated"], reason = False, "the runner's SID is the app's"
    details = {}
    if offenders:
        details["runner_env_clean"] = "app secret variables: " + ", ".join(offenders)
    if not checks["uid_dedicated"]:
        details["uid_dedicated"] = reason
    if not sealed[0] and sealed[1]:
        details["sealed_copy_available"] = sealed[1]
    return {
        "protocol": PROTOCOL,
        "version": VERSION,
        "platform": "windows" if WINDOWS else "linux",
        "identity": identity(),
        "scripts_dir": str(scripts_dir),
        "checks": checks,
        "details": details,
        "lost_runs": list(lost_runs or []),
        "exec_mode": modes.exec_mode,
        "kill_mode": modes.kill_mode,
        "process_limit_mode": modes.process_limit_mode,
        "memory_limit_mode": modes.memory_limit_mode,
    }
