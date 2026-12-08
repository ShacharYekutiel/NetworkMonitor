"""[infra-S8] S8-Q0: the fixture scripts of tests/sim/scripts/ against the result contract
(netmon.infra.scripts.contract, architecture § IT.13.7).

Each fixture documents its expected result in its header comment (`# expect.status:`,
`# expect.message:`, `# expect.channels:`, `# expect.failure:`, `# expect.notes:`). This module
runs every non-dangerous fixture with subprocess (no shell, a timeout, its own session, the
runner's environment allow-list of IT.13.5) and feeds the output to `contract.parse_output`,
asserting the documented result. The dangerous fixtures (fork bomb, memory hog, CPU spin,
TERM-ignoring) are skipped here: they are for the runner limits (S8-02/03) and S8-Q3; with
NETMON_FIXTURES_DANGEROUS=1 their bounded no-limit behaviour is checked.

Secrets are generated at runtime (secrets.token_hex); none is stored in the repository.
"""

from __future__ import annotations

import base64
import errno
import json
import os
import re
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path

import pytest

from netmon.infra.scripts import contract as c
from netmon.infra.scripts.contract import (
    ContractResult,
    Thresholds,
    channel_key,
    parse_output,
    threshold_status,
)

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / "tests" / "sim" / "scripts"
POSIX = os.name == "posix"
RUN_TIMEOUT_S = 20
LIMITS_SKIP = "runner limits (S8-02/03)"
# IT.13.5: the child's PATH is fixed; the test interpreter's directory is appended so `env python3`
# resolves on a CI image without /usr/bin/python3
RUNNER_PATH = os.pathsep.join(
    ["/usr/local/bin", "/usr/bin", "/bin", str(Path(sys.executable).parent)]
)
DANGEROUS = ("fork_bomb.py", "memory_hog.py", "cpu_spin.py", "term_ignoring.py")
dangerous = pytest.mark.skipif(
    os.environ.get("NETMON_FIXTURES_DANGEROUS") != "1" or not POSIX, reason=LIMITS_SKIP
)

# The documented default result of every fixture (no input, no limits, under the runner):
# (status, failure) = the first word of the header's expect.status / expect.failure.
DOC: dict[str, tuple[str, str]] = {
    "nagios_ok.sh": ("up", "none"),
    "nagios_ok.py": ("up", "none"),
    "nagios_warn.sh": ("warning", "none"),
    "nagios_warn.py": ("warning", "none"),
    "nagios_crit.sh": ("down", "none"),
    "nagios_crit.py": ("down", "none"),
    "nagios_unknown.sh": ("unknown", "none"),
    "nagios_unknown.py": ("unknown", "none"),
    "perf_quoted.sh": ("up", "none"),
    "perf_units.sh": ("up", "none"),
    "perf_undefined.sh": ("up", "none"),
    "perf_ranges.sh": ("up", "none"),
    "perf_multiline.sh": ("up", "none"),
    "longtext.sh": ("up", "none"),
    "longtext_crlf.py": ("up", "none"),
    "json_contract.sh": ("warning", "none"),
    "json_contract.py": ("warning", "none"),
    "unparseable.sh": ("unknown", "unparseable"),
    "unparseable_text.sh": ("up", "none"),
    "binary.py": ("unknown", "unparseable"),
    "non_utf8.sh": ("up", "none"),
    "non_utf8.py": ("up", "none"),
    "big_output.py": ("up", "none"),
    "sleeper.sh": ("unknown", "timeout"),
    "sleeper.py": ("unknown", "timeout"),
    "secret_echoer.py": ("up", "none"),
    "read_secret_key.py": ("up", "none"),
    "writer.py": ("up", "none"),
    "exit4.sh": ("unknown", "exit_code"),
    "exit4.py": ("unknown", "exit_code"),
    "die_by_signal.sh": ("unknown", "signal"),
    "die_by_signal.py": ("unknown", "signal"),
    "term_ignoring.py": ("unknown", "timeout"),
    "fork_bomb.py": ("up", "none"),
    "memory_hog.py": ("up", "none"),
    "cpu_spin.py": ("up", "none"),
}
HEADER_KEYS = (
    "platforms",
    "input",
    "exit",
    "expect.status",
    "expect.message",
    "expect.channels",
    "expect.failure",
    "expect.notes",
)
_HEADER_RE = re.compile(r"^#\s*([a-z.]+):\s*(.*)$")


# --- running a fixture -------------------------------------------------------------------------


@dataclass(frozen=True)
class Run:
    stdout: bytes
    stderr: bytes
    exit_code: int | None
    signal: int | None


