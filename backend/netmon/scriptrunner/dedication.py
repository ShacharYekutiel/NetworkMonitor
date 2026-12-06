"""[infra-S8] `uid_dedicated`: is the runner's identity its own? (architecture § IT.13.5,
IT.13.9; network lead 2026-12-04: the UID sweep at start is allowed only for a dedicated
identity, never for a shared one.)

POSIX: the check fails closed when any of these holds:
- the runner UID is 0;
- it is the app's UID (NETMON_RUNNER_CLIENT_UID at start; `hello`'s app identity later);
- it is the database's UID (NETMON_RUNNER_DB_UID) or the `postgres` account's, if one exists;
- it is the UID of any account with a real login shell;
- the runner's own passwd entry has a real login shell (anything but `nologin` / `false`), or
  there is no entry;
- the installer marker (`/etc/netmon/script-runner.identity`) is missing, not a regular file,
  not owned by root, writable by group or others (the file or its folder), or does not name the
  runner's account on its one line.

A "real login shell" is a shell listed in /etc/shells whose name is not `nologin` / `false`
(without /etc/shells: any shell but those two).

Windows: the runner token's user SID must be the service SID of `NetMonScriptRunner`
(`S-1-5-80-…`, derived from the service name), not SYSTEM / LocalService / NetworkService, not a
member of Administrators, not the app's SID, and the marker
(`%ProgramFiles%\\NetworkMonitor\\script-runner.identity`, owned by and writable only by
Administrators / SYSTEM) must name `NT SERVICE\\NetMonScriptRunner`.

Accounts are looked up only through `pwd` (getpwuid / getpwnam / getpwall), never by reading
/etc/passwd: with systemd's DynamicUser= the runner's account is served by nss-systemd and has
no /etc/passwd line. Its UID may also change across restarts; a UID sweep after such a change
does not see the old UID's processes. That is accepted (network lead, 2026-12-04):
KillMode=control-group and the record sweep cover them.

Pure where it can be: the accounts, the shells list and the marker path are parameters.
"""

from __future__ import annotations

import hashlib
import os
import stat
import struct
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

WINDOWS = sys.platform == "win32"
DEFAULT_MARKER = (
    os.path.join(
        os.environ.get("ProgramFiles", r"C:\Program Files"),
        "NetworkMonitor",
        "script-runner.identity",
    )
    if WINDOWS
    else "/etc/netmon/script-runner.identity"
)
NO_LOGIN = ("nologin", "false")
SERVICE_NAME = "NetMonScriptRunner"


@dataclass(frozen=True, slots=True)
class Account:
    name: str
    uid: int
    shell: str


def system_accounts() -> list[Account]:
    """Every account NSS enumerates (files, nss-systemd, ...)."""
    import pwd

    return [Account(p.pw_name, p.pw_uid, p.pw_shell) for p in pwd.getpwall()]


def account_of_uid(uid: int) -> Account | None:
    """getpwuid: also finds a DynamicUser= account NSS may not enumerate."""
    import pwd

    try:
        p = pwd.getpwuid(uid)
    except KeyError:
        return None
    return Account(p.pw_name, p.pw_uid, p.pw_shell)


def account_named(name: str) -> Account | None:
    import pwd

    try:
        p = pwd.getpwnam(name)
    except KeyError:
        return None
    return Account(p.pw_name, p.pw_uid, p.pw_shell)


def system_shells() -> list[str] | None:
    try:
        lines = Path("/etc/shells").read_text().splitlines()
    except OSError:
        return None
    return [ln.strip() for ln in lines if ln.strip() and not ln.startswith("#")]


def real_login_shell(shell: str, shells: list[str] | None) -> bool:
    name = os.path.basename(shell.strip())
    if not name:
        return True  # an empty shell field means /bin/sh
    if name in NO_LOGIN:
        return False
    return True if shells is None else shell.strip() in shells


