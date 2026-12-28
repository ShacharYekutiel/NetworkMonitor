"""[idea-S9] Shared credential accounts: one login (username + write-only password) used by
connection profiles of several protocols (`winrm`, `ldap`, `psrp`, `db`).

A profile that uses an account carries `account_id` in its (clear) data and a sealed COPY of the
account's username / password in its own secret fields. Every reader of profiles (the collector's
handles, the tests, the AD import, the older release after a downgrade) therefore reads the
profile exactly as before. The copy is refreshed in the same transaction as every change of the
account (`propagate`), so changing the password once changes it for every profile; the profile's
data changes, so its sessions reopen and its authentication back-off is cleared, as after an
edit of the profile itself.

Only the login is shared. Everything else (auth method, transport, port, TLS trust, realm / KDC,
LDAP hosts, DB instance) stays per profile, and each profile keeps its own Test: every protocol is
tested separately.

Secrets: the password is never returned, logged, audited (masked "***"), exported or put in an
event. The username is masked in the audit as for the infra kinds (`username_enc`).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy import text

from netmon.infra import credentials as cr

ACCOUNT_KINDS = (cr.WINRM, cr.LDAP, cr.PSRP, cr.DB)
OWNER = "credential_account"
ACCOUNT_FIELDS = ("password",)
LOC = ("body", "credentials", "account_id")

# the authentication methods that log in with a username and a password (an account cannot
# stand in for a keytab-only, certificate, service-identity or login-settings credential)
PASSWORD_AUTHS: dict[str, tuple[str, ...]] = {
    cr.WINRM: ("kerberos", "ntlm", "basic"),
    cr.DB: ("sql", "kerberos", "ntlm"),
}


def owner(account_id: int | None) -> str:
    return f"{OWNER}:{account_id}"


def seal(plain: Mapping[str, Any], account_id: int) -> dict[str, Any]:
    return cr.seal(
        {"username": plain.get("username"), "password": plain.get("password")}, owner(account_id)
    )


def open_login(stored: Any, account_id: int) -> tuple[dict[str, Any], bool]:
    """(plaintext {username, password}, unreadable)."""
    plain, bad = cr.open_data(stored, owner(account_id))
    return {"username": plain.get("username"), "password": plain.get("password")}, bad


def out(row: Any, used_by: list[dict[str, Any]]) -> dict[str, Any]:
    """API shape: the password is never returned (`password: null`, `password_set`)."""
    from netmon.services.serialize import iso

    plain, bad = open_login(row.data, row.id)
    return {
        "id": row.id,
        "name": row.name,
        "description": row.description or "",
        "username": plain.get("username"),
        "password": None,
        "password_set": bool(plain.get("password")),
        "credentials_unreadable": bad,
        "used_by": used_by,
        "created_at": iso(getattr(row, "created_at", None)),
        "updated_at": iso(getattr(row, "updated_at", None)),
    }


def audit_values(row: Any) -> dict[str, Any]:
    """For the audit diff: the username under an `_enc` name and the password, both "***"."""
    plain, _bad = open_login(row.data, row.id)
    return {
        "name": row.name,
        "description": row.description or "",
        "username_enc": plain.get("username"),
        "password": plain.get("password"),
    }


SECRET_KEYS = ("password", "password_enc", "username_enc")


# ---------------------------------------------------------------- profiles that use an account
async def profiles_using(session: Any, account_id: int) -> list[Any]:
    rows = (
        await session.execute(
            text(
                "SELECT id, kind, name FROM connection_profiles "
                "WHERE kind = ANY(:k) AND data->'account_id' = to_jsonb(CAST(:a AS integer)) "
                "ORDER BY lower(name), id"
            ),
            {"k": list(ACCOUNT_KINDS), "a": int(account_id)},
        )
    ).all()
    return list(rows)


async def used_by(session: Any, account_id: int) -> list[dict[str, Any]]:
    return [
        {"id": r.id, "kind": r.kind, "name": r.name}
        for r in await profiles_using(session, account_id)
    ]


async def used_by_all(session: Any) -> dict[int, list[dict[str, Any]]]:
    rows = (
        await session.execute(
            text(
                "SELECT id, kind, name, (data->>'account_id')::integer AS a "
                "FROM connection_profiles WHERE kind = ANY(:k) AND data ? 'account_id' "
                "AND jsonb_typeof(data->'account_id') = 'number' ORDER BY lower(name), id"
            ),
            {"k": list(ACCOUNT_KINDS)},
        )
    ).all()
    out_: dict[int, list[dict[str, Any]]] = {}
    for r in rows:
        out_.setdefault(int(r.a), []).append({"id": r.id, "kind": r.kind, "name": r.name})
    return out_


def account_of(stored_plain: Mapping[str, Any] | None) -> int | None:
    v = (stored_plain or {}).get("account_id")
    return v if isinstance(v, int) and not isinstance(v, bool) else None


# ---------------------------------------------------------------- binding a profile's input
def _bad(msg: str, code: str = "validation_error") -> Exception:
    from netmon.api.errors import ApiError

    return ApiError(
        422,
        code,
        msg if code != "validation_error" else "Request validation failed",
        [{"loc": list(LOC), "msg": msg}],
    )


async def expand(
    session: Any, kind: str, raw: Any, stored_plain: Mapping[str, Any] | None
) -> tuple[Any, int | None]:
    """A profile's incoming `credentials` dict -> (the dict the kind's own input model reads,
    the account the profile uses afterwards or None).

    `account_id` absent keeps the stored choice; a number takes that account; null detaches
    (the profile keeps the login it was given last, as its own). While an account is used the
    login comes from it: a typed `username` / `password` is refused."""
    if not isinstance(raw, dict):
        return raw, account_of(stored_plain)
    raw = dict(raw)
    if "account_id" in raw:
        aid = raw.pop("account_id")
        if aid is not None and (not isinstance(aid, int) or isinstance(aid, bool) or aid < 1):
            raise _bad("must be a positive integer or null")
        if aid is not None and kind not in ACCOUNT_KINDS:
            raise _bad(f"a shared account is for the kinds {', '.join(ACCOUNT_KINDS)}")
    else:
        aid = account_of(stored_plain) if kind in ACCOUNT_KINDS else None
    if aid is None:
        return raw, None
    source = raw.get("source", (stored_plain or {}).get("source"))
    if kind == cr.LDAP and source == "login_settings":
        raise _bad("an LDAP profile with source login_settings takes no account")
    typed = [k for k in ("username", "password") if raw.get(k) not in (None, "")]
    if typed:
        raise _bad(
            f"`{typed[0]}` comes from the shared account; detach it first (account_id: null)"
        )
    row = (
        await session.execute(
            text("SELECT id, data FROM credential_accounts WHERE id = :i FOR SHARE"), {"i": aid}
        )
    ).first()
    if row is None:
        raise _bad("no such shared account")
    login, bad = open_login(row.data, row.id)
    if bad:
        raise _bad("the shared account's password cannot be decrypted: enter it again")
    raw["username"] = login.get("username")
    raw["password"] = login.get("password") or ""
    return raw, aid


def check_auth(kind: str, pending: Mapping[str, Any], aid: int | None) -> None:
    """A shared account is a username + password: refused for a profile that does not log in
    with one (certificate / service identity / LDAP login settings)."""
    if aid is None:
        return
    if kind == cr.LDAP and pending.get("source") == "login_settings":
        raise _bad("an LDAP profile with source login_settings takes no account")
    allowed = PASSWORD_AUTHS.get(kind)
    if allowed is not None and pending.get("auth") not in allowed:
        raise _bad(f"auth {pending.get('auth')} does not log in with a username and password")


def mark(pending: dict[str, Any], aid: int | None) -> dict[str, Any]:
    """The account choice in the profile's (clear) data."""
    pending = dict(pending)
    if aid is None:
        pending.pop("account_id", None)
    else:
        pending["account_id"] = aid
    return pending


