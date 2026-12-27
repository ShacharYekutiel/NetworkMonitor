"""[infra-S3] S3-07 The one `krb5.conf` of the process (architecture § IT.8.3 "One krb5.conf for
the process"): MIT krb5 reads one configuration per process (`KRB5_CONFIG`), so the SSO acceptor
(`auth/kerberos.py`) and the WinRM Kerberos client share the file this module composes.

Rules (network lead's conditions for S3-07):

- With `infra_servers` OFF (or no WinRM Kerberos realm) the file is exactly the SSO text of
  `kerberos_pure.krb5_conf` — byte-identical to the file SSO wrote before this module.
- With it ON, `[libdefaults]` (default_realm included) and every SSO realm stay exactly as SSO
  defines them; WinRM only *adds* `[realms]` and `[domain_realm]` entries.
- A WinRM realm that is also an SSO realm (hotfix 1.9.0.x): SSO's `[libdefaults]` defines no
  `[realms]` at all and turns DNS KDC lookup off, so the realm's `[realms] NAME = { kdc = … }`
  entry IS written from the infra credentials' KDCs (nothing of SSO's is overridden; SSO's lines
  stay byte-identical). No `[domain_realm]` line for SSO's default realm (a host without a
  mapping already uses the default realm); a non-default SSO realm gets its mapping, which SSO
  never writes. Before this, the entry was skipped and the realm had no KDC at all
  (`realm_unknown`) — the common deployment, SSO and the servers in one AD domain, always failed.
- A credential with KDCs but no realm (no `realm`, no `user@REALM`) uses the default realm: with
  SSO its KDCs are bound to SSO's `default_realm`; without SSO the process's own configuration
  keeps deciding (nothing is written for it, as before).
- Without SSO, a WinRM-only file is written with its own `[libdefaults]` (`dns_lookup_kdc =
  true`, `rdns = false`, `dns_canonicalize_hostname = false`, `udp_preference_limit = 0`).
- Written atomically (temporary file + `os.replace`) with the permissions SSO's plain write had
  (default mode under the 0700 run directory); never holds a secret (realm names and KDC hosts
  only); `KRB5_TRACE` is never set.

Process-wide state (like `KRB5_CONFIG` itself): the SSO side calls `write_sso` / `clear_sso`, the
WinRM side `refresh(rt)` (collector settings load, feature change, a winrm credential change).

[infra-S5] The SQL Server `db` credentials with `auth: kerberos` add their realms / KDCs the same
way (architecture § IT.10.4: the KDC rules of IT.8.3), only while `infra_applications` is ON;
every rule above applies to them unchanged ("WinRM realms" below means both kinds).

[infra-S6] A file that carries infra realms (WinRM / db / psrp) also sets `qualify_shortname = ""`
in its one `[libdefaults]` (merged into SSO's section, never a second header): MIT krb5 >= 1.18
would otherwise qualify a short host name with the collector's DNS search domain. The SSO-only
file stays byte-identical.
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import threading
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from netmon.auth import kerberos_pure

log = logging.getLogger("netmon.kerberos_conf")

CONF_NAME = "krb5.conf"
DEFAULT_REALM = ""  # realms_of: KDCs of credentials without a realm (the default realm's)
MAX_KDCS = 8  # per realm in the file (a credential holds at most 4)
# a KDC as written into the file: a DNS name or IPv4 literal, optionally `:port`, or a bracketed
# IPv6 literal with an optional port; nothing that could add a line, a relation or a section
KDC_RE = re.compile(
    r"^(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,62})(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,62}))*"
    r"|\[[0-9A-Fa-f:.]{2,45}\])(?::[0-9]{1,5})?$"
)


@dataclass(frozen=True)
class WinrmRealm:
    name: str  # upper case (kerberos_pure.safe_realm)
    kdcs: tuple[str, ...] = ()


@dataclass(frozen=True)
class Composed:
    text: str
    warnings: tuple[str, ...] = ()
    winrm_realms: tuple[str, ...] = ()  # the realms WinRM added


# ---------------------------------------------------------------- pure
def safe_kdc(host: Any) -> str | None:
    h = str(host or "").strip()
    return h if len(h) <= 261 and KDC_RE.match(h) else None


def merge_realms(realms: Iterable[WinrmRealm]) -> list[WinrmRealm]:
    """One entry per realm name (first-seen order), the KDC lists joined without duplicates."""
    order: dict[str, list[str]] = {}
    for r in realms:
        kdcs = order.setdefault(r.name, [])
        kdcs += [k for k in r.kdcs if k not in kdcs]
    return [WinrmRealm(n, tuple(k[:MAX_KDCS])) for n, k in order.items()]


def realms_of(
    rows: Iterable[Mapping[str, Any]], label: str = "WinRM"
) -> tuple[list[WinrmRealm], list[str]]:
    """The WinRM Kerberos realms of stored `winrm` credentials (plain, non-secret keys only:
    `auth`, `realm`, `username`, `kdc`). Realm: the credential's, else the user's `@REALM`; a
    credential with neither uses the SSO / default realm: its KDCs (if any) are returned under
    the name DEFAULT_REALM ("") and `compose` binds them to SSO's default realm. Unsafe values
    are skipped with a warning (they never reach the file)."""
    out: list[WinrmRealm] = []
    warnings: list[str] = []
    for data in rows:
        if not isinstance(data, Mapping) or data.get("auth") != "kerberos":
            continue
        user = str(data.get("username") or "")
        raw = data.get("realm") or (user.rpartition("@")[2] if "@" in user else "")
        realm = kerberos_pure.safe_realm(str(raw)) if raw else DEFAULT_REALM
        if realm is None:
            warnings.append(
                f"A {label} Kerberos realm is not a valid realm name; it is not written"
            )
            continue
        kdcs: list[str] = []
        for k in data.get("kdc") or []:
            ok = safe_kdc(k)
            if ok is None:
                warnings.append(
                    f"A KDC of realm {realm or 'default'} is not a valid host name; "
                    "it is not written"
                )
            else:
                kdcs.append(ok)
        if realm == DEFAULT_REALM and not kdcs:
            continue  # the default realm, nothing to add (as before)
        out.append(WinrmRealm(realm, tuple(kdcs)))
    return merge_realms(out), warnings


# [infra-S6] a file with infra realms: MIT krb5 >= 1.18 would qualify a short host name with the
# collector's DNS search domain (HTTP/exch01 -> HTTP/exch01.<search domain>); keep it as entered
QUALIFY_SHORTNAME = (
    "    # names are used as entered; Kerberos needs the server's FQDN",
    '    qualify_shortname = ""',
)


def _winrm_libdefaults() -> list[str]:
    return [
        "[libdefaults]",
        "    dns_canonicalize_hostname = false",
        "    rdns = false",
        "    dns_lookup_kdc = true",
        "    dns_lookup_realm = false",
        "    udp_preference_limit = 0",
        *QUALIFY_SHORTNAME,
        "",
    ]


# a profile section header (MIT: `[name]`, spaces inside allowed, a trailing comment allowed)
SECTION_RE = re.compile(r"^\s*\[[^\]]*\]\s*(?:[#;].*)?$")
LIBDEFAULTS_RE = re.compile(r"^\s*\[\s*libdefaults\s*\]\s*(?:[#;].*)?$")
RELATION_RE = re.compile(r"^\s*([A-Za-z0-9_-]+)\s*=")  # a comment line never matches


def _merge_libdefaults(base: str, extra: Sequence[str]) -> str:
    """`extra` appended to `base`'s `[libdefaults]` section (after its last key; never a second
    header), or a new section first when `base` has none. When the section already sets every
    relation of `extra` (e.g. the admin's own `qualify_shortname`), `base` is kept as it is:
    MIT uses the first value, and the file never carries two contradictory lines."""
    lines = base.split("\n")
    start = next((i for i, x in enumerate(lines) if LIBDEFAULTS_RE.match(x)), None)
    if start is None:
        return "\n".join(["[libdefaults]", *extra, ""]) + "\n" + base
    end = next((i for i in range(start + 1, len(lines)) if SECTION_RE.match(lines[i])), len(lines))
    have = {m.group(1) for x in lines[start + 1 : end] if (m := RELATION_RE.match(x))}
    want = {m.group(1) for x in extra if (m := RELATION_RE.match(x))}
    if want and want <= have:
        return base
    while end > start + 1 and not lines[end - 1].strip():
        end -= 1
    return "\n".join([*lines[:end], *extra, *lines[end:]])


def _sections(
    realms: Sequence[WinrmRealm],
    sso_maps: Sequence[tuple[str, str]] = (),
    no_map: Iterable[str] = (),
) -> list[str]:
    """`sso_maps`: SSO realms whose domain lies under an added WinRM realm's domain — their own
    (more specific) mapping is written too, derived from the SSO realm, so a host of the SSO
    domain keeps its realm (MIT takes the longest matching `[domain_realm]` suffix).
    `no_map`: realms written without a `[domain_realm]` line (SSO's default realm)."""
    skip = set(no_map)
    lines = ["[realms]"]
    for r in realms:
        lines.append(f"    {r.name} = {{")
        lines += [f"        kdc = {k}" for k in r.kdcs]
        lines.append("    }")
    maps: list[str] = []
    for r in realms:
        if r.name in skip:
            continue
        domain = r.name.lower()
        maps += [f"    .{domain} = {r.name}", f"    {domain} = {r.name}"]
    for name, parent in sso_maps:
        domain = name.lower()
        maps += [
            f"    # keeps {domain} on {name}: added because WinRM realm {parent} is a parent "
            "domain",
            f"    .{domain} = {name}",
            f"    {domain} = {name}",
        ]
    if maps:
        lines += ["", "[domain_realm]", *maps]
    lines.append("")
    return lines


def sso_under_winrm(sso: Iterable[str], added: Sequence[WinrmRealm]) -> list[tuple[str, str]]:
    """(SSO realm, the WinRM realm whose domain is its parent) for each SSO realm whose domain
    is a sub-domain of an added WinRM realm's domain (the closest parent named)."""
    out = []
    for r in sorted(sso):
        parents = [w.name for w in added if r.lower().endswith("." + w.name.lower())]
        if parents:
            out.append((r, max(parents, key=len)))
    return out


def compose(
    sso_realms: Sequence[str] | None, winrm: Sequence[WinrmRealm], warnings: Sequence[str] = ()
) -> Composed | None:
    """The file text. `sso_realms`: the SSO realms (the first is `default_realm`, as SSO wrote
    it), None while SSO is not running; `winrm`: the WinRM realms (empty while `infra_servers` is
    OFF). None = no file at all (neither side needs one: the process keeps its own config)."""
    warns = list(warnings)
    if sso_realms is None and not winrm:
        return None
    if sso_realms is None:
        # realm-less credentials use the process's own default realm (e.g. /etc/krb5.conf):
        # nothing is written for them, exactly as before
        realms = [r for r in merge_realms(winrm) if r.name != DEFAULT_REALM]
        if not realms:
            return None
        text = "\n".join(_winrm_libdefaults() + _sections(realms))
        return Composed(text, tuple(warns), tuple(r.name for r in realms))
    default = sso_realms[0] if sso_realms else ""
    base = kerberos_pure.krb5_conf(default)  # exactly SSO's text (byte-identical when alone)
    sso = {r for r in (kerberos_pure.safe_realm(x) for x in sso_realms) if r}
    default_realm = kerberos_pure.safe_realm(default) if default else None
    resolved: list[WinrmRealm] = []
    for r in winrm:
        if r.name != DEFAULT_REALM:
            resolved.append(r)
        elif default_realm:  # [hotfix] realm-less credential: SSO's default realm
            resolved.append(WinrmRealm(default_realm, r.kdcs))
        else:
            warns.append(
                "A Kerberos credential lists KDCs but no realm, and Kerberos SSO sets no "
                "default realm: enter the realm in the credential (its KDCs are not written)"
            )
    added: list[WinrmRealm] = []
    for r in merge_realms(resolved):
        if not r.kdcs:  # SSO's [libdefaults] keeps dns_lookup_kdc = false
            warns.append(
                f"WinRM realm {r.name} has no KDC listed and Kerberos SSO turns DNS KDC lookup "
                "off: enter the KDC in the WinRM credential"
            )
            if r.name in sso:
                continue  # nothing to write for it: SSO's own (KDC-less) definition stays
        added.append(r)
    if not added:
        return Composed(base, tuple(warns))
    base = _merge_libdefaults(base, QUALIFY_SHORTNAME)  # [infra-S6] only with infra realms
    others = [r for r in added if r.name not in sso]
    no_map = [default_realm] if default_realm else []
    text = base + "\n" + "\n".join(_sections(added, sso_under_winrm(sso, others), no_map))
    return Composed(text, tuple(warns), tuple(r.name for r in added))


def write_atomic(path: Path, text: str) -> None:
    """Temporary file + `os.replace`: a reader never sees a half-written file. Mode as SSO's
    plain `write_text` (the process default under the 0700 run directory)."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:  # noqa: PTH123 - same mode as write_text
            f.write(text)
        os.replace(tmp, path)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink()


@dataclass
class _State:
    lock: threading.Lock = field(default_factory=threading.Lock)
    run_dir: Path | None = None
    sso_realms: list[str] | None = None
    winrm: list[WinrmRealm] = field(default_factory=list)
    winrm_warnings: list[str] = field(default_factory=list)
    text: str | None = None  # what was last written
    owns_env: bool = False  # KRB5_CONFIG set for a WinRM-only file (SSO sets its own)
    warned: tuple[str, ...] = ()
    pending_warnings: tuple[str, ...] = ()
    started: int = 0  # refresh() generations: the DB read of a newer refresh ...
    applied: int = 0  # ... is never overwritten by an older one finishing later


_state = _State()


def reset() -> None:
    """Tests: forget the process state (the file is left alone). The refresh generations stay
    monotonic: a refresh still running from before the reset (its database read takes longer
    now that the area toggles are gone, [1.11 stage D]) never applies its older read after it."""
    global _state
    gen = _state.started + 1
    _state = _State(started=gen, applied=gen)


def current() -> Composed | None:
    s = _state
    return compose(s.sso_realms, s.winrm, s.winrm_warnings)


def _apply(run_dir: Path, force: bool = False) -> Path | None:
    """Write the composed text when it changed (`force`: always, as SSO's start did); set /
    restore `KRB5_CONFIG`. The caller holds the lock."""
    s = _state
    s.run_dir = run_dir
    comp = compose(s.sso_realms, s.winrm, s.winrm_warnings)
    conf = run_dir / CONF_NAME
    if comp is None:
        if s.owns_env:  # the WinRM-only file is no longer needed: back to the process default
            with contextlib.suppress(OSError):
                conf.unlink()
            if os.environ.get("KRB5_CONFIG") == str(conf):
                os.environ.pop("KRB5_CONFIG", None)
            s.owns_env = False
        s.text = None
        s.pending_warnings = ()
        return None
    run_dir.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(run_dir, 0o700)
    if force or comp.text != s.text or not conf.is_file():
        write_atomic(conf, comp.text)
        s.text = comp.text
    if s.sso_realms is None:
        os.environ["KRB5_CONFIG"] = str(conf)
        s.owns_env = True
    else:
        s.owns_env = False  # SSO's call site sets KRB5_CONFIG / KRB5RCACHEDIR as before
    if comp.warnings != s.warned:
        for w in comp.warnings:
            if w not in s.warned:
                log.warning("krb5.conf: %s", w)
        s.warned = comp.warnings
        s.pending_warnings = comp.warnings
    return conf


def sso_active() -> bool:
    """SSO Kerberos's krb5.conf is in force (its acceptor started and wrote the file): its
    `[libdefaults]` keeps `dns_lookup_kdc = false` for the whole process."""
    return _state.sso_realms is not None


def kdc_required_with_sso(plain: Mapping[str, Any]) -> bool:
    """A winrm credential that uses Kerberos names no KDC while SSO's file is in force: the KDC
    cannot be found (credential warning; test / collection reason `kdc_required_with_sso`)."""
    return (
        (plain.get("auth") or "kerberos") == "kerberos"
        and not [k for k in plain.get("kdc") or [] if str(k).strip()]
        and sso_active()
    )


# ---------------------------------------------------------------- SSO side
def write_sso(run_dir: Path, realms: Sequence[str]) -> Path:
    """SSO acceptor start (sync, in a worker thread): SSO's realms (the first one is the
    `default_realm`) plus whatever WinRM added; returns the file path."""
    with _state.lock:
        _state.sso_realms = [str(r) for r in realms] or [""]
        out = _apply(run_dir, force=True)
    assert out is not None
    return out


def clear_sso() -> None:
    """SSO acceptor stopped: the file keeps only WinRM's realms, or is left as it is when
    WinRM needs none (exactly as before: SSO's stop never touched the file)."""
    with _state.lock:
        if _state.sso_realms is None:
            return
        _state.sso_realms = None
        if _state.winrm and _state.run_dir is not None:
            _apply(_state.run_dir)
        else:
            _state.text = None


# ---------------------------------------------------------------- WinRM side
async def winrm_rows(session: Any) -> list[Mapping[str, Any]]:
    from sqlalchemy import text

    q = text(
        "SELECT data FROM connection_profiles WHERE kind = 'winrm' "
        "UNION ALL SELECT data FROM node_credentials WHERE kind = 'winrm'"
    )
    return [r for r in (await session.execute(q)).scalars().all() if isinstance(r, Mapping)]


async def db_rows(session: Any) -> list[Mapping[str, Any]]:
    """[infra-S5] The stored `db` credentials (their plain keys: `auth`, `realm`, `username`,
    `kdc`; the password stays sealed and is never read here)."""
    from sqlalchemy import text

    q = text(
        "SELECT data FROM connection_profiles WHERE kind = 'db' "
        "UNION ALL SELECT data FROM node_credentials WHERE kind = 'db'"
    )
    return [r for r in (await session.execute(q)).scalars().all() if isinstance(r, Mapping)]


async def psrp_rows(session: Any) -> list[Mapping[str, Any]]:
    """[infra-S6] The stored `psrp` credentials (Kerberos only: no `auth` key stored, so
    `auth: kerberos` is added here; plain keys `realm`, `username`, `kdc` only)."""
    from sqlalchemy import text

    q = text(
        "SELECT data FROM connection_profiles WHERE kind = 'psrp' "
        "UNION ALL SELECT data FROM node_credentials WHERE kind = 'psrp'"
    )
    return [
        {**r, "auth": "kerberos"}
        for r in (await session.execute(q)).scalars().all()
        if isinstance(r, Mapping)
    ]


def mgmt_cmdlets_on(rt: Any) -> bool:
    """[infra-S6] option B: `infra_applications` and `infra_mgmt_cmdlets` both ON."""
    enabled = getattr(getattr(rt, "features", None), "enabled", None)
    return bool(
        enabled is not None and enabled("infra_applications") and enabled("infra_mgmt_cmdlets")
    )


def applications_on(rt: Any) -> bool:
    """[infra-S5] `infra_applications` (the area of the `db` credential kind)."""
    enabled = getattr(getattr(rt, "features", None), "enabled", None)
    return bool(enabled is not None and enabled("infra_applications"))


async def refresh(rt: Any) -> Path | None:
    """Re-read the WinRM Kerberos realms (none while `infra_servers` is OFF) and [infra-S5] the
    SQL Server ones (none while `infra_applications` is OFF), and rewrite the file when its text
    changes. A new warning set is raised as a system event."""
    import asyncio

    from netmon.infra.servers import servers_on

    with _state.lock:  # this refresh's generation, taken before its database read
        _state.started += 1
        gen = _state.started
    realms: list[WinrmRealm] = []
    warnings: list[str] = []
    servers, apps, mgmt = servers_on(rt), applications_on(rt), mgmt_cmdlets_on(rt)
    if servers or apps:
        async with rt.sessionmaker() as session:
            if servers:
                realms, warnings = realms_of(await winrm_rows(session))
            if apps:  # [infra-S5] SQL Server Kerberos credentials
                db_realms, db_warnings = realms_of(await db_rows(session), "SQL Server")
                realms = merge_realms([*realms, *db_realms])
                warnings = [*warnings, *(w for w in db_warnings if w not in warnings)]
            if mgmt:  # [infra-S6] the Exchange management cmdlets (PSRP) credentials
                ps_realms, ps_warnings = realms_of(await psrp_rows(session), "Exchange cmdlets")
                realms = merge_realms([*realms, *ps_realms])
                warnings = [*warnings, *(w for w in ps_warnings if w not in warnings)]
    run_dir = Path(rt.settings.data_dir) / "run"

    def apply() -> tuple[Path | None, tuple[str, ...]]:
        with _state.lock:
            if gen < _state.applied:  # a newer refresh already applied its (newer) read
                return (run_dir / CONF_NAME if _state.text is not None else None), ()
            _state.applied = gen
            unchanged = _state.winrm == realms and _state.winrm_warnings == warnings
            _state.winrm, _state.winrm_warnings = realms, warnings
            if unchanged or (_state.sso_realms is None and not realms and not _state.owns_env):
                # nothing new (or nothing composed before and nothing now): file untouched
                out = run_dir / CONF_NAME if _state.text is not None else None
            else:
                out = _apply(run_dir)
            pending, _state.pending_warnings = _state.pending_warnings, ()
            return out, pending

    out, pending = await asyncio.to_thread(apply)
    if pending:
        from netmon.services import events as events_svc

        await events_svc.write_system_event(
            rt, "Kerberos configuration: " + "; ".join(pending)[:900]
        )
    return out