def _marker_names(path: str, expected: str) -> str | None:
    """None when the marker is valid and names `expected`, else the reason. The file is opened
    with O_NOFOLLOW (a symlink fails closed) and checked through its descriptor; its folder is
    checked with lstat (a symlinked folder fails closed too)."""
    parent_path = os.path.dirname(os.path.abspath(path))
    try:
        parent = os.lstat(parent_path)
    except OSError:
        return f"the folder of the installer marker {path} cannot be read"
    if not stat.S_ISDIR(parent.st_mode):
        return f"the folder of the installer marker {path} is not a plain folder"
    if parent.st_uid != 0 or parent.st_mode & 0o022:
        return (
            f"the folder of the installer marker {path} is not root-owned or is writable by others"
        )
    try:
        fd = os.open(
            path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        )
    except FileNotFoundError:
        return f"installer marker {path} is missing"
    except OSError as e:
        kind = type(e).__name__
        return f"installer marker {path} cannot be opened ({kind}; a symbolic link is refused)"
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return f"installer marker {path} is not a regular file"
        if st.st_uid != 0:
            return f"installer marker {path} is not owned by root"
        if st.st_mode & 0o022:
            return f"installer marker {path} is writable by group or others"
        raw = os.read(fd, 4096)
    finally:
        os.close(fd)
    try:
        lines = [ln.strip() for ln in raw.decode("utf-8").splitlines() if ln.strip()]
    except UnicodeDecodeError:
        return f"installer marker {path} is not UTF-8 text"
    if lines != [expected]:
        return f"installer marker {path} does not name the runner's account ({expected})"
    return None


def uid_dedicated(
    uid: int,
    *,
    app_uid: int | None,
    db_uid: int | None,
    marker: str,
    accounts: Iterable[Account] | None = None,
    own: Account | None = None,
    postgres: Account | None = None,
    shells: list[str] | None = None,
    use_system_shells: bool = True,
) -> tuple[bool, str]:
    """(dedicated, reason). The reason names the first failed condition (no secret)."""
    if uid == 0:
        return False, "the runner runs as UID 0"
    if app_uid is not None and uid == app_uid:
        return False, f"the runner's UID {uid} is the app's"
    system = accounts is None
    accts = list(system_accounts() if system else accounts)  # type: ignore[arg-type]
    if system:
        own = own or account_of_uid(uid)
        postgres = postgres or account_named("postgres")
    else:
        own = own or next((a for a in accts if a.uid == uid), None)
        postgres = postgres or next((a for a in accts if a.name == "postgres"), None)
    if shells is None and use_system_shells:
        shells = system_shells()
    if db_uid is not None and uid == db_uid:
        return False, f"the runner's UID {uid} is the database's (NETMON_RUNNER_DB_UID)"
    if postgres is not None and postgres.uid == uid:
        return False, f"the runner's UID {uid} is the postgres account's"
    if own is None:
        return False, f"UID {uid} has no account (the marker cannot name it)"
    same = [a for a in accts if a.uid == uid and a.name != own.name] + [own]
    for a in same:
        if real_login_shell(a.shell, shells):
            return (
                False,
                f"account {a.name} with UID {uid} has a login shell ({a.shell or '/bin/sh'})",
            )
    names = sorted({a.name for a in same})
    if len(names) != 1:
        return False, f"UID {uid} is shared by the accounts {', '.join(names)}"
    why = _marker_names(marker, names[0])
    if why:
        return False, why
    return True, ""


# --- Windows -----------------------------------------------------------------------------------


def service_sid(name: str) -> str:
    """The SID of a service's virtual account (NT SERVICE\\<name>): S-1-5-80- followed by the
    SHA-1 of the upper-cased name in UTF-16LE, read as five little-endian 32-bit numbers."""
    digest = hashlib.sha1(name.upper().encode("utf-16-le"), usedforsecurity=False).digest()
    return "S-1-5-80-" + "-".join(str(x) for x in struct.unpack("<5I", digest))


def sid_dedicated(
    sid: str,
    *,
    app_sid: str | None,
    is_admin: bool,
    marker_text: str | None,
    marker_ok: bool,
) -> tuple[bool, str]:
    """Windows `uid_dedicated` (pure part; the caller reads the token, the marker and its ACL)."""
    from netmon.scriptrunner.winapi import SID_LOCAL_SERVICE, SID_NETWORK_SERVICE, SID_SYSTEM

    if sid in (SID_SYSTEM, SID_LOCAL_SERVICE, SID_NETWORK_SERVICE):
        return False, f"the runner runs as a built-in account ({sid})"
    if is_admin:
        return False, "the runner's account is a member of Administrators"
    if app_sid is not None and sid == app_sid:
        return False, "the runner's SID is the app's"
    if sid != service_sid(SERVICE_NAME):
        return False, f"the runner's SID is not the service SID of {SERVICE_NAME}"
    if marker_text is None:
        return False, "installer marker is missing"
    if not marker_ok:
        return (
            False,
            "installer marker is writable by an account other than Administrators / SYSTEM",
        )
    if [ln.strip() for ln in marker_text.splitlines() if ln.strip()] != [
        f"NT SERVICE\\{SERVICE_NAME}"
    ]:
        return False, f"installer marker does not name NT SERVICE\\{SERVICE_NAME}"
    return True, ""
