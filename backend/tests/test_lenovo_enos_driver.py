"""[1.10] Config backup driver `lenovo_enos` (Lenovo Enterprise Network OS, unverified):
validation and the read-only command set, matching (template; the exact sysObjectID, never the
Lenovo enterprise prefix), a stubbed recorded SSH shell session (login banner, `>` prompt,
enable with and without a password, `terminal-length 0`, `show running-config` with secrets)
giving the expected masked backup, and masked fixtures free of secret text.

Every fixture is SYNTHETIC (tests/fixtures/configbackup/README.md): command shapes from the
Lenovo ENOS 8.4 command reference, secrets are fake values carrying the marker XSECRETX."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest
import yaml

from netmon.configbackup import drivers, normalize
from netmon.configbackup.credentials import SshCreds
from netmon.configbackup.masking import MASK
from netmon.configbackup.session import SessionError, _Shell, _Steps

D = drivers.library().drivers
FIX = Path(__file__).resolve().parent / "fixtures"
RAW = (FIX / "configbackup" / "lenovo_enos.txt").read_text()
EXPECTED = (FIX / "lenovo_enos" / "expected_masked.txt").read_text()
MARK = "XSECRETX"
SECRETS = sorted(set(re.findall(r"XSECRETX\w+", RAW)))
ENABLE_PW = "XSECRETXenable0fake"
BANNER = (
    "\r\nLenovo ThinkSystem NE2572 RackSwitch.\r\nAuthorized use only (synthetic banner)\r\n\r\n"
)


# ------------------------------------------------------------------ the driver file
def test_driver_validates_read_only() -> None:
    assert drivers.library().errors == []
    d = D["lenovo_enos"]
    assert d.confidence == "unverified" and d.mode == "shell"
    assert d.enable is not None and d.enable.command == "enable"
    assert d.session_setup == ("terminal-length 0",)
    assert [c.command for c in d.commands] == ["show running-config"]
    assert d.match_templates == ("lenovo_enos",)
    assert d.match_sys_object_id == ("1.3.6.1.4.1.19046.1.18.27$",)
    assert "show" in d.notes and "Privileged EXEC" in d.notes
    # every command the driver can send is a show command, enable or the session paging command
    for c in d.commands:
        assert drivers.check_backup_command(c.command, "c") == c.command
    # the file revalidates on its own (as a user override would)
    text = drivers.resources.files("netmon.configbackup") / "drivers" / "lenovo_enos.yaml"
    lib = drivers.load_texts([("lenovo_enos.yaml", text.read_text(encoding="utf-8"))])
    assert lib.errors == [] and list(lib.drivers) == ["lenovo_enos"]


@pytest.mark.parametrize(
    "setup",
    ["terminal-length 300", "terminal-length", "line vty length 0", "terminal-length 0; reload",
     "terminal length", "configure terminal", "copy running-config startup-config", "write"],
)  # fmt: skip
def test_paging_allow_list_is_exact(setup: str) -> None:
    with pytest.raises(drivers.DriverError):
        drivers.check_setup_command(setup, "session_setup[0]")
    assert drivers.check_setup_command("Terminal-Length  0", "s") == "Terminal-Length  0"


@pytest.mark.parametrize(
    ("templates", "oid", "want"),
    [
        (["lenovo_enos"], None, ("lenovo_enos", "template")),
        ([], "1.3.6.1.4.1.19046.1.18.27", ("lenovo_enos", "sys_object_id")),
        ([], ".1.3.6.1.4.1.19046.1.18.27", ("lenovo_enos", "sys_object_id")),
        # exact OID only: not below it; other Lenovo products share the enterprise number
        ([], "1.3.6.1.4.1.19046.1.18.27.1", (None, None)),
        ([], "1.3.6.1.4.1.19046.1.18.27.", (None, None)),
        ([], "1.3.6.1.4.1.19046.1.18.270", (None, None)),
        ([], "1.3.6.1.4.1.19046.1.18.28", (None, None)),
        ([], "1.3.6.1.4.1.19046.1.18", (None, None)),
        ([], "1.3.6.1.4.1.19046.11.1", (None, None)),
        ([], "1.3.6.1.4.1.19046", (None, None)),
    ],
)  # fmt: skip
def test_match(templates: list[str], oid: str | None, want: tuple) -> None:
    assert drivers.match_driver(D, templates, oid) == want


@pytest.mark.parametrize(
    ("entries", "oid", "want"),
    [
        (["1.3.6.1.4.1.9.1$"], "1.3.6.1.4.1.9.1", "x_drv"),
        (["1.3.6.1.4.1.9.1$"], "1.3.6.1.4.1.9.1.5", None),
        (["1.3.6.1.4.1.9.1$"], "1.3.6.1.4.1.9.10", None),
        (["1.3.6.1.4.1.9.1$"], ".1.3.6.1.4.1.9.1", "x_drv"),
        ([".1.3.6.1.4.1.9.1$"], "1.3.6.1.4.1.9.1", "x_drv"),
        (["1.3.6.1.4.1.9.1"], "1.3.6.1.4.1.9.1.5", "x_drv"),  # prefix semantics unchanged
        (["1.3.6.1.4.1.9.1."], "1.3.6.1.4.1.9.1", "x_drv"),
        (["1.3.6.1.4.1.9.1."], "1.3.6.1.4.1.9.10", None),
    ],
)  # fmt: skip
def test_exact_oid_form(entries: list[str], oid: str, want: str | None) -> None:
    base = yaml.safe_load(
        (
            drivers.resources.files("netmon.configbackup") / "drivers" / "lenovo_enos.yaml"
        ).read_text()
    )
    d = drivers.validate_driver({**base, "id": "x_drv", "match": {"sys_object_id": entries}})
    got, _ = drivers.match_driver({"x_drv": d}, [], oid)
    assert got == want


@pytest.mark.parametrize(
    "bad",
    [".$", "$", "", "1.3.6$.1", "1.3.6.$", "1.3.6$$", "$1.3.6", "1.3.6.1 $", "1.3.a$", "1.3.6$ "],
)
def test_exact_oid_form_rejected(bad: str) -> None:
    base = yaml.safe_load(
        (
            drivers.resources.files("netmon.configbackup") / "drivers" / "lenovo_enos.yaml"
        ).read_text()
    )
    with pytest.raises(drivers.DriverError):
        drivers.validate_driver({**base, "match": {"sys_object_id": [bad]}}, "lenovo_enos")


# ------------------------------------------------------------------ masking
def test_fixture_masks_to_expected() -> None:
    assert SECRETS and len(SECRETS) >= 25
    n = normalize.normalize([("show running-config", RAW)], D["lenovo_enos"])
    assert n.notes == ()
    assert n.text == EXPECTED
    for s in SECRETS:
        assert s not in n.text
    # non-secret numbers next to "key" stay (LACP admin key, NTP key ids, vLAG admin key)
    for keep in ("portchannel 53 lacp key 1000", "vlag adminkey 1000 enable", "ntp primary-key 1",
                 "ntp trusted-key 1", "\tinterface 1 authentication password",
                 'access user 1 name "backup"', 'snmp-server community 1 index "idx1"',
                 'tacacs-server key encrypted "' + MASK + '"'):  # fmt: skip
        assert keep in n.text, keep


def test_masked_fixture_files_hold_no_secret() -> None:
    for p in sorted((FIX / "lenovo_enos").iterdir()):
        text = p.read_text()
        assert MARK not in text, p.name
        for s in [*SECRETS, ENABLE_PW]:
            assert s not in text, (p.name, s)
        assert MASK in text


# ------------------------------------------------------------------ stubbed recorded session
class _FakeEnos:
    """A scripted ENOS ISCLI shell over a process-like object (stdin.write / stdout.read), as
    asyncssh's create_process gives it to `_Shell`. Refuses anything but the read-only flow."""

    def __init__(self, enable_password: str | None) -> None:
        self.enable_password = enable_password
        self.mode = "user"
        self.paging = True
        self.awaiting_password = False
        self.sent: list[str] = []
        self.q: asyncio.Queue[str] = asyncio.Queue()
        self.stdin = self
        self.stdout = self
        self._line = ""
        self.q.put_nowait(BANNER + "enos-sw1>")

    def _prompt(self) -> str:
        return "enos-sw1#" if self.mode == "priv" else "enos-sw1>"

    # stdin
    def write(self, data: str) -> None:
        self._line += data
        while "\n" in self._line:
            line, self._line = self._line.split("\n", 1)
            self._handle(line)

    def _handle(self, line: str) -> None:
        if self.awaiting_password:
            self.awaiting_password = False
            self.sent.append("<enable password>")
            if line == self.enable_password:
                self.mode = "priv"
                self.q.put_nowait("\r\nEnable privilege granted.\r\n" + self._prompt())
            else:
                self.q.put_nowait("\r\nAccess denied\r\n" + self._prompt())
            return
        self.sent.append(line)
        echo = line + "\r\n"
        if line == "enable":
            if self.enable_password is not None:
                self.awaiting_password = True
                self.q.put_nowait(echo + "Password: ")
            else:
                self.mode = "priv"
                self.q.put_nowait(echo + "\r\nEnable privilege granted.\r\n" + self._prompt())
        elif line == "terminal-length 0":
            self.paging = False
            self.q.put_nowait(echo + self._prompt())
        elif line == "show running-config":
            if self.mode != "priv":
                err = "% Invalid input detected at '^' marker.\r\n"
                self.q.put_nowait(echo + err + self._prompt())
            elif self.paging:
                self.q.put_nowait(echo + "Current configuration:\r\n--More--")
            else:
                body = RAW.replace("\n", "\r\n")
                half = len(body) // 2  # arrives in two chunks
                self.q.put_nowait(echo + body[:half])
                self.q.put_nowait(body[half:] + self._prompt())
        elif line == "exit":
            self.q.put_nowait("")
        else:
            raise AssertionError(f"the driver sent an unexpected command: {line!r}")

    # stdout
    async def read(self, n: int) -> str:
        return await self.q.get()


