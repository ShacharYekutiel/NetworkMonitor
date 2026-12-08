"""[infra-S8] S8-02: listing and reading the scripts directory (netmon.scriptrunner.listing;
architecture § IT.13.3 `list` / `read`, IT.13.4). Never writes; content is never part of `list`.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

from netmon.scriptrunner.listing import (
    list_scripts,
    posix_owner_state,
    read_script,
    windows_kind,
)
from netmon.scriptrunner.protocol import ListRequest, ReadRequest
from tests.conftest_scriptrunner import FIXTURES, IS_ROOT, needs_linux, scripts_tree, write_exec

pytestmark = needs_linux


def req(**over: object) -> ListRequest:
    base = {
        "max_files": 1000,
        "max_depth": 4,
        "max_file_bytes": 64 << 20,
        "follow_symlinks": False,
        "require_admin_owned": IS_ROOT,
        "windows_powershell": False,
    }
    base.update(over)
    return ListRequest(**base)  # type: ignore[arg-type]


def by_path(resp: dict) -> dict[str, dict]:
    return {f["path"]: f for f in resp["files"]}


def test_listing_of_the_s8_q0_tree(tmp_path: Path) -> None:
    root = scripts_tree(tmp_path)
    resp = list_scripts(root, req())
    files = by_path(resp)
    assert sorted(files) == sorted(p.name for p in FIXTURES.iterdir() if p.is_file())
    assert [f["path"] for f in resp["files"]] == sorted(files)  # sorted by path
    assert resp["more"] == 0
    for name, f in files.items():
        assert f["state"] == "ok", (name, f)
        assert f["kind"] == "exec"
        assert f["sha256"] == hashlib.sha256((root / name).read_bytes()).hexdigest()
        assert f["size"] == (root / name).stat().st_size
        assert set(f) == {
            "path",
            "sha256",
            "size",
            "mtime",
            "kind",
            "state",
            "detail",
        }  # no content


def test_states(tmp_path: Path) -> None:
    root = scripts_tree(tmp_path, names=["nagios_ok.sh"])
    outside = write_exec(tmp_path / "outside.sh", "#!/bin/sh\necho x\n")
    write_exec(root / "noexec.sh", "#!/bin/sh\n", mode=0o644)
    write_exec(root / "big.sh", "#!/bin/sh\n" + "#" * 5000)
    (root / "link.sh").symlink_to(outside)
    (root / "dangling.sh").symlink_to(tmp_path / "nope")
    os.mkfifo(root / "fifo")
    write_exec(root / ".hidden.sh", "#!/bin/sh\n")
    (root / ".hiddendir").mkdir()
    write_exec(root / ".hiddendir" / "x.sh", "#!/bin/sh\n")
    files = by_path(list_scripts(root, req(max_file_bytes=1024, require_admin_owned=False)))
    assert files["nagios_ok.sh"]["state"] == "ok"
    assert files["noexec.sh"]["state"] == "not_executable"
    assert files["big.sh"]["state"] == "too_large" and files["big.sh"]["sha256"] is None
    assert "custom_scripts_max_file_mb" in files["big.sh"]["detail"]
    assert files["link.sh"]["state"] == "symlink" and files["link.sh"]["sha256"] is None
    assert "custom_scripts_follow_symlinks" in files["link.sh"]["detail"]
    assert files["dangling.sh"]["state"] == "symlink"
    assert files["fifo"]["state"] == "unsupported_type" and files["fifo"]["sha256"] is None
    assert not any(p.startswith(".") or "/." in p for p in files)


def test_followed_symlink_is_checked_and_hashed_as_its_target(tmp_path: Path) -> None:
    root = scripts_tree(tmp_path, names=[])
    outside = write_exec(tmp_path / "t" / "outside.sh", "#!/bin/sh\necho x\n")
    (root / "link.sh").symlink_to(outside)
    f = by_path(list_scripts(root, req(follow_symlinks=True, require_admin_owned=False)))["link.sh"]
    assert f["state"] == "ok" and f["sha256"] == hashlib.sha256(outside.read_bytes()).hexdigest()


@pytest.mark.skipif(not IS_ROOT, reason="needs root to own the files as root and as another UID")
def test_owner_and_mode_checks(tmp_path: Path) -> None:
    root = scripts_tree(tmp_path, names=["nagios_ok.sh", "nagios_warn.sh", "nagios_crit.sh"])
    os.chown(root / "nagios_warn.sh", 4321, 0)
    (root / "nagios_crit.sh").chmod(0o757)
    sub = root / "sub"
    sub.mkdir()
    sub.chmod(0o777)
    write_exec(sub / "inner.sh", "#!/bin/sh\n")
    files = by_path(list_scripts(root, req(require_admin_owned=True)))
    assert files["nagios_ok.sh"]["state"] == "ok"
    assert files["nagios_warn.sh"]["state"] == "not_admin_owned"
    assert "UID 4321" in files["nagios_warn.sh"]["detail"]
    assert files["nagios_crit.sh"]["state"] == "writable_by_others"
    assert files["sub/inner.sh"]["state"] == "writable_by_others"
    assert "folder" in files["sub/inner.sh"]["detail"]
    off = by_path(list_scripts(root, req(require_admin_owned=False)))
    assert {f["state"] for f in off.values()} == {"ok"}


def test_owner_state_unit() -> None:
    class St:
        def __init__(self, uid: int, mode: int) -> None:
            self.st_uid, self.st_mode = uid, mode

    assert posix_owner_state([St(0, 0o40755), St(0, 0o100755)]) is None  # type: ignore[list-item]
    assert posix_owner_state([St(0, 0o40775), St(0, 0o100755)])[0] == "writable_by_others"  # type: ignore[index,list-item]
    assert posix_owner_state([St(0, 0o40755), St(5, 0o100755)])[0] == "not_admin_owned"  # type: ignore[index,list-item]


def test_depth_and_cap(tmp_path: Path) -> None:
    root = scripts_tree(tmp_path, names=[])
    for rel in ("a.sh", "d1/b.sh", "d1/d2/c.sh", "d1/d2/d3/d.sh", "d1/d2/d3/d4/e.sh"):
        write_exec(root / rel, "#!/bin/sh\n")
    for d in root.rglob("*"):
        if d.is_dir():
            d.chmod(0o755)
    paths = lambda r: [f["path"] for f in r["files"]]  # noqa: E731
    assert paths(list_scripts(root, req(max_depth=1))) == ["a.sh"]
    assert paths(list_scripts(root, req(max_depth=2))) == ["a.sh", "d1/b.sh"]
    assert len(list_scripts(root, req(max_depth=4))["files"]) == 4
    capped = list_scripts(root, req(max_depth=16, max_files=2))
    assert paths(capped) == ["a.sh", "d1/b.sh"] and capped["more"] == 3


def test_sorted_by_full_path(tmp_path: Path) -> None:
    root = scripts_tree(tmp_path, names=[])
    for rel in ("a/z.sh", "a.sh", "a-b.sh", "b.sh"):
        write_exec(root / rel, "#!/bin/sh\n")
    (root / "a").chmod(0o755)
    assert [f["path"] for f in list_scripts(root, req())["files"]] == sorted(
        ["a/z.sh", "a.sh", "a-b.sh", "b.sh"]
    )


def test_missing_scripts_dir(tmp_path: Path) -> None:
    assert list_scripts(tmp_path / "nope", req()) == {
        "files": [],
        "more": 0,
        "error": "scripts_dir_missing",
    }


def test_listing_never_writes(tmp_path: Path) -> None:
    root = scripts_tree(tmp_path)
    before = {p: (p.stat().st_mtime_ns, p.stat().st_size) for p in root.rglob("*")}
    list_scripts(root, req())
    assert {p: (p.stat().st_mtime_ns, p.stat().st_size) for p in root.rglob("*")} == before


@pytest.mark.parametrize(
    ("name", "ps", "kind", "unsupported"),
    [
        ("tool.exe", False, "exec", False),
        ("check.py", False, "py", False),
        ("check.ps1", False, "ps1", True),
        ("check.ps1", True, "ps1", False),
        ("run.bat", True, "exec", True),
        ("run.CMD", True, "exec", True),
        ("script.sh", True, "exec", True),
        ("noext", True, "exec", True),
    ],
)
def test_windows_extension_map(name: str, ps: bool, kind: str, unsupported: bool) -> None:
    k, why, _ = windows_kind(name, ps)
    assert k == kind and (why is not None) == unsupported
    if name.lower().endswith((".bat", ".cmd")):
        assert "never" in why  # type: ignore[operator]


# --- read (owner item 51) ----------------------------------------------------------------------


def test_read(tmp_path: Path) -> None:
    root = scripts_tree(tmp_path, names=["nagios_ok.sh", "binary.py"])
    text = (root / "nagios_ok.sh").read_text()
    sha = hashlib.sha256(text.encode()).hexdigest()

    def rr(**kw: object) -> ReadRequest:
        base = {"path": "nagios_ok.sh", "sha256": sha, "max_bytes": 1 << 20}
        return ReadRequest(**{**base, "require_admin_owned": IS_ROOT, **kw})  # type: ignore[arg-type]

    assert read_script(root, rr()) == {"text": text, "truncated": False, "binary": False}
    assert read_script(root, rr(max_bytes=10)) == {
        "text": text[:10],
        "truncated": True,
        "binary": False,
    }
    assert read_script(root, rr(sha256="0" * 64))["reason"] == "script_changed"
    assert read_script(root, rr(path="missing.sh"))["reason"] == "script_missing"
    write_exec(root / "bin.dat", b"\x7fELF\x00\x01\x02")
    bsha = hashlib.sha256(b"\x7fELF\x00\x01\x02").hexdigest()
    assert read_script(root, rr(path="bin.dat", sha256=bsha))["binary"] is True
    utf = "#!/bin/sh\n# שלום\n"
    write_exec(root / "he.sh", utf)
    usha = hashlib.sha256(utf.encode()).hexdigest()
    cut = read_script(
        root, rr(path="he.sh", sha256=usha, max_bytes=len("#!/bin/sh\n# ש".encode()) - 1)
    )
    assert cut["binary"] is False and cut["truncated"] and cut["text"] == "#!/bin/sh\n# "
