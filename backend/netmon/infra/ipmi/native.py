"""[1.11] The built-in IPMI client: RMCP+ (lanplus) through pyghmi, for a server without
`ipmitool` (a native Windows install). Same read commands, same answers.

- **Read-only, by construction.** pyghmi's own high-level calls are not used: they go through
  vendor (OEM) handlers that may open HTTPS sessions or send vendor commands. Only pyghmi's
  RMCP+ session is used (login, integrity, encryption, retransmission, logout), and every IPMI
  request this module sends passes `_Guard.request`, which allows exactly the requests of
  `IPMI_REQUESTS[command]` for the `READ_COMMANDS` key being run: the requests `ipmitool` itself
  sends for that read. Nothing else can reach the BMC (no chassis control, no `set`, no raw
  pass-through). The login itself (pyghmi) sends what every RMCP+ client sends, `ipmitool`
  too: Get Channel Authentication Capabilities, the RMCP+ open-session / RAKP messages, Set
  Session Privilege Level (USER: it activates this session's privilege and changes nothing on
  the BMC) and Close Session.
- **The answer is `ipmitool`'s text**, rendered from the IPMI replies (`sdr elist full`,
  `chassis status`, `fru print 0`, `mc info`), so `parse.py` reads both paths and sensors,
  templates and the connection test do not know which one ran.
- **Privilege USER** (pyghmi `privlevel=2`: no automatic raise to Administrator).
- **Cipher suites**: pyghmi implements RAKP-HMAC-SHA256 + HMAC-SHA256-128 + AES-CBC-128 (suite 17)
  and RAKP-HMAC-SHA1 + HMAC-SHA1-96 + AES-CBC-128 (suite 3), nothing else. Left alone it offers
  17 and falls back to 3 when the BMC refuses; here the credential's suite is the only one
  offered (3: SHA-1 from the first message; 17: a fallback to 3 is refused after the login like
  `ipmitool -C 17` would fail). Suites 8 and 12 (MD5) need `ipmitool`.
- **Timeout and retries**: pyghmi has no public knobs; it resends an unanswered packet after
  0.5-1 s, then 1 s later each time, and logs in again once. Each try (login + read + logout)
  is repeated `infra_ipmi_retries` times when the BMC did not answer, and the whole read has the
  `ipmitool` path's budget, `infra_ipmi_timeout_s` x (`infra_ipmi_retries` + 1) + 5 s.
- **Blocking calls off the event loop**: pyghmi is synchronous (with its own I/O thread); one
  read runs in a bounded thread pool (`infra_ipmi_max_processes` threads, the same cap and
  semaphore as the `ipmitool` processes) and one BMC is read by one thread at a time (pyghmi may
  share a session object between equal logins). A thread that outlives its budget keeps its
  slot until pyghmi gives up, so the cap holds. The session is closed (Close Session) in the
  thread that opened it, whatever happened.
- **The password** goes to pyghmi only. No message here carries pyghmi's own text: every
  failure is one of the fixed texts below, so neither the password nor anything derived from it
  reaches a log, an event, an exception or an API answer."""

from __future__ import annotations

import asyncio
import concurrent.futures
import functools
import hashlib
import importlib.util
import threading
import time
import weakref
from collections.abc import Callable, Mapping
from typing import Any

PROGRAM = "pyghmi"

# The IPMI requests (netfn, command) each read command needs: exactly what `ipmitool` sends
# for it (IPMI v2.0 specification numbers).
IPMI_REQUESTS: dict[str, frozenset[tuple[int, int]]] = {
    "mc": frozenset({(0x06, 0x01)}),  # Get Device ID
    "chassis": frozenset({(0x00, 0x01)}),  # Get Chassis Status
    "fru": frozenset(
        {
            (0x0A, 0x10),  # Get FRU Inventory Area Info
            (0x0A, 0x11),  # Read FRU Data
        }
    ),
    "sdr": frozenset(
        {
            (0x0A, 0x20),  # Get SDR Repository Info
            # Reserve SDR Repository: a read-consistency token for partial Get SDR reads (the
            # BMC cancels it when the repository changes); it changes no data. ipmitool sends it.
            (0x0A, 0x22),
            (0x0A, 0x23),  # Get SDR
            (0x04, 0x2D),  # Get Sensor Reading
        }
    ),
}
NATIVE_CIPHERS = (3, 17)
_USER_PRIVILEGE = 2  # IPMI privilege level User
_BMC_ADDRESS = 0x20
_MAX_SDR_RECORDS = 4096  # a repository holds far fewer; a looping record chain must end
_SDR_CHUNK = 16  # ipmitool's partial-read size; works with every BMC
_FRU_CHUNK = 32
BUDGET_MARGIN_S = 5.0  # as the ipmitool path: timeout x (retries + 1) + 5 s per read


