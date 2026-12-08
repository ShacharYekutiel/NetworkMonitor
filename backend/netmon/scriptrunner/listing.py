"""[infra-S8] S8-02: listing and reading the scripts directory (architecture § IT.13.4).

`list_scripts()` walks the scripts directory (hidden entries skipped, sorted by path, at most
`max_files` entries: the rest is counted in `more`), checks each file and hashes it. Nothing is
ever written; content is never returned by `list`.

Depth: a file directly in the scripts directory is at level 1, `a/b.sh` at level 2; files at
levels up to `max_depth` (`custom_scripts_max_depth`, owner item 53) are listed.

File states (IT.13.3 `list`): `ok`, `not_executable`, `not_admin_owned`, `writable_by_others`,
`symlink`, `too_large`, `unsupported_type`. A file the runner cannot read is `not_executable`
with the detail "not readable by the runner". A non-regular file (FIFO, socket, device) is
`unsupported_type` and is never opened.

`open_script()` is the only way the runner opens a script for `read` and `run` (POSIX): the
path is walked one component at a time from a descriptor of the scripts directory with
`O_NOFOLLOW` (unless links are allowed), so a `..` or a link in a middle component cannot lead
outside, and the returned descriptor is what gets hashed and run (never a re-open, IT.13.4).
"""

from __future__ import annotations

import errno
import hashlib
import os
import stat
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from netmon.scriptrunner.protocol import PATH_MAX_CHARS, ListRequest, ReadRequest, refused

WINDOWS = sys.platform == "win32"
CHUNK = 1 << 20
O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
O_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
O_BINARY = getattr(os, "O_BINARY", 0)

# IT.13.4: runnable types on Windows, by extension
WINDOWS_KINDS = {".exe": "exec", ".py": "py", ".ps1": "ps1"}
WINDOWS_NEVER = (".bat", ".cmd")  # cmd.exe re-parses arguments: an argument-injection class


@dataclass(slots=True)
class Entry:
    path: str
    sha256: str | None
    size: int
    mtime: float
    kind: str
    state: str
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "sha256": self.sha256,
            "size": self.size,
            "mtime": self.mtime,
            "kind": self.kind,
            "state": self.state,
            "detail": self.detail,
        }


