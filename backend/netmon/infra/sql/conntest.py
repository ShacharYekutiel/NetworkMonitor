"""[infra-S5] S5-04 the `db` connection test (api.md § [infra-S5], `POST /api/connection-profiles
[/{id}]/test` kind `db`; architecture § IT.10.3 / IT.10.4 / IT.10.7). **Collector code**: no
database, no runtime (the API branch reads the settings, applies the NL-1 gate before calling
here and refreshes krb5.conf).

Steps `resolve` (the port: the credential's, the SQL Browser's or 1433; the egress-checked
addresses) → `connect` → `tls` (verified / pinned before LOGIN7) → `login` → `about` (the
instance facts: one read on the connection) → `privileges` (`privileges.check`; `ok` also with
excess rights). Reads only; nothing is stored, never pins, never accepts.

Returns `(ok, body)`: the 200 body, or the 502 details `{step, steps, certificate_sha256, reason,
message_l10n, message}` with a reason of `REASONS` (or None). NL-3: no message holds the
password, a connection string or a statement text."""

from __future__ import annotations

import logging
import time
from collections.abc import Mapping
from typing import Any

from netmon.infra.collector.interface import CollectFailure, DeviceRef
from netmon.infra.kinds import sql_query
from netmon.infra.sql import client, privileges
from netmon.infra.sql import session as S
from netmon.infra.sql.client import SqlError
from netmon.infra.sql.tls import TlsPolicy, TlsRefused, check_policy
from netmon.infra.winrm import kerberos

log = logging.getLogger("netmon.infra.sql")

STEPS = ("resolve", "connect", "tls", "login", "about", "privileges")
L10n = dict[str, str]

# the instance facts (IT.10.8 `about`): SERVERPROPERTY, one row, the columns B6's writer reads
ABOUT = (
    "SELECT CAST(SERVERPROPERTY('ProductVersion') AS nvarchar(128)) AS product_version, "
    "CAST(SERVERPROPERTY('ProductLevel') AS nvarchar(128)) AS product_level, "
    "CAST(SERVERPROPERTY('Edition') AS nvarchar(128)) AS edition, "
    "CAST(SERVERPROPERTY('EngineEdition') AS int) AS engine_edition, "
    "CAST(SERVERPROPERTY('InstanceName') AS nvarchar(128)) AS instance_name, "
    "CAST(SERVERPROPERTY('MachineName') AS nvarchar(128)) AS machine_name, "
    "CAST(SERVERPROPERTY('IsClustered') AS int) AS is_clustered, "
    "CAST(SERVERPROPERTY('IsHadrEnabled') AS int) AS is_hadr_enabled"
)
HOST = "SELECT host_platform FROM sys.dm_os_host_info"  # 2017 and later; older → Windows

