"""[infra-S6] S6-02 kind `probe` (R1, user-authorable; source `http`, sensor type `app_probe`;
architecture § IT.11.3).

Always to the **bound device's own host** (as `http_get`); **no credential is ever sent** by a
probe. `mode`:

- `tcp` (`port`): `connect_ms`;
- `tls_cert` (`port`, `starttls: none | smtp`): `subject_cn`, `issuer_cn`, `not_after`,
  `days_left`, `san`, `sha256`, `chain_ok`, `name_ok`;
- `smtp` (`port`, `starttls: bool`, default true): `banner_ok`, `banner_ms`, `capabilities`,
  `starttls_offered`, `tls_ok`, plus the `tls_cert` fields when TLS ran;
- `ldap_rootdse` (`port`, `security: ldaps | starttls | none`): `defaultNamingContext`,
  `dnsHostName`, `supportedLDAPVersion`, `currentTime`;
- `dns` (`name`, `rtype: A | AAAA | MX | SRV | TXT | CNAME`): `rcode`, `answers`, `ms`.

`port` (and `dns`'s `name`) may be `{param: key}`. Each probe is checked against the egress
rules at request time (here) and again at its connect; it is bounded by
`infra_probe_timeout_s` (and the query's own timeout). Protocol failures are query results
(`error` / `timeout`), never stored server text (NL-3). The executor runs on whatever session
the `http` source opened (the `http_get` session): it uses only the device, never the session's
HTTP client or its credential."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Mapping
from typing import Any

from netmon.infra.collector.interface import ExecCtx, QueryResult, ResolvedQuery, clip_cell
from netmon.infra.kinds.base import (
    PARAM_KEY_RE,
    KindFieldError,
    ValidatedFields,
    int_in,
    is_int,
    join,
    known_keys,
    mapping,
    param_ref,
)

SOURCE = "http"
MODES = ("tcp", "tls_cert", "smtp", "ldap_rootdse", "dns")
KEYS = ("mode", "port", "starttls", "security", "name", "rtype", "vhost")
MODE_KEYS: dict[str, tuple[str, ...]] = {
    "tcp": ("port",),
    "tls_cert": ("port", "starttls", "vhost"),  # [infra-S7] vhost: SNI + name check only
    "smtp": ("port", "starttls"),
    "ldap_rootdse": ("port", "security"),
    "dns": ("name", "rtype"),
}
TLS_FIELDS = ("subject_cn", "issuer_cn", "not_after", "days_left", "san", "sha256", "chain_ok",
              "name_ok")  # fmt: skip
ROWS: dict[str, tuple[str, ...]] = {
    "tcp": ("connect_ms",),
    "tls_cert": TLS_FIELDS,
    "smtp": ("banner_ok", "banner_ms", "capabilities", "starttls_offered", "tls_ok", *TLS_FIELDS),
    "ldap_rootdse": ("defaultNamingContext", "dnsHostName", "supportedLDAPVersion", "currentTime"),
    "dns": ("rcode", "answers", "ms"),
}
DEFAULT_PORT = {"ldap_rootdse": {"ldaps": 636, "starttls": 389, "none": 389}}
RTYPES = ("A", "AAAA", "MX", "SRV", "TXT", "CNAME")
LDAP_SECURITIES = ("ldaps", "starttls", "none")


def _port(v: Any, path: str, params: list[tuple[str, str, tuple[str, ...]]]) -> Any:
    ref = param_ref(v)
    if ref is not None:
        if not PARAM_KEY_RE.match(ref):
            raise KindFieldError(path, f"invalid value: invalid parameter name: {ref}")
        params.append(("port", ref, ("integer",)))
        return {"param": ref}
    return int_in(v, path, 1, 65535)


def validate_fields(fields: Mapping[str, Any], path: str) -> ValidatedFields:
    from netmon.infra.probe import dns as pdns

    d = mapping(fields, path)
    known_keys(d, path, KEYS)
    if "mode" not in d:
        raise KindFieldError(path, "missing key: mode")
    mode = d["mode"]
    if mode not in MODES:
        raise KindFieldError(
            join(path, "mode"), f"invalid value: must be one of {', '.join(MODES)}"
        )
    for k in d:
        if k != "mode" and k not in MODE_KEYS[mode]:
            raise KindFieldError(join(path, k), f"invalid value: not a field of mode {mode}")
    params: list[tuple[str, str, tuple[str, ...]]] = []
    out: dict[str, Any] = {"mode": mode}
    if mode == "ldap_rootdse":
        sec = d.get("security", "ldaps")
        if sec not in LDAP_SECURITIES:
            raise KindFieldError(
                join(path, "security"),
                f"invalid value: must be one of {', '.join(LDAP_SECURITIES)}",
            )
        out["security"] = sec
        out["port"] = _port(d.get("port", DEFAULT_PORT[mode][sec]), join(path, "port"), params)
    elif mode == "dns":
        for k in ("name", "rtype"):
            if k not in d:
                raise KindFieldError(path, f"missing key: {k}")
        name = d["name"]
        ref = param_ref(name)
        if ref is not None:
            if not PARAM_KEY_RE.match(ref):
                raise KindFieldError(
                    join(path, "name"), f"invalid value: invalid parameter name: {ref}"
                )
            params.append(("name", ref, ("string",)))
            name = {"param": ref}
        elif not pdns.valid_name(name):
            raise KindFieldError(join(path, "name"), "invalid value: not a DNS name")
        if d["rtype"] not in RTYPES:
            raise KindFieldError(
                join(path, "rtype"), f"invalid value: must be one of {', '.join(RTYPES)}"
            )
        out.update(name=name, rtype=d["rtype"])
    else:
        if "port" not in d:
            raise KindFieldError(path, "missing key: port")
        port = d["port"]
        if port is None and mode == "tls_cert" and d.get("vhost") is not None:
            port = 443  # [infra-S7] an empty item port (a web application's) = https's
        out["port"] = _port(port, join(path, "port"), params)
        if mode == "tls_cert":
            st = d.get("starttls", "none")
            if st not in ("none", "smtp"):
                raise KindFieldError(
                    join(path, "starttls"), "invalid value: must be one of none, smtp"
                )
            out["starttls"] = st
            if d.get("vhost") is not None:  # [infra-S7] present only when set
                from netmon.infra.kinds import http_get

                if st != "none":
                    raise KindFieldError(join(path, "vhost"), "vhost needs starttls: none")
                out["vhost"] = http_get._vhost(d["vhost"], join(path, "vhost"), params)  # noqa: SLF001
        elif mode == "smtp":
            st = d.get("starttls", True)
            if not isinstance(st, bool):
                raise KindFieldError(join(path, "starttls"), "invalid value: must be true or false")
            out["starttls"] = st
    return ValidatedFields(
        fields=out,
        row_fields=ROWS[mode],
        params_used=tuple(dict.fromkeys(k for _p, k, _t in params)),
        param_fields=tuple(params),
    )


def _result(q: ResolvedQuery, started: float, status: str, rows: list | None = None,
            message: str | None = None) -> QueryResult:  # fmt: skip
    return QueryResult(
        q.query_id,
        q.binding_id,
        status,  # type: ignore[arg-type]
        rows=rows or [],
        message=message,
        duration_ms=int((time.perf_counter() - started) * 1000),
    )


async def _run(host: str, f: Mapping[str, Any], timeout: float, max_bytes: int) -> dict[str, Any]:
    from netmon.infra.probe import dns as pdns
    from netmon.infra.probe import rootdse, smtp, tcp, tls_cert

    mode = f["mode"]
    if mode == "dns":
        return await pdns.probe(host, str(f["name"]), str(f["rtype"]), timeout, max_bytes)
    port = int(f["port"])
    await tcp.addresses(host, port, timeout=timeout)  # request time (NL-2)
    if mode == "tcp":
        conn = await tcp.connect(host, port, timeout)
        await conn.close()
        return {"connect_ms": conn.connect_ms}
    if mode == "smtp":
        return await smtp.probe(host, port, starttls=bool(f.get("starttls", True)),
                                timeout=timeout, max_bytes=max_bytes)  # fmt: skip
    if mode == "ldap_rootdse":
        return await rootdse.probe(host, port, str(f.get("security") or "ldaps"), timeout)
    # tls_cert
    # [infra-S7] `vhost`: the SNI and the name the certificate is checked against; the
    # connection still goes only to the device's own (checked) address, the vhost is never resolved
    name = str(f.get("vhost") or host)
    if f.get("starttls") == "smtp":
        chain = await smtp.starttls_chain(host, port, timeout=timeout, max_bytes=max_bytes)
    else:
        conn = await tcp.connect(host, port, timeout)
        try:
            chain = await tls_cert.handshake(conn, name, timeout)
        finally:
            await conn.close()
    return await tls_cert.fields_async(chain, name)


def _resolved(f: Mapping[str, Any]) -> str | None:
    """Why the substituted fields cannot be sent (None: they can)."""
    mode = f.get("mode")
    if mode not in MODES:
        return "unknown mode"
    if mode == "dns":
        from netmon.infra.probe import dns as pdns

        return None if pdns.valid_name(f.get("name")) else "unresolved or invalid name"
    port = f.get("port")
    if not is_int(port) or not 1 <= int(port) <= 65535:
        return "unresolved or invalid port"
    if f.get("vhost") is not None:  # [infra-S7]
        from netmon.infra.kinds import http_get

        try:
            http_get.check_vhost(f.get("vhost"))
        except KindFieldError:
            return "unresolved or invalid vhost"
    return None


async def execute(session: Any, q: ResolvedQuery, ctx: ExecCtx) -> QueryResult:
    from netmon.infra.probe.tcp import ProbeError

    started = time.perf_counter()
    device = getattr(session, "device", None)
    if device is None:
        return _result(q, started, "error", message="session not open")
    why = _resolved(q.fields)
    if why is not None:
        return _result(q, started, "error", message=why)
    timeout = max(0.5, min(float(getattr(ctx, "probe_timeout_s", 10.0)), float(q.timeout_s)))
    try:
        row = await asyncio.wait_for(
            _run(device.host, q.fields, timeout, int(ctx.response_max_bytes)),
            timeout * 3,  # a probe has up to three waits (connect, banner, TLS)
        )
    except TimeoutError:
        return _result(q, started, "timeout", message=f"timed out after {timeout:g} s")
    except ProbeError as exc:
        return _result(q, started, exc.status, message=f"{exc.step}: {exc.message}"[:300])
    fields = ROWS[str(q.fields["mode"])]
    out = {k: clip_cell(row.get(k), ctx.cell_max_chars) for k in fields}
    return _result(q, started, "ok", rows=[out])


def session_factory() -> Any:
    # the `http` source's session (a job may mix http_get and probe queries); the probe uses
    # only its device
    from netmon.infra.kinds.http_get import HttpSession

    return HttpSession()


def describe(fields: Mapping[str, Any]) -> str:
    """`probe smtp :25 (STARTTLS)` — mode and port only (NL-3)."""
    mode = str(fields.get("mode") or "")
    if mode == "dns":
        return f"probe dns {fields.get('rtype')}"
    port = fields.get("port")
    p = (
        f" :{port}"
        if is_int(port)
        else (f" :{{param: {param_ref(port)}}}" if param_ref(port) else "")
    )
    extra = ""
    if mode == "smtp" and fields.get("starttls", True):
        extra = " (STARTTLS)"
    elif mode == "tls_cert" and fields.get("starttls") == "smtp":
        extra = " (SMTP STARTTLS)"
    elif mode == "ldap_rootdse":
        extra = f" ({fields.get('security') or 'ldaps'})"
    return f"probe {mode}{p}{extra}"


def grant_text(fields: Mapping[str, Any]) -> dict[str, str]:
    return {
        "en": "A probe needs no account: the device's firewall must let this server reach the "
        "probed port (no credential is sent).",
        "he": "בדיקה זו אינה צריכה חשבון: חומת האש של ההתקן צריכה לאפשר לשרת זה להגיע לפורט "
        "הנבדק (לא נשלחים פרטי גישה).",
    }


FIELD_INFO: tuple[dict[str, Any], ...] = tuple(
    {"name": n, "type": t, "required": r, "help": {"en": h, "he": he}}
    for n, t, r, h, he in (
        (
            "mode",
            "enum",
            True,
            "tcp, tls_cert, smtp, ldap_rootdse or dns",
            "tcp, tls_cert, smtp, ldap_rootdse או dns",
        ),
        ("port", "integer", False, "port on the device (not for dns)", "פורט בהתקן (לא עבור dns)"),
        (
            "starttls",
            "string",
            False,
            "tls_cert: none or smtp; smtp: true or false",
            "tls_cert: none או smtp; smtp: true או false",
        ),
        (
            "security",
            "enum",
            False,
            "ldap_rootdse: ldaps, starttls or none",
            "ldap_rootdse: ldaps, starttls או none",
        ),
        ("name", "string", False, "dns: the name to ask the device", "dns: השם לשאול את ההתקן"),
        (
            "rtype",
            "enum",
            False,
            "dns: A, AAAA, MX, SRV, TXT or CNAME",
            "dns: A, AAAA, MX, SRV, TXT או CNAME",
        ),
    )  # fmt: skip
)