class RequestRefused(ValueError):  # noqa: N818 - a contract name, as runner.CommandRefused
    """A command or an IPMI request outside the read's allow-list (never sent)."""


class NativeFailed(Exception):
    """A failed read: `status` (QueryResult), a fixed message, `login_refused` for the back-off."""

    def __init__(self, status: str, message: str, *, login_refused: bool = False) -> None:
        super().__init__(message)
        self.status = status
        self.login_refused = login_refused


def available() -> bool:
    return importlib.util.find_spec("pyghmi") is not None


# ------------------------------------------------------------------ the pyghmi session
@functools.cache
def _session_classes() -> dict[int, type]:
    """pyghmi's Session with only the credential's cipher suite offered (see the module text).
    The subclasses override two methods of the pinned pyghmi release: `_initsession` (suite 3:
    the first hash offered) and `awaitresponse` (a queued answer is taken at once); tests check
    both against the simulator."""
    from pyghmi.ipmi.private import session as pyghmi_session

    base = pyghmi_session.Session
    if base.socketchecking is None:  # one lock for every subclass (pyghmi sets it per class)
        base.socketchecking = threading.Lock()

    class _ReadSession(base):  # type: ignore[misc, valid-type]
        def awaitresponse(self, retry: Any, netfn: Any, command: Any) -> Any:
            # pyghmi 1.6.20 waits for its I/O thread even when that thread already queued the
            # answer (it came back before the wait was registered): up to one resend interval
            # (0.5-1.5 s) lost per request. Taking queued answers first avoids it.
            self.process_pktqueue()
            return super().awaitresponse(retry, netfn, command)

    class _Suite17(_ReadSession):
        pass

    class _Suite3(_ReadSession):
        def _initsession(self) -> None:
            super()._initsession()
            self.attemptedhash = 1  # RAKP-HMAC-SHA1 from the first open-session request

    return {17: _Suite17, 3: _Suite3}


def _negotiated_suite(sess: Any) -> int | None:
    lib = getattr(sess, "currhashlib", None)
    if lib is hashlib.sha256:
        return 17
    if lib is hashlib.sha1:
        return 3
    return None


_LOGIN_REFUSED = ("incorrect password", "unauthorized name", "invalid username")
_PRIVILEGE = ("privilege",)
_CIPHER = ("algorithm", "integrity", "confidentiality", "cipher")
_NO_ANSWER = ("timeout", "no longer connected", "failed to initialize")


def _login_failure(text: str) -> NativeFailed:
    """A fixed message for pyghmi's login error (its text is matched, never passed on)."""
    low = text.lower()
    if any(k in low for k in _LOGIN_REFUSED):
        return NativeFailed("denied", "the BMC refused the login", login_refused=True)
    if any(k in low for k in _PRIVILEGE):
        return NativeFailed("denied", "the BMC account may not run this read command")
    if any(k in low for k in _CIPHER):
        return NativeFailed(
            "error", "the BMC does not offer this cipher suite (choose another one)"
        )
    if not low or any(k in low for k in _NO_ANSWER):
        return NativeFailed("timeout", "no answer from the BMC")
    return NativeFailed(
        "error", "no RMCP+ session (IPMI over LAN off, or the BMC refused the session)"
    )


def _completion(code: int) -> str:
    from pyghmi.ipmi.private import constants

    text = constants.ipmi_completion_codes.get(code)
    return f"{text} (0x{code:02x})" if text else f"completion code 0x{code:02x}"