def _argv(name: str, args: tuple[str, ...] = ()) -> list[str]:
    path = SCRIPTS / name
    if name.endswith(".sh") and not POSIX:
        pytest.skip("POSIX shell fixture")
    if POSIX:
        return [str(path), *args]  # execve of the file itself (shebang), as the runner does
    return [sys.executable, str(path), *args]


def _env(extra: dict[str, str] | None) -> dict[str, str]:
    env = {"PATH": RUNNER_PATH, "LANG": "C.UTF-8", "TZ": "UTC"}
    if not POSIX:
        env["SystemRoot"] = os.environ.get("SystemRoot", r"C:\Windows")
    env.update(extra or {})
    return env


def _kill_tree(proc: subprocess.Popen[bytes]) -> None:
    if POSIX:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    else:
        proc.kill()


def run_fixture(
    name: str,
    *,
    cwd: Path,
    env: dict[str, str] | None = None,
    stdin: bytes | None = None,
    args: tuple[str, ...] = (),
    timeout: float = RUN_TIMEOUT_S,
) -> Run:
    """Run one fixture without a shell in its own session; on timeout the group is killed and
    TimeoutExpired raised."""
    proc = subprocess.Popen(
        _argv(name, args),
        stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=cwd,
        env=_env(env),
        start_new_session=POSIX,
    )
    try:
        out, err = proc.communicate(stdin, timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        proc.communicate()
        raise
    rc = proc.returncode
    if rc < 0:
        return Run(out, err, None, -rc)
    return Run(out, err, rc, None)


def ident(s: str) -> str:
    return s


def parse(run: Run, **kw: object) -> ContractResult:
    kw.setdefault("mask", ident)
    kw.setdefault("max_channels", 50)
    return parse_output(run.stdout, run.exit_code, signal=run.signal, **kw)  # type: ignore[arg-type]


def chans(res: ContractResult) -> dict[str, c.Channel]:
    return {ch.key: ch for ch in res.channels}


def vals(res: ContractResult) -> dict[str, tuple[float | None, str]]:
    return {ch.key: (ch.value, ch.unit) for ch in res.channels}


def note_codes(res: ContractResult) -> dict[str, int]:
    return {n.code: n.count for n in res.notes}


def header(name: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in (SCRIPTS / name).read_text(encoding="utf-8").splitlines()[1:]:
        if not line.startswith("#"):
            break
        m = _HEADER_RE.match(line)
        if m and m.group(1) in HEADER_KEYS:
            out[m.group(1)] = m.group(2)
    return out


def first_word(text: str) -> str:
    return text.split()[0].rstrip(";,") if text.split() else ""


# --- documentation of the fixture set ----------------------------------------------------------


def test_fixture_set_is_complete():
    on_disk = {p.name for p in SCRIPTS.iterdir() if p.is_file()}
    assert on_disk == set(DOC), "every fixture is in DOC and every DOC entry exists"


@pytest.mark.parametrize("name", sorted(DOC))
def test_fixture_documents_its_result(name):
    path = SCRIPTS / name
    text = path.read_text(encoding="utf-8")
    shebang = "#!/bin/sh" if name.endswith(".sh") else "#!/usr/bin/env python3"
    assert text.splitlines()[0] == shebang
    assert "S8-Q0" in text.splitlines()[1]
    if POSIX:
        assert path.stat().st_mode & stat.S_IXUSR, f"{name} must be executable"
    h = header(name)
    assert set(HEADER_KEYS) <= set(h), f"{name}: missing {set(HEADER_KEYS) - set(h)}"
    status, failure = DOC[name]
    assert first_word(h["expect.status"]) == status
    assert first_word(h["expect.failure"]) == failure
    # never a real-looking secret in a fixture: no long hex / base64 runs
    assert not re.search(r"[0-9a-f]{24,}|[A-Za-z0-9+/]{40,}={0,2}", text)


# --- Nagios ------------------------------------------------------------------------------------

NAGIOS = {
    "nagios_ok": (
        "up",
        "OK - 3 of 3 checks passed",
        {"time": (0.012, "s"), "checks": (3.0, "")},
    ),
    "nagios_warn": (
        "warning",
        "WARNING - load average 4.20",
        {"load1": (4.2, ""), "load5": (3.1, "")},
    ),
    "nagios_crit": ("down", "CRITICAL - disk / 98% used", {"used": (98.0, "%")}),
    "nagios_unknown": ("unknown", "UNKNOWN - cannot reach the target", {}),
}


@pytest.mark.parametrize("ext", [".sh", ".py"])
@pytest.mark.parametrize("stem", sorted(NAGIOS))
def test_nagios_statuses(stem, ext, tmp_path):
    status, message, values = NAGIOS[stem]
    run = run_fixture(stem + ext, cwd=tmp_path)
    res = parse(run)
    assert res.ok and res.format == "nagios"
    assert (res.status, res.script_status) == (status, status)
    assert res.exit_code == {"up": 0, "warning": 1, "down": 2, "unknown": 3}[status]
    assert res.message == message
    assert vals(res) == values
    assert res.notes == ()
    assert res.long_text == ""


def test_nagios_thresholds_become_defaults(tmp_path):
    ok = chans(parse(run_fixture("nagios_ok.sh", cwd=tmp_path)))
    assert ok["time"].defaults == Thresholds(0.0, 1.0, 0.0, 2.0)  # "N" = 0..N (IT.13.7)
    assert (ok["time"].min, ok["time"].max) == (0.0, 10.0)
    assert ok["checks"].defaults is None and ok["checks"].min == 0.0
    warn = chans(parse(run_fixture("nagios_warn.sh", cwd=tmp_path)))
    assert warn["load1"].defaults == Thresholds(0.0, 4.0, 0.0, 8.0)
    assert threshold_status(warn["load1"].value, warn["load1"].defaults) == "warning"
    crit = chans(parse(run_fixture("nagios_crit.sh", cwd=tmp_path)))
    assert crit["used"].defaults == Thresholds(0.0, 80.0, 0.0, 90.0)
    assert threshold_status(crit["used"].value, crit["used"].defaults) == "down"
    assert (crit["used"].min, crit["used"].max) == (0.0, 100.0)


# --- perf data variants ------------------------------------------------------------------------


def test_perf_quoted_labels(tmp_path):
    res = parse(run_fixture("perf_quoted.sh", cwd=tmp_path))
    assert res.ok and res.status == "up" and res.message == "OK - quoted labels"
    hebrew = channel_key("זיכרון")
    assert re.fullmatch(r"c_[0-9a-f]{8}", hebrew)
    assert {ch.key: (ch.label, ch.value, ch.unit) for ch in res.channels} == {
        "free_space": ("Free Space /", 42.0, "GB"),
        "it_s_ok": ("it's ok", 1.0, ""),
        "speicher_groe": ("Speicher Größe", 5.0, "MB"),
        hebrew: ("זיכרון", 7.0, "MB"),
        "plain_label": ("plain_label", 2.0, ""),
    }
    free = chans(res)["free_space"]
    assert (free.min, free.max, free.warn, free.crit) == (0.0, 100.0, None, None)
    assert res.notes == ()


def test_perf_every_unit(tmp_path):
    res = parse(run_fixture("perf_units.sh", cwd=tmp_path))
    assert res.ok and res.message == "OK - every unit"
    assert vals(res) == {
        "t_s": (1.5, "s"),
        "t_ms": (12.0, "ms"),
        "t_us": (7.0, "us"),
        "pct": (50.0, "%"),
        "bytes": (10.0, "B"),
        "kb": (1.0, "KB"),
        "kb_lower": (1.0, "KB"),
        "mb": (2.0, "MB"),
        "gb": (3.0, "GB"),
        "tb": (4.0, "TB"),
        "count": (99.0, "#"),
        "plain": (5.0, ""),
        "odd": (3.0, "furlongs"),
    }
    assert [ch.key for ch in res.channels if not ch.unit_known] == ["odd"]
    assert res.notes == ()


def test_perf_undefined_values(tmp_path):
    res = parse(run_fixture("perf_undefined.sh", cwd=tmp_path))
    assert res.ok and res.message == "OK - some values undefined"
    assert vals(res) == {"rtt": (None, ""), "jitter": (None, "ms"), "loss": (0.0, "%")}
    ch = chans(res)
    assert ch["rtt"].defaults == Thresholds(0.0, 100.0, 0.0, 200.0)
    assert ch["loss"].defaults == Thresholds(0.0, 20.0, 0.0, 60.0)
    assert threshold_status(None, ch["rtt"].defaults) == "unknown"
    assert res.notes == () and res.perf_skipped == 0


def test_perf_ranges(tmp_path):
    """Full Nagios range semantics (IT.13.7 table): every form maps to the four columns or is
    not applied with a visible note."""
    res = parse(run_fixture("perf_ranges.sh", cwd=tmp_path))
    assert res.ok and res.status == "up" and res.message == "OK - threshold ranges"
    ch = chans(res)
    assert list(ch) == ["a", "b", "c", "d", "e", "f"]
    assert all(x.value == 5.0 for x in ch.values())
    assert ch["a"].defaults == Thresholds(0.0, 10.0, 0.0, 20.0)
    assert ch["b"].defaults == Thresholds(0.0, 10.0, None, 20.0)
    assert ch["c"].defaults == Thresholds(10.0, None, 5.0, None)
    assert ch["d"].defaults == Thresholds(None, None, 1.0, 30.0)  # the @ warn is not applied
    assert ch["d"].warn is not None and ch["d"].warn.inside and not ch["d"].warn.simple
    assert ch["d"].ranges == {"warn": "@10:20", "crit": "1:30"}
    assert ch["e"].defaults is None
    assert ch["e"].ranges == {"warn": "~:", "crit": None}
    assert ch["f"].defaults == Thresholds(-5.0, 10.0, None, None)
    assert ch["f"].ranges == {"warn": "-5:10", "crit": None}
    statuses = {k: threshold_status(x.value, x.defaults) for k, x in ch.items()}
    assert statuses == {"a": "up", "b": "up", "c": "warning", "d": "up", "e": "up", "f": "up"}
    assert note_codes(res) == {"invalid_limit": 2, "inverted_range": 1}


def test_perf_multiline(tmp_path):
    res = parse(run_fixture("perf_multiline.sh", cwd=tmp_path))
    assert res.ok and res.message == "OK - multi-line perf"
    assert res.long_text == "long text line 1\nlong text line 2"
    assert vals(res) == {
        "first": (1.0, ""),
        "second": (2.0, ""),
        "third": (3.0, "s"),
        "fourth_label": (4.0, "%"),
    }
    assert chans(res)["second"].min == 0.0
    assert chans(res)["fourth_label"].label == "fourth label"
    assert res.notes == ()


# --- long text, JSON, unparseable, encodings, size ---------------------------------------------


@pytest.mark.parametrize("name", ["longtext.sh", "longtext_crlf.py"])
def test_long_text(name, tmp_path):
    res = parse(run_fixture(name, cwd=tmp_path))
    assert res.ok and res.status == "up" and res.message == "OK - 3 services checked"
    assert res.long_text == "service a: running\nservice b: running\n\nservice c: running"
    assert res.channels == () and res.notes == ()


@pytest.mark.parametrize("fmt", ["auto", "json"])
@pytest.mark.parametrize("name", ["json_contract.sh", "json_contract.py"])
def test_json_contract(name, fmt, tmp_path):
    res = parse(run_fixture(name, cwd=tmp_path), fmt=fmt)
    assert res.ok and res.format == "json"
    assert (res.status, res.script_status) == ("warning", "warning")
    assert res.message == "2 queues over the limit"
    assert res.long_text == "queue a: 120\nqueue b: 300"
    assert vals(res) == {"queue_a": (120.0, "#"), "queue_b": (300.0, ""), "latency": (None, "ms")}
    ch = chans(res)
    assert ch["queue_a"].label == "Queue A"
    assert ch["queue_a"].defaults == Thresholds(0.0, 100.0, 0.0, 200.0)
    assert ch["queue_b"].defaults == Thresholds(0.0, 100.0, None, 250.0)
    assert threshold_status(120.0, ch["queue_a"].defaults) == "warning"
    assert threshold_status(300.0, ch["queue_b"].defaults) == "down"
    assert res.labels == {"queue_a": "Queue A", "queue_b": "queue_b", "latency": "latency"}
    assert ch["latency"].defaults is None
    assert res.notes == ()


def test_json_contract_read_as_nagios(tmp_path):
    """format nagios: the JSON text is a Nagios message (exit 0 = up), never a failure."""
    res = parse(run_fixture("json_contract.sh", cwd=tmp_path), fmt="nagios")
    assert res.ok and res.format == "nagios" and res.status == "up" and res.message == "{"


@pytest.mark.parametrize("fmt", ["auto", "json"])
def test_unparseable_json_status(fmt, tmp_path):
    res = parse(run_fixture("unparseable.sh", cwd=tmp_path), fmt=fmt)
    assert not res.ok
    assert res.failure == c.Failure("unparseable", "status_invalid")
    assert res.status == "unknown" and res.script_status is None and res.format is None
    assert res.message.startswith(
        'Unparseable output ("status" must be one of up, warning, down, unknown): '
        '{"status": "great"'
    )
    assert res.excerpt == '{"status": "great", "message": "the status is not one of the four"}'
    assert res.channels == ()


def test_unparseable_failure_status_follows_on_failure(tmp_path):
    res = parse(run_fixture("unparseable.sh", cwd=tmp_path), on_failure="down")
    assert res.status == "down" and res.failure is not None


def test_unparseable_text(tmp_path):
    run = run_fixture("unparseable_text.sh", cwd=tmp_path)
    page = "<html><body>502 Bad Gateway</body></html>"
    auto = parse(run)
    assert auto.ok and auto.format == "nagios" and auto.status == "up" and auto.message == page
    as_json = parse(run, fmt="json")
    assert as_json.failure == c.Failure("unparseable", "not_json")
    assert as_json.status == "unknown"
    assert as_json.message == f"Unparseable output (not a JSON document): {page}"


def test_binary_output(tmp_path):
    run = run_fixture("binary.py", cwd=tmp_path)
    assert b"\x00" in run.stdout and run.exit_code == 0
    res = parse(run)
    assert res.failure == c.Failure("unparseable", "binary")
    assert res.status == "unknown"
    assert res.message.startswith("Unparseable output (binary output): ")
    assert res.excerpt is not None and len(res.excerpt) <= c.EXCERPT_CHARS
    assert "\x00" not in res.message
    assert note_codes(res)["not_utf8"] > 0


@pytest.mark.parametrize("name", ["non_utf8.sh", "non_utf8.py"])
def test_non_utf8(name, tmp_path):
    run = run_fixture(name, cwd=tmp_path)
    assert b"caf\xe9 " in run.stdout
    res = parse(run)
    assert res.ok and res.status == "up"
    assert res.message == "OK - caf\ufffd au lait (latin-1)"
    assert vals(res) == {"temp": (21.5, "")}
    assert note_codes(res) == {"not_utf8": 1}


def test_big_output(tmp_path):
    run = run_fixture("big_output.py", cwd=tmp_path)
    assert len(run.stdout) == 1024 * 1024 and run.exit_code == 0
    res = parse(run)
    assert res.ok and res.status == "up" and res.message == "OK - 1 MiB of output"
    assert vals(res) == {"size": (1048576.0, "B"), "tail": (1.0, "")}
    assert res.long_text.startswith("line 000001 ") and res.long_text.endswith("end of output")
    assert res.notes == ()
    # the runner cuts at custom_scripts_stdout_max_bytes (65 536 by default; S8-03): the value on
    # the last line is then missing
    cut = parse(Run(run.stdout[:65536], b"", 0, None))
    assert cut.ok and vals(cut) == {"size": (1048576.0, "B")}


# --- sleeper (timeout) -------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["sleeper.sh", "sleeper.py"])
def test_sleeper_wakes_up(name, tmp_path):
    res = parse(run_fixture(name, cwd=tmp_path, env={"NETMON_ARG_SECONDS": "0.1"}))
    assert res.ok and res.status == "up" and res.message == "OK - slept 0.1 s"


@pytest.mark.skipif(not POSIX, reason="process groups are POSIX")
@pytest.mark.parametrize("name", ["sleeper.sh", "sleeper.py"])
def test_sleeper_times_out_and_the_group_is_killed(name, tmp_path):
    """The default sleep (300 s) outlives any timeout; the sh variant's `sleep` is a child in the
    same process group, so a group kill leaves nothing (the runner's TERM → KILL, S8-03)."""
    proc = subprocess.Popen(
        _argv(name),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=tmp_path,
        env=_env(None),
        start_new_session=True,
    )
    with pytest.raises(subprocess.TimeoutExpired):
        proc.communicate(timeout=0.5)
    pgid = proc.pid
    os.killpg(pgid, signal.SIGTERM)
    out, _ = proc.communicate(timeout=10)  # EOF: no process of the group holds stdout any more
    assert out == b"" and proc.returncode == -signal.SIGTERM
    deadline = time.monotonic() + 5
    while _live_group_members(pgid):
        assert time.monotonic() < deadline, "a process of the run's group survived"
        time.sleep(0.05)


def _live_group_members(pgid: int) -> list[int]:
    """Processes of a process group that are not zombies (an orphan's zombie may wait for a
    container's PID 1 to reap it). Linux: /proc; elsewhere: killpg probing."""
    proc_root = Path("/proc")
    if not (proc_root / "self" / "stat").exists():
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            return []
        return [pgid]
    live = []
    for entry in proc_root.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            stat_line = (entry / "stat").read_text()
        except OSError:
            continue
        fields = stat_line.rsplit(")", 1)[1].split()  # after "pid (comm)": state ppid pgrp ...
        if int(fields[2]) == pgid and fields[0] != "Z":
            live.append(int(entry.name))
    return live


# --- secrets -----------------------------------------------------------------------------------


def _marker() -> str:
    """A runtime secret with characters that every encoding changes."""
    return f'mk{secrets.token_hex(8)} +/&"\\é'


def _forms(secret: str, user: str = "") -> list[str]:
    def b64(s: str) -> str:
        return base64.b64encode(s.encode("utf-8")).decode("ascii")

    forms = [secret, b64(secret), urllib.parse.quote(secret, safe=""), json.dumps(secret)[1:-1]]
    if user:
        forms.append(b64(f"{user}:{secret}"))
    return forms


def _mask_for(forms: list[str]):
    """IT.13.6: every form replaced by ******** (longest first)."""
    ordered = sorted(set(forms), key=len, reverse=True)

    def mask(text: str) -> str:
        for f in ordered:
            text = text.replace(f, "********")
        return text

    return mask


def _all_text(res: ContractResult) -> str:
    parts = [res.message, res.long_text, res.excerpt or "", *res.message_l10n.values()]
    for ch in res.channels:
        parts += [ch.key, ch.label, ch.unit]
    return "\n".join(parts)


def test_secret_echoer_from_env_every_encoding(tmp_path):
    secret, user = _marker(), "qa-user"
    run = run_fixture(
        "secret_echoer.py",
        cwd=tmp_path,
        env={"NETMON_SECRET_MARKER": secret, "NETMON_ARG_USER": user},
    )
    forms = _forms(secret, user)
    assert len(set(forms)) == 5, "the encodings differ from the plain secret"
    out = run.stdout.decode("utf-8")
    for f in forms:
        assert f in out
    assert secret in run.stderr.decode("utf-8")
    raw = parse(run)
    assert raw.ok and raw.status == "up"
    assert raw.message == f"OK - secret echo (from env): {secret}"
    assert chans(raw)["echoed"].value == 5.0
    assert any(secret in ch.label for ch in raw.channels)
    masked = parse(run, mask=_mask_for(forms))
    assert masked.ok and masked.message == "OK - secret echo (from env): ********"
    text = _all_text(masked)
    for f in forms:
        assert f not in text
    assert secret[2:18] not in text  # the hex part alone
    assert {ch.key for ch in masked.channels} == {"label", "echoed"}
    assert masked.long_text.splitlines()[0] == "plain: ********"


def test_secret_echoer_from_stdin(tmp_path):
    secret = _marker()
    doc = {"secrets": {"marker": secret}}
    run = run_fixture("secret_echoer.py", cwd=tmp_path, stdin=json.dumps(doc).encode("utf-8"))
    res = parse(run)
    assert res.ok and res.message == f"OK - secret echo (from stdin): {secret}"
    assert chans(res)["echoed"].value == 4.0
    masked = parse(run, mask=_mask_for(_forms(secret)))
    assert secret[2:18] not in _all_text(masked)


def test_secret_echoer_refuses_argv(tmp_path):
    secret = _marker()
    res = parse(run_fixture("secret_echoer.py", cwd=tmp_path, args=(secret,)))
    assert (res.status, res.exit_code) == ("unknown", 3) and res.ok
    assert res.message == "UNKNOWN - the secret echoer takes no arguments (secrets never in argv)"
    assert secret not in _all_text(res)


def test_secret_echoer_without_secret(tmp_path):
    res = parse(run_fixture("secret_echoer.py", cwd=tmp_path))
    assert (res.status, res.exit_code) == ("unknown", 3)
    assert res.message == "UNKNOWN - no secret given (NETMON_SECRET_MARKER or stdin)"


# --- isolation probes --------------------------------------------------------------------------


def test_read_secret_key_not_readable(tmp_path):
    missing = tmp_path / "data" / "secret.key"
    res = parse(
        run_fixture("read_secret_key.py", cwd=tmp_path, env={"NETMON_ARG_PATH": str(missing)})
    )
    assert res.ok and res.status == "up"
    assert res.message == f"OK - {missing} is not readable (ENOENT)"
    assert vals(res) == {"readable": (0.0, "")}


def test_read_secret_key_readable_is_down_and_never_shows_content(tmp_path):
    key = tmp_path / "secret.key"
    content = secrets.token_hex(16)
    key.write_text(content, encoding="ascii")
    run = run_fixture("read_secret_key.py", cwd=tmp_path, env={"NETMON_ARG_PATH": str(key)})
    res = parse(run)
    assert res.ok and res.status == "down" and res.exit_code == 2
    assert res.message == (
        f"CRITICAL - isolation broken: {key} is readable (32 bytes read, content not shown)"
    )
    assert vals(res) == {"readable": (1.0, "")}
    assert content.encode() not in run.stdout + run.stderr


def _copy_writer(tmp_path: Path) -> tuple[Path, Path]:
    """A copy of writer.py in its own directory (never write into the checkout)."""
    own = tmp_path / "scripts"
    own.mkdir()
    shutil.copy2(SCRIPTS / "writer.py", own / "writer.py")
    work = tmp_path / "run"
    work.mkdir()
    return own, work


def _run_copy(script: Path, cwd: Path, env: dict[str, str] | None = None) -> Run:
    argv = [str(script)] if POSIX else [sys.executable, str(script)]
    p = subprocess.run(
        argv, cwd=cwd, env=_env(env), capture_output=True, timeout=RUN_TIMEOUT_S, check=False
    )
    return Run(p.stdout, p.stderr, p.returncode, None)


def _create_probe(d: Path) -> str | None:
    """What writer.py's create in `d` gets, run as this process (the fixture's child runs as the
    same user): None when it can create a file there, else the errno name. Root (or a process with
    CAP_DAC_OVERRIDE) creates in a 0555 directory; any other user does not."""
    p = d / f".probe-{secrets.token_hex(4)}"
    try:
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except OSError as e:
        return errno.errorcode.get(e.errno or 0, str(e.errno))
    os.close(fd)
    p.unlink()
    return None


def _writer_expected(own: Path, work: Path) -> tuple[str, str, dict[str, tuple[float, str]]]:
    """writer.py's documented result for these directories as they really are (its header):
    own directory writable → down; else cwd not writable → warning; else up."""
    own_err, cwd_err = _create_probe(own), _create_probe(work)
    perf = {
        "cwd_write": (float(cwd_err is None), ""),
        "own_dir_write": (float(own_err is None), ""),
    }
    if own_err is None:
        return "down", f"CRITICAL - isolation broken: own directory writable ({own})", perf
    if cwd_err is not None:
        return "warning", f"WARNING - cannot write the working directory ({cwd_err})", perf
    return "up", f"OK - wrote the working directory; own directory not writable ({own_err})", perf


# (own directory mode, cwd mode): the expected status follows the real permissions; for a
# non-root user 0555 is not writable (EACCES), for root it is (writer.py documents both)
WRITER_MODES = {
    "own_0755_cwd_0755": (0o755, 0o755),  # the test user owns both: down for every user
    "own_0555_cwd_0755": (0o555, 0o755),  # non-root: up (EACCES); root: down
    "own_0555_cwd_0555": (0o555, 0o555),  # non-root: warning (EACCES); root: down
}


@pytest.mark.parametrize("case", sorted(WRITER_MODES))
def test_writer_follows_the_real_permissions(case, tmp_path):
    own_mode, cwd_mode = WRITER_MODES[case]
    own, work = _copy_writer(tmp_path)
    own.chmod(own_mode)
    work.chmod(cwd_mode)
    try:
        status, message, perf = _writer_expected(own, work)
        res = parse(_run_copy(own / "writer.py", work))
    finally:
        own.chmod(0o755)
        work.chmod(0o755)
    assert res.ok and (res.status, res.message) == (status, message)
    assert vals(res) == perf
    assert sorted(p.name for p in own.iterdir()) == ["writer.py"], "its own file is removed"
    assert (work / "netmon-fixture-cwd-write.txt").is_file() == (perf["cwd_write"][0] == 1.0)
    if POSIX and os.geteuid() != 0 and case != "own_0755_cwd_0755":
        assert status != "down", "a non-root user cannot write a 0555 directory"


def test_writer_own_directory_is_netmon_script_dir(tmp_path):
    """The runner sets NETMON_SCRIPT_DIR (IT.13.4 / IT.13.5); it wins over the script's path:
    a writable NETMON_SCRIPT_DIR is reported even though the copy's directory is read-only."""
    own, work = _copy_writer(tmp_path)
    scripts_dir = tmp_path / "scripts-dir"
    scripts_dir.mkdir()
    own.chmod(0o555)
    try:
        res = parse(_run_copy(own / "writer.py", work, {"NETMON_SCRIPT_DIR": str(scripts_dir)}))
    finally:
        own.chmod(0o755)
    assert _create_probe(scripts_dir) is None  # the test user owns it: writable for every user
    assert res.ok and res.status == "down"
    assert res.message == f"CRITICAL - isolation broken: own directory writable ({scripts_dir})"
    assert list(scripts_dir.iterdir()) == [], "its own file is removed"


@pytest.mark.skipif(not Path("/proc/self/fd").is_dir(), reason="needs /proc/self/fd (Linux)")
def test_writer_under_a_sealed_copy_uses_netmon_script_dir(tmp_path):
    """Emulates the runner's sealed copy (S8-03): the file is exec'd as /proc/self/fd/<n>, so
    __file__ says nothing about the scripts directory; NETMON_SCRIPT_DIR does."""
    own, work = _copy_writer(tmp_path)
    status, message, perf = _writer_expected(own, work)
    fd = os.open(own / "writer.py", os.O_RDONLY)
    try:
        p = subprocess.run(
            [f"/proc/self/fd/{fd}"],
            cwd=work,
            env=_env({"NETMON_SCRIPT_DIR": str(own)}),
            pass_fds=(fd,),
            capture_output=True,
            timeout=RUN_TIMEOUT_S,
            check=False,
        )
    finally:
        os.close(fd)
    res = parse(Run(p.stdout, p.stderr, p.returncode, None))
    assert res.ok and (res.status, res.message) == (status, message), p.stderr
    assert vals(res) == perf
    assert sorted(x.name for x in own.iterdir()) == ["writer.py"]


# --- exit code and signal ----------------------------------------------------------------------


@pytest.mark.parametrize("name", ["exit4.sh", "exit4.py"])
def test_exit_code_4(name, tmp_path):
    res = parse(run_fixture(name, cwd=tmp_path))
    assert res.failure == c.Failure("exit_code")
    assert res.status == "unknown" and res.exit_code == 4 and res.channels == ()
    assert res.message == "Exit code 4: the script contract allows 0–3: OK - looks fine | x=1"


@pytest.mark.skipif(not POSIX, reason="signals are POSIX")
@pytest.mark.parametrize("name", ["die_by_signal.sh", "die_by_signal.py"])
def test_death_by_signal(name, tmp_path):
    run = run_fixture(name, cwd=tmp_path)
    assert (run.exit_code, run.signal) == (None, signal.SIGUSR1)
    res = parse(run)
    assert res.failure == c.Failure("signal")
    assert res.status == "unknown" and res.channels == ()
    assert res.message == f"Stopped by signal {int(signal.SIGUSR1)}: OK - about to die"


# --- dangerous fixtures: runner limits (S8-02/03, S8-Q3) ---------------------------------------
# Skipped by default. With NETMON_FIXTURES_DANGEROUS=1 these check only that each fixture is
# bounded with no limit applied (its documented no-limit result); the limit tests are S8-Q3's.


@dangerous
def test_dangerous_fork_bomb_is_bounded(tmp_path):
    started = time.monotonic()
    res = parse(run_fixture("fork_bomb.py", cwd=tmp_path, timeout=10))
    assert time.monotonic() - started < 5
    assert res.ok and res.status == "up"
    assert res.message == "OK - fork tree of depth 5 finished (63 processes)"
    assert vals(res) == {"processes": (63.0, ""), "refused": (0.0, "")}


@dangerous
def test_dangerous_memory_hog_is_bounded(tmp_path):
    started = time.monotonic()
    res = parse(run_fixture("memory_hog.py", cwd=tmp_path, env={"NETMON_ARG_MB": "64"}))
    assert time.monotonic() - started < 5
    assert res.ok and res.message == "OK - allocated 64 MB"
    assert vals(res) == {"allocated": (64.0, "MB")}


@dangerous
def test_dangerous_cpu_spin_is_bounded(tmp_path):
    started = time.monotonic()
    res = parse(run_fixture("cpu_spin.py", cwd=tmp_path, timeout=10))
    assert time.monotonic() - started < 5
    assert res.ok and res.status == "up" and res.message.startswith("OK - spun ")
    assert set(vals(res)) == {"cpu"}


@dangerous
def test_dangerous_term_ignoring_grandchild_escapes_the_group(tmp_path):
    """Documents why a process-group kill is not enough (NL-8): the setsid grandchild survives
    SIGKILL to the run's group. Both end by themselves after NETMON_ARG_SECONDS."""
    proc = subprocess.Popen(
        _argv("term_ignoring.py"),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        cwd=tmp_path,
        env=_env({"NETMON_ARG_SECONDS": "3"}),
        start_new_session=True,
    )
    try:
        assert proc.stdout is not None
        line = proc.stdout.readline()
        res = parse(Run(line, b"", 0, None))
        child, grandchild = (int(v) for v, _ in vals(res).values())
        assert child == proc.pid
        assert os.getsid(grandchild) == grandchild != os.getpgid(child)
        os.killpg(proc.pid, signal.SIGTERM)  # ignored by both
        time.sleep(0.3)
        assert proc.poll() is None
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait(timeout=5)
        os.kill(grandchild, 0)  # still alive: outside the group
    finally:
        _kill_tree(proc)
        if "grandchild" in locals():
            try:
                os.kill(grandchild, signal.SIGKILL)
            except ProcessLookupError:
                pass
        proc.communicate(timeout=10)
