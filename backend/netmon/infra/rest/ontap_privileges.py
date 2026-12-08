"""[infra-S2] S2-04 ONTAP least-privilege check (architecture § IT.7.6; S1 decision 4 applied to
ONTAP). The reader is pure (`report`); `check(session)` sends the call plan through an open
`RestSession` — GETs only, never a template query (the paths are on the REST deny-list for
templates). Answers are reduced to role names and privilege entries before they leave here.

Call plan (`plan`):
1. `GET /api/cluster?fields=name,uuid,version` — the cluster facts (who owns cluster accounts).
2. `GET /api/security/accounts?name=<username>&fields=owner,role,applications,locked,scope` —
   `403` / no record → `unknown`, method `none`.
3. For every role that is not predefined: `GET /api/security/roles/<owner uuid>/<role>
   ?fields=privileges` — `403` → `unknown`.

Rules:
- Role names from the account's `role.name` and every `applications[].role.name` (both shapes;
  which release uses which is unverified).
- Predefined read set `readonly`, `vsadmin-readonly`, `none` → nothing beyond read; any other
  predefined role → one entry `role <name> (predefined)` (predefined roles cannot be modified).
- A custom role → one entry per privilege whose `access` is not `readonly` / `none`: `role
  <name>: <path> <access>` (a `query` restriction is shown, not interpreted).
- `digest` = SHA-256 of the sorted entries, newline-joined; method `ontap_role`; `excess` in
  S1's shape `[{privilege, entities: [applications], more: 0}]`.
- `notes: ["broad_read"]` for the predefined `readonly` (it can read the security
  configuration too — not a change right, never blocking).
- `account: {scope: cluster | svm, svm}`, `cluster: {name, uuid}`."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote, urlencode

from netmon.infra.privileges.entries import EntryTexts

READ_SET = frozenset({"readonly", "vsadmin-readonly", "none"})
PREDEFINED = frozenset(
    {
        "admin",
        "autosupport",
        "backup",
        "none",
        "readonly",
        "snaplock",
        "vsadmin",
        "vsadmin-backup",
        "vsadmin-protocol",
        "vsadmin-readonly",
        "vsadmin-snaplock",
        "vsadmin-volume",
    }
)
READ_ACCESS = frozenset({"readonly", "none"})
METHOD = "ontap_role"
# every excess entry this check writes, en / he (role names, REST paths / commands, access levels
# and the query are data). The query kind first: it is the custom kind with a suffix.
ENTRIES = EntryTexts(
    {
        "custom_query": {
            "en": "role {role}: {grant} (query {query})",
            "he": "תפקיד {role}: {grant} (שאילתה {query})",
        },
        "custom": {"en": "role {role}: {grant}", "he": "תפקיד {role}: {grant}"},
        "predefined": {"en": "role {role} (predefined)", "he": "תפקיד {role} (מובנה)"},
    },
    slots={"role": r"[^:]+?"},
)
ACCOUNT_FIELDS = "owner,role,applications,locked,scope"


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def digest(entries: Iterable[str]) -> str:
    return hashlib.sha256("\n".join(sorted(entries)).encode()).hexdigest()


def roles_of(account: Mapping[str, Any]) -> dict[str, list[str]]:
    """Role name → the applications it applies to (top-level role: every application)."""
    apps = [a for a in account.get("applications") or [] if isinstance(a, Mapping)]
    names = [str(a.get("application")) for a in apps if a.get("application")]
    out: dict[str, list[str]] = {}
    top = (
        (account.get("role") or {}).get("name")
        if isinstance(account.get("role"), Mapping)
        else None
    )
    if top:
        out.setdefault(str(top), []).extend(names)
    for a in apps:
        r = a.get("role")
        name = r.get("name") if isinstance(r, Mapping) else r
        if name:
            out.setdefault(str(name), []).append(str(a.get("application") or ""))
    return {k: sorted({x for x in v if x}) for k, v in out.items()}


def unknown(
    detail: str, account: Mapping[str, Any] | None = None, cluster: Any = None
) -> dict[str, Any]:
    rep: dict[str, Any] = {
        "state": "unknown",
        "method": "none",
        "excess": [],
        "digest": None,
        "checked_at": _now(),
        "notes": [],
        "detail": detail,
    }
    if account is not None:
        rep["account"] = account
    if cluster is not None:
        rep["cluster"] = cluster
    return rep


def account_scope(account: Mapping[str, Any], cluster_uuid: str | None) -> dict[str, Any]:
    owner = account.get("owner") if isinstance(account.get("owner"), Mapping) else {}
    scope = account.get("scope")
    if scope not in ("cluster", "svm"):
        scope = "cluster" if cluster_uuid and owner.get("uuid") == cluster_uuid else "svm"
    return {"scope": scope, "svm": owner.get("name") if scope == "svm" else None}


def report(
    account: Mapping[str, Any],
    role_docs: Mapping[str, list[Mapping[str, Any]] | None],
    cluster: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The report from the account record and the custom roles' privilege lists (`None` = the
    role could not be read → `unknown`). Pure."""
    cl = (
        {"name": (cluster or {}).get("name"), "uuid": (cluster or {}).get("uuid")}
        if cluster
        else None
    )
    acc = account_scope(account, (cluster or {}).get("uuid"))
    roles = roles_of(account)
    if not roles:
        return unknown("the account has no role that can be read", acc, cl)
    entries: dict[str, list[str]] = {}
    notes: list[str] = []
    for name, apps in sorted(roles.items()):
        if name in PREDEFINED:
            if name == "readonly":
                notes.append("broad_read")
            if name not in READ_SET:
                entries.setdefault(ENTRIES.make("predefined", role=name), []).extend(apps)
            continue
        privs = role_docs.get(name)
        if privs is None:
            return unknown(f"role {name} could not be read", acc, cl)
        for p in privs:
            access = str(p.get("access") or "")
            if access in READ_ACCESS:
                continue
            grant = f"{p.get('path')} {access}"
            e = (
                ENTRIES.make("custom_query", role=name, grant=grant, query=str(p["query"]))
                if p.get("query")
                else ENTRIES.make("custom", role=name, grant=grant)
            )
            entries.setdefault(e, []).extend(apps)
    excess = [
        {"privilege": e, "entities": sorted(set(apps))[:5], "more": max(0, len(set(apps)) - 5)}
        for e, apps in sorted(entries.items())
    ]
    rep: dict[str, Any] = {
        "state": "excess" if excess else "read_only",
        "method": METHOD,
        "excess": excess,
        "digest": digest(entries) if excess else None,
        "checked_at": _now(),
        "notes": sorted(set(notes)),
        "account": acc,
    }
    if cl is not None:
        rep["cluster"] = cl
    return rep