class _Guard:
    """The only way a request reaches the BMC: the read's allow-list, then pyghmi."""

    def __init__(self, sess: Any, command: str) -> None:
        self._sess = sess
        self._allowed = IPMI_REQUESTS[command]
        self.sent: list[tuple[int, int]] = []

    def request(
        self, netfn: int, cmd: int, data: tuple[int, ...] | list[int] = (), lun: int = 0
    ) -> tuple[int, bytes]:
        if (netfn, cmd) not in self._allowed:
            raise RequestRefused(f"IPMI request {netfn:#04x}/{cmd:#04x} is not part of this read")
        from pyghmi import exceptions as pyghmi_exc

        self.sent.append((netfn, cmd))
        try:
            rsp = self._sess.raw_command(netfn=netfn, command=cmd, data=list(data), rslun=lun)
        except pyghmi_exc.IpmiException:
            raise NativeFailed("timeout", "no answer from the BMC") from None
        if not isinstance(rsp, Mapping):
            raise NativeFailed("timeout", "no answer from the BMC")
        code = int(rsp.get("code") or 0)
        if code == 0xFFFF:
            raise NativeFailed("timeout", "no answer from the BMC")
        return code, bytes(bytearray(rsp.get("data") or b""))


def _fail_code(code: int, what: str) -> NativeFailed:
    if code == 0xC1:
        return NativeFailed("not_present", "the BMC does not support this command")
    if code == 0xD4:
        return NativeFailed("denied", "the BMC account may not run this read command")
    if code == 0xC3:
        return NativeFailed("timeout", "no answer from the BMC")
    return NativeFailed("error", f"{what} failed: {_completion(code)}")


# ------------------------------------------------------------------ mc info
_IANA = {
    2: "IBM (https://w3.ibm.com/standards )",
    11: "Hewlett-Packard",
    42: "Sun Microsystems",
    111: "Oracle",
    343: "Intel Corporation",
    674: "Dell Inc.",
    2011: "HUAWEI Technology Co.,Ltd",
    2623: "ASUSTek Computer Inc.",
    3704: "Advanced Micro Devices, Inc",
    5771: "Cisco Systems, Inc.",
    6569: "INVENTEC CORPORATION",
    7244: "Quanta Computer Inc.",
    10368: "Fujitsu Technology Solutions GmbH (formerly 'Fujitsu Siemens Computers')",
    10876: "Super Micro Computer Inc.",
    15370: "GIGA-BYTE TECHNOLOGY CO., LTD",
    19046: "Lenovo Enterprise Business Group",
    20301: "IBM eServer X",
    37945: "Inspur(BeiJing) Electronic Information Industry Co.,Ltd",
    47196: "Hewlett Packard Enterprise",
    48512: "Inspur Group Co.,Ltd.",
    49622: "ASRock Rack Incorporation",
}  # IANA enterprise numbers of common BMC makers (the names as the registry writes them)
_IANA_FILES = ("/usr/share/misc/enterprise-numbers.txt", "/usr/share/misc/enterprise-numbers")


@functools.cache
def _iana_file() -> dict[int, str]:
    """The IANA registry `ipmitool` reads, where the system has it (Linux); else empty."""
    for path in _IANA_FILES:
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                lines = fh.read().splitlines()
        except OSError:
            continue
        out: dict[int, str] = {}
        for i, line in enumerate(lines[:-1]):
            s = line.strip()
            if s.isdigit() and line == s:
                out[int(s)] = lines[i + 1].strip()
        return out
    return {}


def manufacturer_name(mid: int) -> str:
    return _iana_file().get(mid) or _IANA.get(mid) or f"Unknown (0x{mid:X})"


def render_mc(data: bytes) -> str:
    if len(data) < 11:
        raise NativeFailed("error", "the BMC's Get Device ID answer is too short")
    mid = (data[6] | data[7] << 8 | data[8] << 16) & 0x0FFFFF
    pid = data[9] | data[10] << 8
    lines = [
        f"Device ID                 : {data[0]}",
        f"Device Revision           : {data[1] & 0x0F}",
        f"Firmware Revision         : {data[2] & 0x7F}.{data[3]:02x}",
        f"IPMI Version              : {data[4] & 0x0F:x}.{(data[4] & 0xF0) >> 4:x}",
        f"Manufacturer ID           : {mid}",
        f"Manufacturer Name         : {manufacturer_name(mid)}",
        f"Product ID                : {pid} (0x{pid:04x})",
        f"Device Available          : {'no' if data[2] & 0x80 else 'yes'}",
        f"Provides Device SDRs      : {'yes' if data[1] & 0x80 else 'no'}",
    ]
    return "\n".join(lines) + "\n"