class Refused(Exception):
    """A `read` / `run` refusal (IT.13.3): reason + detail."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail}")
        self.reason = reason
        self.detail = detail

    def response(self) -> dict[str, Any]:
        return refused(self.reason, self.detail)


# --- checks ------------------------------------------------------------------------------------


def errno_name(e: OSError) -> str:
    return errno.errorcode.get(e.errno or 0, str(e.errno))


def posix_owner_state(chain: list[os.stat_result]) -> tuple[str, str] | None:
    """IT.13.4 owner check (POSIX): the file and every directory up to the scripts directory
    owned by UID 0 and not group- / other-writable. None = fine, else (state, detail)."""
    for i, st in enumerate(chain):
        what = "the file" if i == len(chain) - 1 else "a folder above it"
        if st.st_uid != 0:
            return "not_admin_owned", f"{what} is owned by UID {st.st_uid}, not root"
        if st.st_mode & 0o022:
            return "writable_by_others", f"{what} is writable by group or others"
    return None


def windows_owner_state(paths: list[str]) -> tuple[str, str] | None:  # pragma: no cover - Windows
    from netmon.scriptrunner import winapi

    for i, p in enumerate(paths):
        what = "the file" if i == len(paths) - 1 else "a folder above it"
        owner, can_write = winapi.writers(p)
        if owner not in winapi.ADMIN_SIDS:
            return "not_admin_owned", f"{what} is owned by {owner}, not an administrator"
        others = sorted(can_write - winapi.ADMIN_SIDS)
        if others:
            return "writable_by_others", f"{what} is writable by {', '.join(others)}"
    return None


def windows_kind(name: str, powershell: bool) -> tuple[str, str | None, str]:
    """(kind, unsupported detail or None) for a Windows file name (IT.13.4)."""
    ext = os.path.splitext(name)[1].lower()
    if ext in WINDOWS_NEVER:
        return "exec", "batch files are never run (cmd.exe re-parses arguments)", ext
    kind = WINDOWS_KINDS.get(ext)
    if kind is None:
        return "exec", f"file type {ext or '(none)'} is not run", ext
    if kind == "ps1" and not powershell:
        return kind, "PowerShell scripts are off (custom_scripts_windows_powershell)", ext
    return kind, None, ext


def hash_fd(fd: int, max_bytes: int) -> tuple[str, int] | None:
    """SHA-256 and size of an open file read from offset 0; None when over `max_bytes`."""
    h = hashlib.sha256()
    off = 0
    while True:
        chunk = os.pread(fd, CHUNK, off) if hasattr(os, "pread") else os.read(fd, CHUNK)
        if not chunk:
            return h.hexdigest(), off
        off += len(chunk)
        if off > max_bytes:
            return None
        h.update(chunk)


# --- opening -----------------------------------------------------------------------------------


def open_script(root: Path, rel: str, *, follow: bool) -> tuple[int, list[os.stat_result]]:
    """(descriptor of the file, stats of [scripts dir, folders..., file]) for `run` / `read`
    (POSIX). Refused: `script_missing` (ENOENT), `not_runnable` (a link while links are off,
    not a regular file, not readable)."""
    nofollow = 0 if follow else O_NOFOLLOW
    parts = rel.split("/")
    try:
        dirfd = os.open(root, os.O_RDONLY | O_DIRECTORY | O_CLOEXEC)
    except OSError as e:
        raise Refused("script_missing", f"scripts directory: {errno_name(e)}") from e
    chain = [os.fstat(dirfd)]
    try:
        for part in parts[:-1]:
            try:
                nfd = os.open(part, os.O_RDONLY | O_DIRECTORY | O_CLOEXEC | nofollow, dir_fd=dirfd)
            except OSError as e:
                raise _open_refusal(e, "a folder") from e
            os.close(dirfd)
            dirfd = nfd
            chain.append(os.fstat(dirfd))
        try:
            fd = os.open(parts[-1], os.O_RDONLY | O_CLOEXEC | O_NONBLOCK | nofollow, dir_fd=dirfd)
        except OSError as e:
            raise _open_refusal(e, "the file") from e
    finally:
        os.close(dirfd)
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode):
        os.close(fd)
        raise Refused("not_runnable", "not a regular file")
    chain.append(st)
    if follow:  # the target's real folders, not the link's
        try:
            real = Path(os.readlink(f"/proc/self/fd/{fd}"))
            chain = [os.stat(p) for p in reversed(real.parents)] + [st]
        except OSError:
            pass
    return fd, chain


def _open_refusal(e: OSError, what: str) -> Refused:
    if e.errno == errno.ENOENT:
        return Refused("script_missing", f"{what} does not exist")
    if e.errno in (errno.ELOOP, errno.ENOTDIR) and what == "the file":
        return Refused(
            "not_runnable", "the file is a symbolic link (custom_scripts_follow_symlinks)"
        )
    if e.errno in (errno.ELOOP, errno.ENOTDIR):
        return Refused("not_runnable", "a folder on the path is a symbolic link")
    return Refused("not_runnable", f"{what} cannot be opened ({errno_name(e)})")


# --- list --------------------------------------------------------------------------------------


def _walk(root: Path, max_depth: int, follow: bool) -> list[tuple[str, Path]]:
    """(relative path, absolute path) of every non-hidden, non-directory entry up to
    `max_depth` levels, symlinks included (they are reported); followed folder links are
    entered once (loop-safe)."""
    out: list[tuple[str, Path]] = []
    seen: set[str] = set()

    def walk(d: Path, prefix: str, level: int) -> None:
        try:
            real = os.path.realpath(d)
        except OSError:
            return
        if real in seen:
            return
        seen.add(real)
        try:
            entries = sorted(os.scandir(d), key=lambda e: e.name)
        except OSError:
            return
        for e in entries:
            if e.name.startswith("."):
                continue
            rel = f"{prefix}{e.name}"
            try:
                is_link = e.is_symlink()
                is_dir = e.is_dir(follow_symlinks=follow)
            except OSError:
                is_link, is_dir = False, False
            if is_dir and (not is_link or follow):
                if level < max_depth:
                    walk(Path(e.path), rel + "/", level + 1)
                continue
            out.append((rel, Path(e.path)))

    walk(root, "", 1)
    out.sort(key=lambda t: t[0])
    return out


def _check_entry(root: Path, rel: str, path: Path, req: ListRequest) -> Entry:
    try:
        lst = os.lstat(path)
    except OSError as e:
        return Entry(rel, None, 0, 0.0, "exec", "not_executable", f"cannot stat ({errno_name(e)})")
    kind, unsupported = "exec", None
    if WINDOWS:  # pragma: no cover - Windows
        kind, unsupported, _ = windows_kind(path.name, req.windows_powershell)
    entry = Entry(rel, None, lst.st_size, lst.st_mtime, kind, "ok")
    if len(rel) > PATH_MAX_CHARS:
        entry.path = rel[:PATH_MAX_CHARS]
        entry.state, entry.detail = "unsupported_type", "path longer than 512 characters"
        return entry
    if stat.S_ISLNK(lst.st_mode) and not req.follow_symlinks:
        entry.state, entry.detail = (
            "symlink",
            "symbolic links are not followed (custom_scripts_follow_symlinks)",
        )
        return entry
    try:
        st = os.stat(path)
    except OSError as e:
        entry.state, entry.detail = "symlink", f"link target cannot be read ({errno_name(e)})"
        return entry
    entry.size, entry.mtime = st.st_size, st.st_mtime
    if not stat.S_ISREG(st.st_mode):
        entry.state, entry.detail = "unsupported_type", "not a regular file"
        return entry
    if unsupported:
        entry.state, entry.detail = "unsupported_type", unsupported
    if st.st_size > req.max_file_bytes:
        entry.state = "too_large"
        entry.detail = f"larger than {req.max_file_bytes} bytes (custom_scripts_max_file_mb)"
        return entry
    flags = (
        os.O_RDONLY | O_CLOEXEC | O_BINARY | O_NONBLOCK | (0 if req.follow_symlinks else O_NOFOLLOW)
    )
    try:
        fd = os.open(path, flags)
    except OSError as e:
        if entry.state == "ok":
            entry.state = "not_executable"
            entry.detail = f"not readable by the runner ({errno_name(e)})"
        return entry
    try:
        hashed = hash_fd(fd, req.max_file_bytes)
    finally:
        os.close(fd)
    if hashed is None:
        entry.state = "too_large"
        entry.detail = f"larger than {req.max_file_bytes} bytes (custom_scripts_max_file_mb)"
        return entry
    entry.sha256, entry.size = hashed
    if entry.state != "ok":
        return entry
    if req.require_admin_owned:
        owner = _owner_state(root, rel, path, req.follow_symlinks)
        if owner:
            entry.state, entry.detail = owner
            return entry
    if not WINDOWS and not st.st_mode & 0o111:
        entry.state, entry.detail = "not_executable", "no execute permission bit"
    return entry


def _owner_state(root: Path, rel: str, path: Path, follow: bool) -> tuple[str, str] | None:
    if WINDOWS:  # pragma: no cover - Windows
        dirs = [str(root)]
        for part in rel.split("/")[:-1]:
            dirs.append(os.path.join(dirs[-1], part))
        return windows_owner_state([*dirs, str(path)])
    if follow and os.path.islink(path):
        real = Path(os.path.realpath(path))
        chain = [os.stat(p) for p in reversed(real.parents)] + [os.stat(real)]
        return posix_owner_state(chain)
    chain = [os.stat(root)]
    cur = root
    for part in rel.split("/")[:-1]:
        cur = cur / part
        chain.append(os.stat(cur))
    chain.append(os.stat(path))
    return posix_owner_state(chain)


def list_scripts(root: Path, req: ListRequest) -> dict[str, Any]:
    """The `list` response (IT.13.3)."""
    if not root.is_dir():
        return {"files": [], "more": 0, "error": "scripts_dir_missing"}
    found = _walk(root, req.max_depth, req.follow_symlinks)
    shown = found[: req.max_files]
    files = [_check_entry(root, rel, path, req).to_dict() for rel, path in shown]
    return {"files": files, "more": len(found) - len(shown)}


# --- read --------------------------------------------------------------------------------------


def read_script(root: Path, req: ReadRequest) -> dict[str, Any]:
    """The `read` response (owner item 51: only sent while `custom_scripts_show_content` is ON):
    `{text, truncated, binary}`, or a refusal. The hash is checked over the whole file first."""
    try:
        fd, chain = open_script(root, req.path, follow=req.follow_symlinks)
    except Refused as r:
        return r.response()
    try:
        if req.require_admin_owned:
            owner = posix_owner_state(chain)
            if owner:
                return refused("not_runnable", owner[1])
        h = hashlib.sha256()
        off = 0
        head = b""
        while True:
            chunk = os.pread(fd, CHUNK, off)
            if not chunk:
                break
            if len(head) <= req.max_bytes:
                head += chunk[: req.max_bytes + 1 - len(head)]
            h.update(chunk)
            off += len(chunk)
        if h.hexdigest() != req.sha256:
            return refused("script_changed", "the file's hash is not the approved one")
    finally:
        os.close(fd)
    truncated = len(head) > req.max_bytes
    head = head[: req.max_bytes]
    if b"\x00" in head:
        return {"text": None, "truncated": truncated, "binary": True}
    try:
        text = head.decode("utf-8")
    except UnicodeDecodeError as e:
        if truncated and e.start >= len(head) - 3:  # a character cut at the limit
            text = head[: e.start].decode("utf-8", errors="strict")
        else:
            return {"text": None, "truncated": truncated, "binary": True}
    return {"text": text, "truncated": truncated, "binary": False}
