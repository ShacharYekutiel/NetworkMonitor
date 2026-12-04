"""[infra-S5] S5-Q0 — the TDS stub's SSPI path (integrated authentication in LOGIN7).

Acceptors:
- **Kerberos** (raw krb5 or SPNEGO carrying krb5): python-gssapi with the stub's keytab
  (``Credentials(usage="accept", store={"keytab": ...})``: per stub, no process environment). The
  keytab comes from the MIT KDC sim (``tests/sim/kdc``) with ``MSSQLSvc/<name>:<port>``.
- **NTLM** (raw NTLMSSP): pyspnego's acceptor. It reads its account store only from the process-wide
  ``NTLM_USER_FILE`` (``spnego/_ntlm.py`` at the AUTHENTICATE step), so each step runs with that
  variable set to this stub's store under a module lock and restored afterwards. The store holds
  the NT hash of the stub's per-run password only (smbpasswd format, 0600).

What the client asked for is read from the tokens themselves, before any acceptor runs, so it is
known even when acceptance fails: the Kerberos ticket's service principal (``sname@realm``, in
clear in the AP-REQ) and the NTLM AUTHENTICATE message's ``MsvAvTargetName``, user and domain.
"""

from __future__ import annotations

import os
import struct
import threading
from pathlib import Path
from typing import Any

SPNEGO_OID = bytes.fromhex("06062b0601050502")
KRB5_OID = bytes.fromhex("06092a864886f712010202")
NTLMSSP = b"NTLMSSP\x00"
_NTLM_ENV_LOCK = threading.Lock()


class SspiError(Exception):
    """Acceptance failed; ``reason`` is short and never holds a secret."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def mechanism(token: bytes) -> str:
    """``ntlm`` | ``krb5`` | ``spnego-krb5`` | ``spnego-ntlm`` | ``spnego`` | ``unknown``."""
    if token.startswith(NTLMSSP):
        return "ntlm"
    if token[:1] == b"\x60":
        head = token[:24]
        if SPNEGO_OID in head:
            if NTLMSSP in token:
                return "spnego-ntlm"
            return "spnego-krb5" if KRB5_OID in token else "spnego"
        if KRB5_OID in head:
            return "krb5"
    return "unknown"


# ------------------------------------------------------------------ DER (just enough for a Ticket)
def _tlv(buf: bytes, i: int) -> tuple[int, int, int]:
    """(tag, content start, content end) of the TLV at ``i``."""
    tag = buf[i]
    n = buf[i + 1]
    j = i + 2
    if n & 0x80:
        k = n & 0x7F
        if k == 0 or k > 4:
            raise ValueError("length")
        n = int.from_bytes(buf[j : j + k], "big")
        j += k
    if j + n > len(buf):
        raise ValueError("truncated")
    return tag, j, j + n


def _children(buf: bytes, start: int, end: int) -> dict[int, tuple[int, int]]:
    out: dict[int, tuple[int, int]] = {}
    i = start
    while i < end:
        tag, s, e = _tlv(buf, i)
        out[tag] = (s, e)
        i = e
    return out


def _ticket_at(buf: bytes, i: int) -> str | None:
    tag, s, e = _tlv(buf, i)  # [APPLICATION 1] Ticket
    if tag != 0x61:
        return None
    seq_tag, ss, se = _tlv(buf, s)
    if seq_tag != 0x30:
        return None
    f = _children(buf, ss, se)
    if 0xA0 not in f or 0xA1 not in f or 0xA2 not in f:
        return None
    vno_tag, vs, ve = _tlv(buf, f[0xA0][0])
    if vno_tag != 0x02 or buf[vs:ve] != b"\x05":
        return None
    r_tag, rs, re_ = _tlv(buf, f[0xA1][0])
    realm = buf[rs:re_].decode("ascii", "replace")
    pn_tag, ps, pe = _tlv(buf, f[0xA2][0])  # PrincipalName SEQUENCE
    pf = _children(buf, ps, pe)
    l_tag, ls, le = _tlv(buf, pf[0xA1][0])  # SEQUENCE OF GeneralString
    names = []
    i2 = ls
    while i2 < le:
        _, ns, ne = _tlv(buf, i2)
        names.append(buf[ns:ne].decode("ascii", "replace"))
        i2 = ne
    return "/".join(names) + "@" + realm


def kerberos_spn(token: bytes) -> str | None:
    """The service principal of the AP-REQ's ticket (``MSSQLSvc/host:port@REALM``), if any."""
    i = token.find(b"\x61")
    while i != -1:
        try:
            found = _ticket_at(token, i)
        except (ValueError, IndexError, KeyError):
            found = None
        if found:
            return found
        i = token.find(b"\x61", i + 1)
    return None