def _read_mc(g: _Guard, limit: int) -> str:
    code, data = g.request(0x06, 0x01)
    if code:
        raise _fail_code(code, "Get Device ID")
    return render_mc(data)


# ------------------------------------------------------------------ chassis status
_RESTORE = {0: "always-off", 1: "previous", 2: "always-on", 3: "unknown"}
_LAST_EVENT = ((0x01, "ac-failed"), (0x02, "overload"), (0x04, "interlock"), (0x08, "fault"),
               (0x10, "command"))  # fmt: skip


def _tf(v: int) -> str:
    return "true" if v else "false"


def _act(v: int) -> str:
    return "active" if v else "inactive"


def render_chassis(data: bytes) -> str:
    if len(data) < 3:
        raise NativeFailed("error", "the BMC's Get Chassis Status answer is too short")
    p, last, misc = data[0], data[1], data[2]
    lines = [
        f"System Power         : {'on' if p & 0x01 else 'off'}",
        f"Power Overload       : {_tf(p & 0x02)}",
        f"Power Interlock      : {_act(p & 0x04)}",
        f"Main Power Fault     : {_tf(p & 0x08)}",
        f"Power Control Fault  : {_tf(p & 0x10)}",
        f"Power Restore Policy : {_RESTORE[(p >> 5) & 0x03]}",
        f"Last Power Event     : {' '.join(n for b, n in _LAST_EVENT if last & b)}",
        f"Chassis Intrusion    : {_act(misc & 0x01)}",
        f"Front-Panel Lockout  : {_act(misc & 0x02)}",
        f"Drive Fault          : {_tf(misc & 0x04)}",
        f"Cooling/Fan Fault    : {_tf(misc & 0x08)}",
    ]
    return "\n".join(lines) + "\n"


def _read_chassis(g: _Guard, limit: int) -> str:
    code, data = g.request(0x00, 0x01)
    if code:
        raise _fail_code(code, "Get Chassis Status")
    return render_chassis(data)


# ------------------------------------------------------------------ fru print 0
_FRU_LABELS = (
    ("Chassis type", "Chassis Type"),
    ("Chassis part number", "Chassis Part Number"),
    ("Chassis serial number", "Chassis Serial"),
    ("Board manufacture date", "Board Mfg Date"),
    ("Board manufacturer", "Board Mfg"),
    ("Board product name", "Board Product"),
    ("Board serial number", "Board Serial"),
    ("Board model", "Board Part Number"),
    ("Manufacturer", "Product Manufacturer"),
    ("Product name", "Product Name"),
    ("Model", "Product Part Number"),
    ("Hardware Version", "Product Version"),
    ("Serial Number", "Product Serial"),
    ("Asset Number", "Product Asset Tag"),
)  # pyghmi's FRU field -> ipmitool's label


def render_fru(raw: bytes) -> str:
    """`fru print 0` lines from the FRU image (decoded by pyghmi's FRU parser: type/length
    codes, 6-bit ASCII, BCD plus, languages)."""
    from pyghmi.ipmi import fru as pyghmi_fru

    try:
        info = pyghmi_fru.FRU(rawdata=bytearray(raw)).info or {}
    except Exception:  # noqa: BLE001 - a malformed image is a read error, not a crash
        raise NativeFailed("error", "the FRU data could not be read (malformed)") from None
    lines = ["FRU Device Description : Builtin FRU Device (ID 0)"]
    for key, label in _FRU_LABELS:
        v = info.get(key)
        if v is None or v == "":
            continue
        if isinstance(v, bytes | bytearray):
            v = bytes(v).hex()
        lines.append(f" {label:<22}: {str(v).replace(chr(10), ' ')[:200]}")
    return "\n".join(lines) + "\n"