REASONS: dict[str, L10n] = {
    "encryption_required": {
        "en": "The server does not encrypt the connection; NetworkMonitor never sends a login "
        "unencrypted. Turn on encryption (a certificate) on the SQL Server",
        "he": "השרת אינו מצפין את החיבור; NetworkMonitor לעולם אינו שולח כניסה ללא הצפנה. "
        "יש להפעיל הצפנה (תעודה) ב-SQL Server",
    },
    "strict_not_supported": {
        "en": "Strict (TDS 8) encryption is not supported yet; use mandatory encryption",
        "he": "הצפנה מחמירה (TDS 8) עדיין אינה נתמכת; יש להשתמש בהצפנה חובה (mandatory)",
    },
    "tls": {
        "en": "The server's certificate was not accepted (not trusted, wrong name, or not the "
        "pinned one); nothing was sent",
        "he": "תעודת השרת לא התקבלה (לא מהימנה, שם שגוי או שאינה התעודה המוצמדת); דבר לא נשלח",
    },
    "login_failed": {
        "en": "The SQL Server refused the login (user name or password, or the account is "
        "disabled or locked)",
        "he": "‏SQL Server דחה את הכניסה (שם משתמש או סיסמה, או שהחשבון מושבת או נעול)",
    },
    "login": {
        "en": "The login did not complete (for example, the default database is not available)",
        "he": "הכניסה לא הושלמה (לדוגמה, מסד הנתונים של ברירת המחדל אינו זמין)",
    },
    "routing_refused": {
        "en": "The server redirected the login to another server; NetworkMonitor does not "
        "follow redirections. Bind the replica directly",
        "he": "השרת הפנה את הכניסה לשרת אחר; NetworkMonitor אינו עוקב אחר הפניות. "
        "יש לקשר ישירות את העותק (replica)",
    },
    "kdc_required_with_sso": {
        "en": "SSO Kerberos is on, so no KDC is looked up in DNS: enter the KDC in the credential",
        "he": "‏Kerberos של SSO פעיל ולכן KDC אינו מאותר ב-DNS: יש להזין את ה-KDC בפרטי הגישה",
    },
    "ntlm_disabled": {
        "en": "NTLM is turned off (setting infra_ntlm_allowed): use SQL or Kerberos authentication",
        "he": "‏NTLM כבוי (ההגדרה infra_ntlm_allowed): יש להשתמש באימות SQL או Kerberos",
    },
    "not_available_here": {
        "en": "The service identity is available only on the native Windows install",
        "he": "זהות השירות זמינה רק בהתקנה הישירה על Windows",
    },
    "ip_address_kerberos": {
        "en": "Kerberos needs the server's DNS name: enter the host name, not an IP address "
        "(or set the SPN host in the credential)",
        "he": "‏Kerberos צריך את שם ה-DNS של השרת: יש להזין שם מארח ולא כתובת IP "
        "(או להגדיר את מארח ה-SPN בפרטי הגישה)",
    },
    "kerberos_not_installed": {
        "en": "Kerberos is not available in this installation",
        "he": "‏Kerberos אינו זמין בהתקנה זו",
    },
    "clock_skew": {
        "en": "The clocks of this server and the KDC differ by more than 5 minutes",
        "he": "השעונים של שרת זה ושל ה-KDC שונים ביותר מ-5 דקות",
    },
    "spn_unknown": {
        "en": "The KDC does not know the SQL Server's service principal (MSSQLSvc/host:port). "
        "The KDC knows a server's service principal under its full DNS name (FQDN) only: "
        "register the device by its full DNS name (FQDN)",
        "he": "ה-KDC אינו מכיר את שם השירות של SQL Server (MSSQLSvc/host:port). ה-KDC מכיר את "
        "שם השירות של שרת לפי שם ה-DNS המלא שלו (FQDN) בלבד: רשמו את ההתקן לפי שם ה-DNS המלא "
        "שלו (FQDN)",
    },
    "kdc_unreachable": {
        "en": "No KDC of the realm answered",
        "he": "אף KDC של התחום לא ענה",
    },
    "realm_unknown": {
        "en": "No KDC is known for the realm",
        "he": "לא ידוע KDC עבור התחום",
    },
    "browser_no_answer": {
        "en": "The SQL Browser (UDP 1434) did not answer: enter the instance's TCP port",
        "he": "‏SQL Browser (UDP 1434) לא ענה: יש להזין את פורט ה-TCP של המופע",
    },
    "instance_not_found": {
        "en": "The SQL Browser does not know this instance, or it has no TCP port",
        "he": "‏SQL Browser אינו מכיר את המופע, או שאין לו פורט TCP",
    },
    "refused": {
        "en": "The connection was refused (or the address is blocked by the egress filter)",
        "he": "החיבור נדחה (או שהכתובת חסומה במסנן התעבורה היוצאת)",
    },
    "unreachable": {
        "en": "The server is not reachable (the name does not resolve or no route)",
        "he": "השרת אינו נגיש (השם אינו מתורגם או שאין נתיב)",
    },
    "timeout": {
        "en": "The server did not answer in time",
        "he": "השרת לא ענה בזמן",
    },
    "not_installed": {
        "en": "The SQL Server collector is not installed in this installation",
        "he": "אוסף הנתונים של SQL Server אינו מותקן בהתקנה זו",
    },
}


def reason_text(reason: str | None) -> L10n | None:
    return dict(REASONS[reason]) if reason in REASONS else None


def _ms(t0: float) -> int:
    return int((time.monotonic() - t0) * 1000)