# ------------------------------------------------------------------ NTLM AUTHENTICATE fields
def _ntlm_field(msg: bytes, off: int) -> bytes:
    ln, _, at = struct.unpack_from("<HHI", msg, off)
    return msg[at : at + ln]


def ntlm_facts(token: bytes) -> dict[str, Any]:
    """``message_type``; for AUTHENTICATE also ``user``, ``domain`` and ``target`` (the SPN)."""
    i = token.find(NTLMSSP)
    if i < 0 or len(token) < i + 12:
        return {}
    msg = token[i:]
    mtype = struct.unpack_from("<I", msg, 8)[0]
    out: dict[str, Any] = {"message_type": mtype}
    if mtype != 3 or len(msg) < 64:
        return out
    out["domain"] = _ntlm_field(msg, 28).decode("utf-16-le", "replace")
    out["user"] = _ntlm_field(msg, 36).decode("utf-16-le", "replace")
    nt = _ntlm_field(msg, 20)
    if len(nt) > 44:  # NTLMv2: NTProofStr(16) + header(28) + AV pairs
        j = 44
        while j + 4 <= len(nt):
            av_id, av_len = struct.unpack_from("<HH", nt, j)
            if av_id == 0:
                break
            if av_id == 9:  # MsvAvTargetName
                out["target"] = nt[j + 4 : j + 4 + av_len].decode("utf-16-le", "replace")
            j += 4 + av_len
    return out


# ------------------------------------------------------------------ acceptors
class KerberosAcceptor:
    def __init__(self, keytab: str) -> None:
        import gssapi

        try:
            creds = gssapi.Credentials(usage="accept", store={"keytab": keytab})
            self.ctx = gssapi.SecurityContext(creds=creds, usage="accept")
        except Exception as exc:  # noqa: BLE001 - an unreadable keytab is a refusal
            raise SspiError(f"gss: {type(exc).__name__}") from None
        self._complete = False

    def step(self, token: bytes) -> bytes:
        # the SPNEGO acceptor does not raise on a bad ticket: it returns a reject token and the
        # error surfaces when `complete` is read, so both happen here (a server answers 18452)
        try:
            out = bytes(self.ctx.step(token) or b"")
            self._complete = bool(self.ctx.complete)
        except Exception as exc:  # noqa: BLE001 - any GSS failure is a refusal
            raise SspiError(f"gss: {type(exc).__name__}") from None
        return out

    @property
    def complete(self) -> bool:
        return self._complete

    @property
    def initiator(self) -> str:
        return str(self.ctx.initiator_name)

    @property
    def target(self) -> str | None:
        name = self.ctx.target_name
        return str(name) if name is not None else None


def write_ntlm_store(path: Path, users: list[str], password: str) -> None:
    """smbpasswd-format store, NT hash only (no password on disk), 0600."""
    from spnego._ntlm_raw.crypto import ntowfv1

    nt = ntowfv1(password).hex().upper()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        for user in users:
            f.write(f"{user}:1000:{'0' * 32}:{nt}:[U]:LCT-00000000\n")


class NtlmAcceptor:
    def __init__(self, store: str, hostname: str) -> None:
        self._store = store
        self._hostname = hostname
        self.ctx: Any = None

    def step(self, token: bytes) -> bytes:
        import spnego

        with _NTLM_ENV_LOCK:
            old = os.environ.get("NTLM_USER_FILE")
            os.environ["NTLM_USER_FILE"] = self._store
            try:
                if self.ctx is None:
                    self.ctx = spnego.server(
                        hostname=self._hostname, service="MSSQLSvc", protocol="ntlm"
                    )
                return bytes(self.ctx.step(token) or b"")
            except Exception as exc:  # noqa: BLE001 - a wrong password, a bad message, ...
                raise SspiError(f"ntlm: {type(exc).__name__}") from None
            finally:
                if old is None:
                    os.environ.pop("NTLM_USER_FILE", None)
                else:
                    os.environ["NTLM_USER_FILE"] = old

    @property
    def complete(self) -> bool:
        return bool(self.ctx is not None and self.ctx.complete)

    @property
    def initiator(self) -> str:
        return str(self.ctx.client_principal) if self.complete else ""

    @property
    def target(self) -> str | None:
        return None