def _read_fru(g: _Guard, limit: int) -> str:
    code, data = g.request(0x0A, 0x10, (0,))
    if code:
        if code in (0xC1, 0xD4, 0xC3):
            raise _fail_code(code, "Get FRU Inventory Area Info")
        # ipmitool's words for FRU 0 missing or unreadable
        from pyghmi.ipmi.private import constants

        why = constants.ipmi_completion_codes.get(code) or f"completion code 0x{code:02x}"
        raise NativeFailed("error", f"Device not present ({why})")
    if len(data) < 2:
        raise NativeFailed("error", "the BMC's FRU information answer is too short")
    size = data[0] | data[1] << 8
    if size == 0:
        raise NativeFailed("not_present", "the BMC has no FRU data for device 0")
    size = min(size, limit)
    out = bytearray()
    chunk = _FRU_CHUNK
    while len(out) < size:
        n = min(chunk, size - len(out))
        off = len(out)
        code, data = g.request(0x0A, 0x11, (0, off & 0xFF, off >> 8, n))
        if code in (0xC7, 0xC8, 0xC9, 0xCA) and chunk > 4:
            chunk //= 2  # the BMC wants smaller reads
            continue
        if code:
            raise _fail_code(code, "Read FRU Data")
        got = data[0] if data else 0
        if got == 0:
            break
        out.extend(data[1 : 1 + got])
    return render_fru(bytes(out))


# ------------------------------------------------------------------ sdr elist full
UNIT_DESC = (
    "unspecified", "degrees C", "degrees F", "degrees K", "Volts", "Amps", "Watts", "Joules",
    "Coulombs", "VA", "Nits", "lumen", "lux", "Candela", "kPa", "PSI", "Newton", "CFM", "RPM",
    "Hz", "microsecond", "millisecond", "second", "minute", "hour", "day", "week", "mil",
    "inches", "feet", "cu in", "cu feet", "mm", "cm", "m", "cu cm", "cu m", "liters",
    "fluid ounce", "radians", "steradians", "revolutions", "cycles", "gravities", "ounce",
    "pound", "ft-lb", "oz-in", "gauss", "gilberts", "henry", "millihenry", "farad",
    "microfarad", "ohms", "siemens", "mole", "becquerel", "PPM", "reserved", "Decibels", "DbA",
    "DbC", "gray", "sievert", "color temp deg K", "bit", "kilobit", "megabit", "gigabit",
    "byte", "kilobyte", "megabyte", "gigabyte", "word", "dword", "qword", "line", "hit", "miss",
    "retry", "reset", "overflow", "underrun", "collision", "packets", "messages", "characters",
    "error", "correctable error", "uncorrectable error", "fatal error", "grams",
)  # fmt: skip  # ipmitool's unit names (IPMI table 43-15)


def _unit(code: int) -> str:
    return UNIT_DESC[code] if 0 <= code < len(UNIT_DESC) else "unspecified"


def unit_string(units1: int, base: int, modifier: int) -> str:
    pct = "% " if units1 & 0x01 else ""
    rel = (units1 >> 1) & 0x03
    if rel == 1:
        return f"{pct}{_unit(base)}/{_unit(modifier)}"
    if rel == 2:
        return f"{pct}{_unit(base)}*{_unit(modifier)}"
    if base == 0 and pct:
        return "percent"
    return f"{pct}{_unit(base)}"


def _tc(v: int, bits: int) -> int:
    return v - (1 << bits) if v & (1 << (bits - 1)) else v


def _id_string(code: int, raw: bytes) -> str:
    n = code & 0x1F
    body = raw[:n]
    kind = (code >> 6) & 0x03
    if kind == 2:  # 6-bit packed ASCII
        from pyghmi.ipmi import fru as pyghmi_fru

        try:
            return str(pyghmi_fru.unpack6bitascii(bytearray(body))).strip()
        except Exception:  # noqa: BLE001 - shown as hex
            return body.hex()
    if kind == 1:  # BCD plus
        return "".join("0123456789 -.:,_"[b >> 4] + "0123456789 -.:,_"[b & 0xF] for b in body)
    return body.split(b"\0", 1)[0].decode("latin-1").strip()