async def _backup(dev: _FakeEnos, enable_password: str | None) -> normalize.NormalizedConfig:
    d = D["lenovo_enos"]
    creds = SshCreds(username="backup", password="x", enable_password=enable_password)
    steps = _Steps()
    outputs = await _Shell(dev, d, steps).run(creds)
    assert [s["step"] for s in steps.items] == ["prompt", "setup", "command"]
    return normalize.normalize(outputs, d)


@pytest.mark.parametrize("enable_password", [None, ENABLE_PW])
async def test_recorded_session_masked_backup(enable_password: str | None) -> None:
    dev = _FakeEnos(enable_password)
    n = await _backup(dev, enable_password)
    want = ["enable"]
    if enable_password is not None:
        want.append("<enable password>")
    assert dev.sent == [*want, "terminal-length 0", "show running-config", "exit"]
    assert n.text == EXPECTED
    for s in [*SECRETS, ENABLE_PW, "Enable privilege granted", "enos-sw1#", "Authorized use"]:
        assert s not in n.text


async def test_recorded_session_wrong_enable_password() -> None:
    dev = _FakeEnos(ENABLE_PW)
    with pytest.raises(SessionError) as exc:
        await _backup(dev, "wrong")
    assert exc.value.code == "auth_failed"
    assert "show running-config" not in dev.sent and "terminal-length 0" not in dev.sent
