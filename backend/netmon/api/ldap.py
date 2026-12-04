"""[2b-3] Active Directory test endpoints (admin). They work while the `ldap` feature is OFF so
the configuration can be verified before it is enabled."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field

from netmon.api.deps import DB, RT, Admin
from netmon.api.errors import ApiError
from netmon.auth import ldap_config, ldap_pure
from netmon.auth.ldap_config import LdapSettingsIn
from netmon.services import settings as settings_svc

router = APIRouter()


class LdapTestIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ldap: LdapSettingsIn | None = None


class LdapUserTestIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(min_length=1, max_length=256)
    password: str = Field(max_length=1024)
    ldap: LdapSettingsIn | None = None


# [1.8.1] the settings that decide where the stored bind password is sent
DESTINATION_KEYS = ("servers", "domain", "security", "tls_verify")


async def _config(session: DB, rt: RT, partial: LdapSettingsIn | None) -> ldap_config.LdapConfig:
    stored = await settings_svc.get(session, "ldap")
    merged = ldap_config.merge(stored, partial, rt.secret_key)
    await session.close()
    _check_secret_target(stored, merged, partial)
    return ldap_config.to_config(merged, rt.secret_key)


def _check_secret_target(stored: Any, merged: dict[str, Any], partial: Any) -> None:
    """[1.8.1] The stored bind password is sent only to the saved directory: a test with other
    servers / domain / TLS settings needs the password entered again in the same request
    (`422 secret_required`)."""
    before = ldap_config.normalize(stored)
    if not before.get("bind_password_enc"):
        return
    if partial is not None and partial.bind_password is not None:
        return  # entered in this request ("" clears it: nothing stored is sent)
    if all(before.get(k) == merged.get(k) for k in DESTINATION_KEYS):
        return
    raise ApiError(
        422,
        "secret_required",
        "Enter the service account password again to test other directory servers",
        [{"loc": ["body", "ldap", "bind_password"], "msg": "required for this target"}],
    )


@router.post("/api/ldap/test")
async def ldap_test(body: LdapTestIn, request: Request, _: Admin, rt: RT, session: DB) -> dict:
    cfg = await _config(session, rt, body.ldap)
    return await request.app.state.directory.test_connection(cfg)


@router.post("/api/ldap/test-user")
async def ldap_test_user(
    body: LdapUserTestIn, request: Request, _: Admin, rt: RT, session: DB
) -> dict:
    cfg = await _config(session, rt, body.ldap)
    directory = request.app.state.directory
    name = ldap_pure.parse_login(body.username, cfg.domain, cfg.netbios_domain)
    key = ((name.sam or name.upn) if name else body.username).lower()
    if directory.guard.blocked(key):
        raise ApiError(429, "rate_limited", "Too many failed directory logins for this user")
    outcome = await directory.authenticate(cfg, body.username, body.password, now=rt.clock.now())
    if not outcome.ok and not outcome.unavailable and outcome.reason != "empty_password":
        directory.guard.fail(key)
    return {
        "ok": outcome.ok,
        "steps": [s.out() for s in outcome.steps],
        "user": outcome.user.out() if outcome.user else None,
        "role": outcome.role,
        "reason": outcome.reason,
    }