class FullSensor:
    """A Full Sensor Record (SDR type 01h) as `sdr elist full` uses it."""

    def __init__(self, r: bytes) -> None:
        self.owner = r[5]
        self.lun = r[6] & 0x03
        self.number = r[7]
        self.entity = f"{r[8]}.{r[9] & 0x7F}"
        self.sensor_type = r[12]
        self.reading_type = r[13]
        self.units1 = r[20]
        self.analog = (r[20] >> 6) & 0x03  # 0 unsigned, 1 1's, 2 2's complement, 3 none
        self.unit = unit_string(r[20], r[21], r[22])
        self.linearization = r[23] & 0x7F
        self.m = _tc(r[24] | (r[25] & 0xC0) << 2, 10)
        self.b = _tc(r[26] | (r[27] & 0xC0) << 2, 10)
        self.r_exp = _tc(r[29] >> 4, 4)
        self.b_exp = _tc(r[29] & 0x0F, 4)
        self.name = _id_string(r[47], r[48:]) if len(r) > 47 else ""

    @property
    def threshold(self) -> bool:
        return self.reading_type == 0x01 and self.analog != 3

    def value(self, raw: int) -> float:
        if self.analog == 1:
            x = raw - 0xFF if raw & 0x80 else raw  # 1's complement
        elif self.analog == 2:
            x = _tc(raw, 8)
        else:
            x = raw
        y = (self.m * x + self.b * 10.0**self.b_exp) * 10.0**self.r_exp
        return _linear(self.linearization, y)


def _linear(kind: int, y: float) -> float:
    import math

    try:
        return {
            1: lambda v: math.log(v),
            2: lambda v: math.log10(v),
            3: lambda v: math.log2(v),
            4: lambda v: math.exp(v),
            5: lambda v: 10**v,
            6: lambda v: 2**v,
            7: lambda v: 1 / v,
            8: lambda v: v**2,
            9: lambda v: v**3,
            10: lambda v: math.sqrt(v),
            11: lambda v: math.copysign(abs(v) ** (1 / 3), v),
        }.get(kind, lambda v: v)(y)
    except (ValueError, ZeroDivisionError, OverflowError):
        return y


def _threshold_status(bits: int) -> str:
    """ipmitool's extended (elist) status: the most severe crossed threshold."""
    for mask, name in ((0x04, "lnr"), (0x20, "unr"), (0x02, "lcr"), (0x10, "ucr"),
                       (0x01, "lnc"), (0x08, "unc")):  # fmt: skip
        if bits & mask:
            return name
    return "ok"


def _discrete_text(s: FullSensor, states: int) -> str:
    from pyghmi.ipmi.private import constants

    out: list[str] = []
    for bit in range(15):
        if not states & (1 << bit):
            continue
        if s.reading_type == 0x6F:
            entry = constants.sensor_type_offsets.get(s.sensor_type, {}).get(bit)
        else:
            entry = constants.generic_type_offsets.get(s.reading_type, {}).get(bit)
        out.append(str(entry["desc"]) if entry and "desc" in entry else f"0x{1 << bit:04x}")
    return ", ".join(out) if out else f"0x{states:04x}"


def render_sensor(s: FullSensor, reading: bytes | None) -> str:
    """One `sdr elist full` line: name | id | status | entity | reading."""
    head = f"{s.name:<16} | {s.number:02X}h"
    if reading is None or len(reading) < 2 or reading[1] & 0x20:  # no reading / unavailable
        return f"{head} | ns  | {s.entity:>4} | No Reading"
    if not reading[1] & 0x40:  # sensor scanning disabled
        return f"{head} | ns  | {s.entity:>4} | Disabled"
    states = (reading[2] if len(reading) > 2 else 0) | (
        (reading[3] & 0x7F) << 8 if len(reading) > 3 else 0
    )
    if s.threshold:
        v = s.value(reading[0])
        num = f"{v:.0f}" if v == int(v) else f"{v:.2f}"
        status = _threshold_status(states & 0x3F)
        return f"{head} | {status:<3} | {s.entity:>4} | {num} {s.unit}"
    return f"{head} | ok  | {s.entity:>4} | {_discrete_text(s, states)}"


def _read_sdr(g: _Guard, limit: int) -> str:
    code, info = g.request(0x0A, 0x20)
    if code:
        raise _fail_code(code, "Get SDR Repository Info")
    if not info or info[0] != 0x51:
        raise NativeFailed("error", "the BMC's SDR repository version is not 1.5 / 2.0 (51h)")
    reservation = 0
    record_id = 0
    seen: set[int] = set()
    total = 0
    lines: list[str] = []
    for _ in range(_MAX_SDR_RECORDS):
        if record_id == 0xFFFF:
            break
        if record_id in seen:
            raise NativeFailed("error", "the BMC's SDR record chain loops")
        seen.add(record_id)
        record, next_id, reservation = _get_record(g, record_id, reservation)
        total += len(record)
        if total > limit:
            raise NativeFailed("error", f"the answer is larger than {limit} bytes")
        if len(record) >= 48 and record[3] == 0x01:  # a Full Sensor Record
            s = FullSensor(record)
            reading = None
            if s.owner == _BMC_ADDRESS:  # behind another controller: listed without a reading
                rc, data = g.request(0x04, 0x2D, (s.number,), lun=s.lun)
                if rc == 0:
                    reading = data
                elif rc in (0xC1, 0xD4):
                    raise _fail_code(rc, "Get Sensor Reading")
            lines.append(render_sensor(s, reading))
        record_id = next_id
    return "\n".join(lines) + ("\n" if lines else "")