def custom_roles(account: Mapping[str, Any]) -> list[str]:
    return sorted(r for r in roles_of(account) if r not in PREDEFINED)


def plan(username: str, account: Mapping[str, Any] | None = None) -> list[str]:
    """The GETs the check sends (paths with their query string), in order."""
    out = [
        "/api/cluster?fields=name,uuid,version",
        "/api/security/accounts?" + urlencode({"name": username, "fields": ACCOUNT_FIELDS}),
    ]
    if account is not None:
        owner = (account.get("owner") or {}).get("uuid") or ""
        for r in custom_roles(account):
            role = f"{quote(str(owner), safe='')}/{quote(r, safe='')}"
            out.append(f"/api/security/roles/{role}?fields=privileges")
    return out


# ------------------------------------------------------------------ through the session
async def get_json(session: Any, path: str, timeout: float = 30.0) -> tuple[int, Any]:
    """(status, JSON or None) of one GET through an open `RestSession` (Basic login per
    request; redirects never followed)."""
    import httpx

    assert session.client is not None
    try:
        resp = await session.client.get(
            session.base_url() + path, auth=session.auth("basic"), timeout=timeout
        )
    except httpx.HTTPError:
        raise
    if resp.status_code == 401:
        session.auth_failed = True
    try:
        body = resp.json()
    except ValueError:
        body = None
    return resp.status_code, body


async def check(session: Any, timeout: float = 30.0) -> dict[str, Any]:
    """Run the call plan on an open `RestSession`. A refused read is `unknown` (warning only);
    a 401 is an authentication failure for the caller (raised as `CollectFailure`)."""
    from netmon.infra.collector.interface import CollectFailure

    secret = getattr(session, "_secret", None) or {}
    if getattr(session, "client", None) is None or not secret.get("username"):
        return unknown("no open storage API session")  # nothing to ask with: warning only
    username = str(secret["username"])
    calls = plan(username)
    st, cluster = await get_json(session, calls[0], timeout)
    if st == 401:
        raise CollectFailure("HTTP 401: authentication failed", step="auth", cls="auth_failed")
    cl = cluster if st == 200 and isinstance(cluster, Mapping) else None
    st, doc = await get_json(session, calls[1], timeout)
    if st == 401:
        raise CollectFailure("HTTP 401: authentication failed", step="auth", cls="auth_failed")
    recs = (doc or {}).get("records") if st == 200 and isinstance(doc, Mapping) else None
    clv = {"name": cl.get("name"), "uuid": cl.get("uuid")} if cl else None
    if not recs:
        return unknown(
            "the account could not be read" if st == 200 else f"HTTP {st} on the accounts",
            None,
            clv,
        )
    account = next((r for r in recs if r.get("name") == username), recs[0])
    role_docs: dict[str, list[Mapping[str, Any]] | None] = {}
    for path, role in zip(plan(username, account)[2:], custom_roles(account), strict=True):
        st, rdoc = await get_json(session, path, timeout)
        if st == 200 and isinstance(rdoc, Mapping):
            role_docs[role] = [p for p in rdoc.get("privileges") or [] if isinstance(p, Mapping)]
        else:
            role_docs[role] = None
    return report(account, role_docs, cl)
