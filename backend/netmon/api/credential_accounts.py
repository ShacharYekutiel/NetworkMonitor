"""[idea-S9] Shared credential accounts (api.md "[idea-S9] Shared credential accounts"). Admin
only. One login (username + write-only password) that connection profiles of the kinds `winrm`,
`ldap`, `psrp` and `db` may use instead of their own (`credentials.account_id`).

Writes need at least one infra area ON (`409 feature_disabled` otherwise, as for the infra
credential kinds); reading and deleting never do. Changing the account's login refreshes every
profile that uses it in the same transaction (`netmon.infra.accounts.propagate`). Deleting an
account in use is refused (`409 account_in_use`, the profiles listed)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, select, text

from netmon.api.common import commit_or_conflict, flush_or_conflict, merge_secret
from netmon.api.deps import DB, RT, Admin, Audit, require_admin
from netmon.api.errors import ApiError, not_found, validation_error
from netmon.infra import accounts
from netmon.models import CredentialAccount
from netmon.services import audit

router = APIRouter(dependencies=[Depends(require_admin)])


class _Name(BaseModel):
    @field_validator("name", check_fields=False)
    @classmethod
    def _name(cls, v: str | None) -> str | None:
        if v is None:
            return v
        v = v.strip()
        if not v:
            raise ValueError("must not be empty")
        return v


class CredentialAccountIn(_Name):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=1000)
    username: str = Field(min_length=1, max_length=256)
    password: str = Field(min_length=1, max_length=1024)


class CredentialAccountPatch(_Name):
    """Write-only password: omitted / null keeps it; it cannot be cleared (an account is a
    login)."""

    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=1000)
    username: str | None = Field(default=None, min_length=1, max_length=256)
    password: str | None = Field(default=None, max_length=1024)


def _require_infra(rt: Any) -> None:
    from netmon.infra.bindings.service import require_infra

    require_infra(rt)


def _entity(row: Any) -> audit.Entity:
    return audit.entity("credential_account", row.id, row.name)


async def _unique_name(session: DB, name: str, exclude: int | None) -> None:
    q = select(CredentialAccount.id).where(func.lower(CredentialAccount.name) == name.lower())
    if exclude is not None:
        q = q.where(CredentialAccount.id != exclude)
    if (await session.execute(q)).first():
        raise ApiError(
            409, "conflict", "A shared account already has this name", [{"field": "name"}]
        )


async def _get(session: DB, account_id: int, lock: bool = False) -> CredentialAccount:
    row = await session.get(CredentialAccount, account_id, with_for_update=lock)
    if row is None:
        raise not_found("Shared account")
    return row


def _announce(rt: Any, account_id: int, action: str, profiles: list[int]) -> None:
    rt.config_changed("credential_account", account_id, action)
    for pid in profiles:
        rt.config_changed("connection_profile", pid, "updated")


@router.get("/api/credential-accounts")
async def list_accounts(_: Admin, session: DB) -> dict[str, Any]:
    rows = (
        (
            await session.execute(
                select(CredentialAccount).order_by(
                    func.lower(CredentialAccount.name), CredentialAccount.id
                )
            )
        )
        .scalars()
        .all()
    )
    users = await accounts.used_by_all(session)
    items = [accounts.out(r, users.get(r.id, [])) for r in rows]
    return {"items": items, "total": len(items)}


@router.post("/api/credential-accounts", status_code=201)
async def create_account(
    body: CredentialAccountIn, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict[str, Any]:
    _require_infra(rt)
    await _unique_name(session, body.name, None)
    row = CredentialAccount(name=body.name, description=body.description, data={})
    session.add(row)
    await flush_or_conflict(session)  # the id is in the AAD
    row.data = accounts.seal({"username": body.username.strip(), "password": body.password}, row.id)
    await audit.record(
        session,
        ctx,
        "credential_account.create",
        _entity(row),
        audit.created(accounts.audit_values(row), accounts.SECRET_KEYS),
        secret_keys=accounts.SECRET_KEYS,
    )
    await commit_or_conflict(session)
    await session.refresh(row)
    _announce(rt, row.id, "created", [])
    return accounts.out(row, [])


@router.get("/api/credential-accounts/{account_id}")
async def get_account(account_id: int, _: Admin, session: DB) -> dict[str, Any]:
    row = await _get(session, account_id)
    return accounts.out(row, await accounts.used_by(session, row.id))


@router.patch("/api/credential-accounts/{account_id}")
async def patch_account(
    account_id: int, body: CredentialAccountPatch, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict[str, Any]:
    _require_infra(rt)
    row = await _get(session, account_id, lock=True)
    fields = body.model_fields_set
    before = accounts.audit_values(row)
    if "name" in fields and body.name is not None and body.name != row.name:
        if body.name.lower() != row.name.lower():
            await _unique_name(session, body.name, row.id)
        row.name = body.name
    if "description" in fields and body.description is not None:
        row.description = body.description
    login, bad = accounts.open_login(row.data, row.id)
    new = dict(login)
    if "username" in fields and body.username is not None:
        new["username"] = body.username.strip()
    if "password" in fields:
        if body.password == "":
            raise validation_error(["body", "password"], "an account's password cannot be cleared")
        new["password"] = merge_secret(body.password, login.get("password"))
    if bad and not new.get("password"):
        raise validation_error(["body", "password"], "the stored password cannot be decrypted")
    changed: list[int] = []
    if new != login or bad:
        row.data = accounts.seal(new, row.id)
        changed = await accounts.propagate(session, ctx, row.id, new)
    changes = audit.diff(before, accounts.audit_values(row), accounts.SECRET_KEYS)
    if changes:
        await audit.record(
            session,
            ctx,
            "credential_account.update",
            _entity(row),
            changes,
            secret_keys=accounts.SECRET_KEYS,
        )
    await commit_or_conflict(session)
    await session.refresh(row)
    _announce(rt, row.id, "updated", changed)
    return accounts.out(row, await accounts.used_by(session, row.id))


@router.delete("/api/credential-accounts/{account_id}", status_code=204)
async def delete_account(account_id: int, _: Admin, rt: RT, session: DB, ctx: Audit) -> Response:
    row = await _get(session, account_id, lock=True)
    users = await accounts.used_by(session, row.id)
    if users:
        raise ApiError(409, "account_in_use", "The shared account is in use", users)
    await audit.record(
        session,
        ctx,
        "credential_account.delete",
        _entity(row),
        audit.deleted(accounts.audit_values(row), accounts.SECRET_KEYS),
        secret_keys=accounts.SECRET_KEYS,
    )
    await session.execute(text("DELETE FROM credential_accounts WHERE id = :i"), {"i": row.id})
    await commit_or_conflict(session)
    _announce(rt, account_id, "deleted", [])
    return Response(status_code=204)