def _get_record(g: _Guard, record_id: int, reservation: int) -> tuple[bytes, int, int]:
    """One SDR record by partial Get SDR reads (header first, then the body in chunks); a
    cancelled reservation (C5h, the repository changed) is renewed a few times."""
    for _attempt in range(4):
        if reservation == 0:
            code, data = g.request(0x0A, 0x22)
            if code or len(data) < 2:
                raise _fail_code(code or 0xFF, "Reserve SDR Repository")
            reservation = data[0] | data[1] << 8
        out = bytearray()
        next_id = 0xFFFF
        length = 5
        chunk = _SDR_CHUNK
        lost = False
        while len(out) < length:
            off = len(out)
            n = 5 if off == 0 else min(chunk, length - off)
            req = (reservation & 0xFF, reservation >> 8, record_id & 0xFF, record_id >> 8, off, n)
            code, data = g.request(0x0A, 0x23, req)
            if code == 0xC5:
                lost = True
                break
            if code == 0xCA and chunk > 4 and off:
                chunk //= 2
                continue
            if code:
                raise _fail_code(code, "Get SDR")
            if len(data) < 3:
                raise NativeFailed("error", "the BMC's Get SDR answer is too short")
            next_id = data[0] | data[1] << 8
            out.extend(data[2:])
            if off == 0:
                if len(out) < 5:
                    raise NativeFailed("error", "the BMC's SDR record header is too short")
                length = 5 + out[4]
        if not lost:
            return bytes(out[:length]), next_id, reservation
        reservation = 0
    raise NativeFailed("error", "the BMC's SDR repository kept changing during the read")


READERS: dict[str, Callable[[_Guard, int], str]] = {
    "sdr": _read_sdr,
    "chassis": _read_chassis,
    "fru": _read_fru,
    "mc": _read_mc,
}


# ------------------------------------------------------------------ one read (in a thread)
def read_blocking(
    command: str,
    host: str,
    port: int,
    user: str,
    password: str,
    suite: int,
    *,
    attempts: int,
    deadline: float,
    limit: int,
    sent: list[tuple[int, int]] | None = None,
) -> str:
    """Login, one read command, logout (each try); runs in a worker thread."""
    if command not in IPMI_REQUESTS or command not in READERS:
        raise RequestRefused(f"not an IPMI read command: {str(command)[:60]}")
    if suite not in NATIVE_CIPHERS:
        raise NativeFailed(
            "error",
            f"cipher suite {suite} needs ipmitool: the built-in IPMI client offers suites 3 and 17",
        )
    from pyghmi import exceptions as pyghmi_exc

    cls = _session_classes()[suite]
    last = NativeFailed("timeout", "no answer from the BMC")
    for _try in range(max(1, attempts)):
        if time.monotonic() >= deadline:
            break
        sess = None
        try:
            try:
                sess = cls(
                    bmc=host, userid=user, password=password, port=port,
                    privlevel=_USER_PRIVILEGE, keepalive=False,
                )  # fmt: skip
            except pyghmi_exc.IpmiException as exc:
                first = exc.args[0] if exc.args else None  # None: pyghmi had no answer
                raise _login_failure("" if first is None else str(first)) from None
            except OSError:
                raise NativeFailed("error", "the BMC's address could not be resolved") from None
            got = _negotiated_suite(sess)
            if got != suite:
                raise NativeFailed(
                    "error", "the BMC does not offer this cipher suite (choose another one)"
                )
            guard = _Guard(sess, command)
            try:
                return READERS[command](guard, limit)
            finally:
                if sent is not None:
                    sent.extend(guard.sent)
        except NativeFailed as exc:
            if exc.status != "timeout":
                raise
            last = exc  # no answer: the next try, while the budget lasts
        except RequestRefused:
            raise
        except Exception as exc:  # noqa: BLE001 - never pyghmi's text (see the module text)
            raise NativeFailed(
                "error", f"the BMC's answer could not be read ({type(exc).__name__})"
            ) from None
        finally:
            if sess is not None:
                _logout(sess)
            _forget(cls, host, user, password, port)
    raise last