# ---------------------------------------------------------------- an account changed
async def propagate(session: Any, ctx: Any, account_id: int, login: Mapping[str, Any]) -> list[int]:
    """Refresh the sealed copy in every profile that uses the account (same transaction as the
    account's change). Each changed profile gets its own `connection_profile.update` audit row
    (secrets masked) and its authentication back-off cleared, as after an edit of the profile.
    Returns the changed profile ids (the caller announces them after the commit)."""
    from netmon.infra import backoff
    from netmon.models import ConnectionProfile
    from netmon.services import audit
    from netmon.services import conn_profiles as cp

    changed: list[int] = []
    for r in await profiles_using(session, account_id):
        p = await session.get(ConnectionProfile, r.id, with_for_update=True)
        if p is None:
            continue
        plain, bad = cr.open_data(p.data, cr.profile_owner(p.id))
        if (
            not bad
            and plain.get("username") == login.get("username")
            and (plain.get("password") or "") == (login.get("password") or "")
        ):
            continue
        sp = cp.ALL_KINDS[p.kind]
        before = {"credentials": sp.audit_view(p.data, p.id)}
        plain["username"] = login.get("username")
        plain["password"] = login.get("password")
        p.data = cr.seal(plain, cr.profile_owner(p.id))
        sk = cp.secret_keys(p.kind)
        changes = audit.diff(before, {"credentials": sp.audit_view(p.data, p.id)}, sk)
        if changes:
            await audit.record(
                session,
                ctx,
                "connection_profile.update",
                audit.entity("connection_profile", p.id, p.name),
                changes,
                secret_keys=sk,
            )
        await backoff.clear_credential(session, f"profile:{p.id}")
        changed.append(p.id)
    return changed
