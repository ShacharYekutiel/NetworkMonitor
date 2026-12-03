"""[ops] Export files under ``${NETMON_DATA_DIR}/exports`` (data-model § [ops] Export files).

- The directory is ``0700`` and every file ``0600`` (created with ``os.open(..., 0o600)`` like
  ``secret.key``): the database container mounts the data volume read-only with group read, so
  it must not be able to read exports. Windows: the data directory's ACL (installer).
- Names are ``<operation id>.<ext>``, written as ``<id>.<ext>.part`` and renamed when complete;
  the path always comes from the row and is resolved and checked to stay inside the directory.
- Disk protection: `check_space` at start and, while writing, every `CHECK_EVERY` bytes (the
  file's own size counts against the remaining quota). A breach raises `ExportSpaceError`; the
  writer deletes its ``.part``.
- Never ``/tmp`` / ``tempfile`` (Docker: a 64 MB tmpfs).
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import shutil
from collections.abc import Iterable
from pathlib import Path
from typing import Any, BinaryIO

log = logging.getLogger("netmon.operations")

CHECK_EVERY = 16 * 1024 * 1024  # bytes written between two disk checks
MB = 1024 * 1024
_NAME = re.compile(r"^[0-9]{1,19}\.[a-z0-9]{1,8}$")


class ExportSpaceError(Exception):
    """An export limit is reached (`409 export_space` at start, `export_space` while writing)."""

    def __init__(self, limit: str, used_mb: int, free_mb: int, limit_mb: int) -> None:
        self.limit = limit  # "max_total_mb" | "min_free_mb"
        self.used_mb = used_mb
        self.free_mb = free_mb
        self.limit_mb = limit_mb
        if limit == "max_total_mb":
            msg = f"The export files would pass the limit of {limit_mb} MB (exports_max_total_mb)"
        else:
            msg = f"Less than {limit_mb} MB free disk space (exports_min_free_mb)"
        super().__init__(msg)

    def details(self) -> list[dict[str, Any]]:
        return [
            {
                "limit": self.limit,
                "used_mb": self.used_mb,
                "free_mb": self.free_mb,
                "limit_mb": self.limit_mb,
            }
        ]


class ExportStore:
    def __init__(self, data_dir: Path | str) -> None:
        self.root = Path(data_dir) / "exports"
        self.max_total_mb = 5120
        self.min_free_mb = 1024

    def configure(self, max_total_mb: int, min_free_mb: int) -> None:
        self.max_total_mb = int(max_total_mb)
        self.min_free_mb = int(min_free_mb)

    # ------------------------------------------------------------ directory
    def ensure(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):  # Windows: the data directory's ACL
            os.chmod(self.root, 0o700)

    def name_for(self, op_id: int, ext: str) -> str:
        return f"{int(op_id)}.{ext}"

    def path(self, rel: str) -> Path:
        """The absolute path of a stored relative name; refuses anything outside the root."""
        if not _NAME.match(rel or ""):
            raise ValueError("invalid export file name")
        root = self.root.resolve()
        p = (root / rel).resolve()
        if p.parent != root:
            raise ValueError("export file outside the exports directory")
        return p

    # ------------------------------------------------------------ space
    def used_bytes(self) -> int:
        total = 0
        try:
            with os.scandir(self.root) as it:
                for e in it:
                    with contextlib.suppress(OSError):
                        if e.is_file(follow_symlinks=False):
                            total += e.stat(follow_symlinks=False).st_size
        except FileNotFoundError:
            return 0
        return total

    def free_bytes(self) -> int:
        target = self.root if self.root.exists() else self.root.parent
        try:
            return int(shutil.disk_usage(target).free)
        except OSError:
            return 0

    def usage(self) -> dict[str, int]:
        return {
            "used_mb": self.used_bytes() // MB,
            "free_mb": self.free_bytes() // MB,
            "max_total_mb": self.max_total_mb,
            "min_free_mb": self.min_free_mb,
        }

    def check_space(self, extra_bytes: int = 0) -> None:
        """Raise `ExportSpaceError` when the files (plus `extra_bytes` not yet on disk) pass
        `exports_max_total_mb`, or the volume has less than `exports_min_free_mb` free."""
        used = self.used_bytes() + max(0, extra_bytes)
        free = self.free_bytes()
        if used >= self.max_total_mb * MB:
            raise ExportSpaceError("max_total_mb", used // MB, free // MB, self.max_total_mb)
        if self.min_free_mb > 0 and free < self.min_free_mb * MB:
            raise ExportSpaceError("min_free_mb", used // MB, free // MB, self.min_free_mb)

    # ------------------------------------------------------------ writing
    def writer(self, op_id: int, ext: str) -> ExportWriter:
        self.ensure()
        return ExportWriter(self, self.name_for(op_id, ext))

    # ------------------------------------------------------------ cleanup
    def delete(self, rel: str | None) -> bool:
        if not rel:
            return False
        try:
            p = self.path(rel)
        except ValueError:
            return False
        removed = False
        for q in (p, p.with_name(p.name + ".part")):
            with contextlib.suppress(FileNotFoundError):
                q.unlink()
                removed = True
        return removed

    def sweep(self, keep: Iterable[str], *, parts: bool, newer_than: float | None = None) -> int:
        """Delete every file not named in `keep` (relative names of `ready` / `building` rows);
        with `parts`, every ``.part`` too (startup: nothing is building yet). Files modified at
        or after `newer_than` (epoch seconds) are kept: they may belong to an export that started
        after `keep` was read. Returns the number deleted."""
        keep_set = set(keep)
        n = 0
        try:
            entries = list(os.scandir(self.root))
        except FileNotFoundError:
            return 0
        for e in entries:
            name = e.name
            if name.endswith(".part"):
                if not parts and name[: -len(".part")] in keep_set:
                    continue
            elif name in keep_set:
                continue
            with contextlib.suppress(OSError):
                if e.is_dir(follow_symlinks=False):
                    continue
                if newer_than is not None and e.stat(follow_symlinks=False).st_mtime >= newer_than:
                    continue  # written after the kept names were read: a starting export
                os.unlink(e.path)
                n += 1
        return n


class ExportWriter:
    """A ``.part`` file opened ``0600``; `write` checks the disk limits every `CHECK_EVERY`
    bytes; `commit` renames it to the final name; `abort` (or leaving the ``with`` block with
    an exception) deletes it. Writes are blocking file I/O: call them through
    ``asyncio.to_thread`` for large chunks."""

    def __init__(self, store: ExportStore, rel: str) -> None:
        self.store = store
        self.rel = rel
        self.final = store.path(rel)
        self.part = self.final.with_name(self.final.name + ".part")
        self.size = 0
        self._since_check = 0
        self._f: BinaryIO | None = None
        self.committed = False

    def open(self) -> BinaryIO:
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0)
        fd = os.open(self.part, flags, 0o600)
        self._f = os.fdopen(fd, "wb")
        return self._f

    @property
    def file(self) -> BinaryIO:
        if self._f is None:
            self.open()
        assert self._f is not None
        return self._f

    def count(self, n: int) -> None:
        """Account `n` bytes written to `file` by someone else (a ZIP writer on the file)."""
        self.size += n
        self._since_check += n
        if self._since_check >= CHECK_EVERY:
            self._since_check = 0
            self.check()

    def sync(self) -> None:
        """Account what another writer (a ZIP / XLSX writer on `file`) wrote since the last
        call, and check the limits every `CHECK_EVERY` bytes."""
        pos = self.file.tell()
        if pos > self.size:
            self.count(pos - self.size)

    def write(self, data: bytes) -> None:
        self.file.write(data)
        self.count(len(data))

    def check(self) -> None:
        # the .part is already in used_bytes(): only the limits themselves are checked
        self.store.check_space()

    def commit(self) -> int:
        if self._f is not None:
            self._f.flush()
            with contextlib.suppress(OSError):
                os.fsync(self._f.fileno())
            self._f.close()
            self._f = None
        size = self.part.stat().st_size
        os.replace(self.part, self.final)
        self.committed = True
        self.size = size
        return size

    def abort(self) -> None:
        if self._f is not None:
            with contextlib.suppress(OSError):
                self._f.close()
            self._f = None
        with contextlib.suppress(FileNotFoundError, OSError):
            self.part.unlink()

    def __enter__(self) -> ExportWriter:
        self.open()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if not self.committed:
            self.abort()