def _int(v: Any) -> int | None:
    try:
        return int(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def about_of(row: Mapping[str, Any], host_os: str | None) -> dict[str, Any]:
    """api.md `SqlAbout` from the `about` row (and `host_platform`)."""
    return {
        "product_version": str(row.get("product_version") or ""),
        "product_level": row.get("product_level"),
        "edition": str(row.get("edition") or ""),
        "engine_edition": _int(row.get("engine_edition")) or 0,
        "host_os": host_os if host_os in ("Windows", "Linux") else None,
        "instance_name": row.get("instance_name"),
        "clustered": bool(_int(row.get("is_clustered"))),
        "hadr": bool(_int(row.get("is_hadr_enabled"))),
        "encryption": "mandatory",
    }


def _read_about(conn: client.Connection, limits: S.SqlLimits, login: str | None) -> dict[str, Any]:
    san = S.sanitizer(login)
    conn.batch(S.settings_batch(limits), san)
    sql_query.check(ABOUT)
    names, rows, _ = conn.query(ABOUT, 1, san)
    if not rows:
        raise SqlError("about", "", "the server returned no instance facts")
    row = dict(zip(names, rows[0], strict=False))
    host_os: str | None = None
    try:
        sql_query.check(HOST)
        hn, hr, _ = conn.query(HOST, 1, san)
        if hr:
            host_os = str(dict(zip(hn, hr[0], strict=False)).get("host_platform") or "") or None
    except SqlError:
        host_os = "Windows"  # sys.dm_os_host_info is 2017+; before that only Windows existed
    return about_of(row, host_os)


async def run(
    host: str,
    secret: Mapping[str, Any],
    limits: S.SqlLimits,
    *,
    protection_on: bool = True,
    kdc_required_with_sso: bool = False,
) -> tuple[bool, dict[str, Any]]:
    """`secret`: the plaintext credential the API built under the NL-1 gate (the request's port /
    instance already merged); `limits`: the installation's settings."""
    from netmon.infra.privileges import state as pstate

    s = dict(secret)
    steps: list[dict[str, Any]] = []
    t_all = time.monotonic()
    fp: str | None = None
    port: int | None = int(s["port"]) if s.get("port") else None

    def ok(step: str, detail: str, t0: float) -> None:
        steps.append({"step": step, "ok": True, "detail": detail[:300], "ms": _ms(t0)})

    def fail(
        step: str,
        reason: str | None,
        message: str,
        *,
        t0: float | None = None,
        krb: dict[str, Any] | None = None,
    ) -> tuple[bool, dict[str, Any]]:
        """[infra-owner §8] `t0`: the failing step's start (its `ms`; 0 for a refusal before
        any network step); `krb`: api.md `KerberosFailure` — MIT's own text in the step's
        detail, its cause's text in `message_l10n`. Every failure is logged (sanitised: the
        messages never hold the password, NL-3)."""
        detail = kerberos.with_gss(message, (krb or {}).get("gss"))
        done = {x["step"]: x for x in steps}
        done[step] = {
            "step": step, "ok": False, "detail": detail[: 500 if krb else 300],
            "ms": _ms(t0) if t0 is not None else 0,
        }  # fmt: skip
        out = [done.get(x) or {"step": x, "ok": False, "detail": "not run", "ms": 0} for x in STEPS]
        reason = reason if reason in REASONS else None
        log.warning(
            "SQL Server connection test of %s:%s failed at %s (reason %s%s): %s",
            host, port or S.DEFAULT_PORT, step, reason,
            f", Kerberos cause {krb['cause']}" if krb else "", detail[:500],
        )  # fmt: skip
        return False, {
            "step": step,
            "steps": out,
            "certificate_sha256": fp,
            "reason": reason,
            "message_l10n": dict(krb["message_l10n"]) if krb else reason_text(reason),
            "kerberos": krb,
            "message": f"SQL Server test failed at {step}: {detail}"[:500],
        }

    # no network yet: the installation, the encryption mode, the method and its rules
    try:
        client.load()
    except CollectFailure as exc:
        return fail("connect", "not_installed", str(exc))
    try:
        check_policy(TlsPolicy.from_secret(host, s))
    except TlsRefused as exc:
        return fail("tls", exc.reason, exc.message)
    try:
        S.login_params(host, s, limits, port or S.DEFAULT_PORT)
    except SqlError as exc:
        step = "resolve" if exc.reason == "ip_address_kerberos" else "login"
        return fail(step, exc.reason, exc.message)
    if kdc_required_with_sso:
        return fail(
            "login",
            "kdc_required_with_sso",
            "SSO Kerberos is on, so no KDC is looked up in DNS: enter the KDC in the credential",
        )
    # resolve (the Browser, then the egress-checked addresses)
    t0 = time.monotonic()
    try:
        target = await S.resolve_target(host, s, limits)
    except SqlError as exc:
        step = exc.step if exc.step in STEPS else "resolve"
        return fail(step, exc.reason, exc.message, t0=t0)
    port = target.port
    ok("resolve", f"{host}:{port} ({len(target.addresses)} address(es))", t0)
    # connect → tls → login (one connection; the addresses checked again at connect)
    t0 = time.monotonic()
    try:
        conn, target, addr, tried = await S.open_connection(host, s, limits, target=target)
    except SqlError as exc:
        fp = exc.cert_sha256
        step = exc.step if exc.step in STEPS else "connect"
        if step in ("tls", "login"):
            ok("connect", f"{host}:{port}", t0)
        if step == "login":
            ok("tls", "verified" if fp is None else f"sha256 {fp}", t0)
        return fail(step, exc.reason, exc.message, t0=t0, krb=exc.kerberos)
    fp = conn.cert_sha256
    ok("connect", f"{host}:{port}", t0)
    ok("tls", f"sha256 {fp}", t0)
    ok("login", str(s.get("auth") or "sql"), t0)
    # about
    t0 = time.monotonic()
    try:
        about = await client.in_thread(_read_about, conn, limits, s.get("username"))
    except SqlError as exc:
        await client.in_thread(conn.close)
        return fail("about", None, S.error_text(exc), t0=t0)
    ok("about", f"{about['product_version']} {about['edition']}".strip(), t0)
    # privileges: on the same connection (one login per test); further batches of databases
    # open their own, to the same checked target
    t0 = time.monotonic()
    sess = S.SqlSession()
    sess.device = DeviceRef(0, host, host)
    sess._secret = s  # noqa: SLF001 - the test's own session, never pooled
    sess.target = target
    sess.limits = limits
    sess._ready = (S.CREDENTIAL, conn)  # noqa: SLF001 - handed over; privileges.check closes it
    rep = await privileges.check(sess)
    ok("privileges", rep["state"], t0)
    return True, {
        "ok": True,
        "kind": "db",
        "host": host,
        "port": port,
        "ms": _ms(t_all),
        "steps": steps,
        "about": about,
        "privileges": {**rep, "blocking": pstate.blocking(rep, None, protection_on)},
        "certificate_sha256": fp,
        "address_tried": tried,
    }