def _logout(sess: Any) -> None:
    try:
        if getattr(sess, "logged", 0):
            sess.logout()
    except Exception:  # noqa: BLE001 - the BMC drops an idle session on its own (60 s)
        pass


def _forget(cls: type, host: str, user: str, password: str, port: int) -> None:
    """pyghmi 1.6.20 files a session being opened under (host, user, password, port, kg) as
    text but removes it under the encoded bytes, so the entry stays and the next login with the
    same values gets the old, closed session object. Removed here after every try (this also
    drops the password from that table)."""
    try:
        cls.initting_sessions.pop((host, user, password, port, None), None)
    except Exception:  # noqa: BLE001 - another pyghmi release may keep no such table
        pass


# ------------------------------------------------------------------ the bounded thread pool
_EXECUTOR: concurrent.futures.ThreadPoolExecutor | None = None
_EXECUTOR_SIZE = 0
_TARGET_LOCKS: weakref.WeakValueDictionary[tuple[str, int], asyncio.Lock] = (
    weakref.WeakValueDictionary()
)


def _executor(size: int) -> concurrent.futures.ThreadPoolExecutor:
    global _EXECUTOR, _EXECUTOR_SIZE
    size = max(1, int(size))
    if _EXECUTOR is None or _EXECUTOR_SIZE != size:
        old = _EXECUTOR
        _EXECUTOR = concurrent.futures.ThreadPoolExecutor(size, thread_name_prefix="netmon-ipmi")
        _EXECUTOR_SIZE = size
        if old is not None:
            old.shutdown(wait=False)  # running reads finish; new ones use the new pool
    return _EXECUTOR


def _target_lock(host: str, port: int) -> asyncio.Lock:
    key = (host.lower(), int(port))
    lock = _TARGET_LOCKS.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _TARGET_LOCKS[key] = lock
    return lock


async def run(
    command: str,
    host: str,
    secret: Mapping[str, Any],
    *,
    timeout_s: float,
    retries: int,
    max_threads: int,
    semaphore: asyncio.Semaphore,
    limit: int,
    sent: list[tuple[int, int]] | None = None,
) -> str:
    """One read on the thread pool: the target's lock, then a slot of the shared cap; both are
    given back when the thread ends (not when the budget ends)."""
    raw = secret.get("cipher_suite")
    suite = 17 if raw is None else int(raw)
    port = int(secret.get("port") or 623)
    budget = float(timeout_s) * (int(retries) + 1) + BUDGET_MARGIN_S
    lock = _target_lock(host, port)
    t0 = time.monotonic()
    try:
        await asyncio.wait_for(lock.acquire(), budget)
    except TimeoutError:
        raise NativeFailed("timeout", f"no answer within {budget:g} s") from None
    try:
        await asyncio.wait_for(semaphore.acquire(), max(0.1, budget - (time.monotonic() - t0)))
    except BaseException as exc:
        lock.release()
        if isinstance(exc, TimeoutError):
            raise NativeFailed("timeout", f"no answer within {budget:g} s") from None
        raise
    deadline = t0 + budget
    loop = asyncio.get_running_loop()
    job = functools.partial(
        read_blocking, command, host, port, str(secret.get("username") or ""),
        str(secret.get("password") or ""), suite, attempts=int(retries) + 1,
        deadline=deadline, limit=limit, sent=sent,
    )  # fmt: skip
    try:
        fut = loop.run_in_executor(_executor(max_threads), job)
    except BaseException:
        semaphore.release()
        lock.release()
        raise

    def _done(f: asyncio.Future[str]) -> None:
        semaphore.release()
        lock.release()
        if not f.cancelled():
            f.exception()  # retrieved (a late failure after the budget is not an error)

    fut.add_done_callback(_done)
    try:
        return await asyncio.wait_for(asyncio.shield(fut), max(0.1, deadline - time.monotonic()))
    except TimeoutError:
        raise NativeFailed("timeout", f"no answer within {budget:g} s") from None
