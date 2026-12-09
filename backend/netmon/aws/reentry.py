"""[1.10.0] Stored credentials must be entered again when an endpoint they are used against
changes (1.9's `credentials_required_for_endpoint_change`, owner decision), applied to the
shared AWS connections (architecture § 15.1.17, api.md "[4] … AWS connections" → "Endpoint
change re-entry").

Two levels, both pure:

- **Connection** (`PATCH /api/aws/connections/{id}`, `POST /api/aws/connections/test` with
  `connection_id` and a draft `connection`): an endpoint override or the custom proxy URL of the
  connection is added or changed, or the auth mode changes so that stored material it did not
  use before is now used while any endpoint (the connection's own, or one of a consumer that
  uses the connection) is configured → the stored material must be entered in the same request
  (`secret_access_key`, `session_token`; `certificate` / `csr`: delete, save, upload again).
- **Consumer** (the assistant: `endpoint_url`, `control_endpoint_url`, the Knowledge Base
  `endpoint_url`; and `connection_id` / the default connection it resolves to): an endpoint is
  added or changed, or the consumer moves onto a connection whose stored material it did not use
  while it has endpoints → the connection's secret (and session token) must be entered in the
  same request and must EQUAL the stored value (constant time): the consumer owns no secret.
  A certificate / CSR: delete it on Settings → AWS, save, upload again.

Removing endpoints, and `default_chain` (nothing stored), never need re-entry; `default_chain`
endpoint changes and probes are audited instead (hosts only, `endpoint_host`).
Field names only in errors and audit rows: never a value."""

from __future__ import annotations

import hashlib
import hmac
from typing import Any

from netmon.aws import connections as conns

REENTRY_CODE = "credentials_required_for_endpoint_change"
MATERIAL: dict[str, tuple[tuple[str, str], ...]] = {
    "access_key": (
        ("secret_access_key_enc", "secret_access_key"),
        ("session_token_enc", "session_token"),
    ),
    "roles_anywhere": (("ra_key_enc", "certificate"), ("ra_csr_key_enc", "csr")),
}
CONNECTION_MSG = {
    "secret_access_key": "enter the secret access key again",
    "session_token": "enter the session token again (or clear it)",
    "certificate": "delete the stored certificate, save the endpoint change, then upload the "
    "certificate and its key again",
    "csr": "delete the pending CSR, save the endpoint change, then generate a new CSR",
}
CONSUMER_MSG = {
    "secret_access_key": "enter the AWS connection's secret access key again (it must match the "
    "stored one; the connection is not changed)",
    "session_token": "enter the AWS connection's session token again (it must match the stored "
    "one)",
    "certificate": "the AWS connection's certificate would sign these requests: delete it on "
    "Settings → AWS, save this change, then upload the certificate again",
    "csr": "the AWS connection has a pending CSR: delete it on Settings → AWS, save this change, "
    "then generate a new CSR",
}
CONFIRM_INPUTS = ("secret_access_key", "session_token")
SECRET_STORED = {"secret_access_key": "secret_access_key_enc", "session_token": "session_token_enc"}


def _norm(url: Any) -> str:
    return str(url).strip().rstrip("/").lower()


def connection_urls(v: dict[str, Any] | None) -> dict[str, str]:
    """`key -> URL` of the admin-typed targets of a connection view: every endpoint override
    (`override:<service>:<region>`) and the custom proxy (`proxy_url`)."""
    if not v:
        return {}
    out: dict[str, str] = {}
    for r in v.get("endpoint_overrides") or []:
        if isinstance(r, dict) and r.get("url"):
            out[f"override:{r.get('service')}:{r.get('region')}"] = _norm(r["url"])
    if v.get("proxy_mode") == "custom" and v.get("proxy_url"):
        out["proxy_url"] = _norm(v["proxy_url"])
    return out


def consumer_urls(cfg: dict[str, Any] | None, kb: dict[str, Any] | None = None) -> dict[str, str]:
    """`key -> URL` of the assistant's own endpoint overrides (Bedrock runtime / control, KB)."""
    out: dict[str, str] = {}
    for f in ("endpoint_url", "control_endpoint_url"):
        if cfg and cfg.get(f):
            out[f] = _norm(cfg[f])
    if kb and kb.get("endpoint_url"):
        out["kb.endpoint_url"] = _norm(kb["endpoint_url"])
    return out


def changed(before: dict[str, str], after: dict[str, str]) -> bool:
    """A URL was added or changed (a removed one, back to AWS, is no change)."""
    return any(before.get(k) != url for k, url in after.items())


def stored_material(v: dict[str, Any] | None) -> list[str]:
    """Input names of the stored material the connection's auth mode uses (host certificate
    files are not stored material)."""
    if not v:
        return []
    if v.get("auth_mode") == "roles_anywhere" and conns.uses_host_files(v):
        return []
    pairs = MATERIAL.get(str(v.get("auth_mode")), ())
    return [name for stored, name in pairs if v.get(stored)]


def connection_required(
    before: dict[str, Any] | None,
    after: dict[str, Any],
    fields: dict[str, Any],
    consumer: dict[str, str] | None = None,
) -> list[str]:
    """Connection level. `before` / `after` = connection views (stored / with the request's
    fields), `fields` = the request's inputs (`secret_access_key` / `session_token` entered or
    cleared count as re-entered), `consumer` = the endpoint URLs of the consumers that use the
    connection (they count as configured endpoints for an auth-mode switch)."""
    moved = changed(connection_urls(before), connection_urls(after))
    has_urls = bool(connection_urls(after) or consumer)
    used_before = set(stored_material(before))
    out: list[str] = []
    for name in stored_material(after):
        if fields.get(name) is not None:
            continue
        if moved or (name not in used_before and has_urls):
            out.append(name)
    return out


def _matches(v: dict[str, Any], name: str, given: Any, secret_key: str) -> bool:
    if not given or name not in SECRET_STORED:
        return False
    try:
        plain = conns.decrypt_field(v, SECRET_STORED[name], secret_key) or ""
    except conns.Unreadable:
        return False
    return bool(plain) and hmac.compare_digest(plain.encode(), str(given).encode())


def material_ids(v: dict[str, Any] | None, secret_key: str) -> set[tuple[str, str]]:
    """`(input name, SHA-256 of the plaintext)` of the stored material a connection's auth mode
    uses: the identity of what signs (a ciphertext that cannot be decrypted gets a unique id,
    so it never matches)."""
    out: set[tuple[str, str]] = set()
    if not v:
        return out
    for name in stored_material(v):
        stored = dict((n, f) for f, n in MATERIAL[str(v.get("auth_mode"))])[name]
        try:
            plain = conns.decrypt_field(v, stored, secret_key) or ""
        except conns.Unreadable:
            plain = ""
        digest = hashlib.sha256(plain.encode()).hexdigest() if plain else f"?{id(v)}:{name}"
        out.add((name, digest))
    return out


def consumer_required(
    before_urls: dict[str, str],
    after_urls: dict[str, str],
    before_view: dict[str, Any] | None,
    after_view: dict[str, Any] | None,
    entered: dict[str, Any],
    secret_key: str,
) -> list[str]:
    """Consumer level (see the module doc). `*_urls` = `consumer_urls` before / after the
    request, `*_view` = the connection the consumer resolves to before / after, `entered` = the
    confirmation inputs of the request (never stored). A move onto another connection is free
    when that connection's material is the same material (same secret / same key, e.g. a
    certificate copied between connections) the consumer's endpoints were saved with."""
    if after_view is None:
        return []
    moved = changed(before_urls, after_urls)
    used_before = material_ids(before_view, secret_key)
    out: list[str] = []
    for name, ident in sorted(material_ids(after_view, secret_key)):
        if not (moved or ((name, ident) not in used_before and after_urls)):
            continue
        if _matches(after_view, name, entered.get(name), secret_key):
            continue
        out.append(name)
    return out


def details(missing: list[str], *, consumer: bool = False) -> list[dict[str, Any]]:
    msgs = CONSUMER_MSG if consumer else CONNECTION_MSG
    return [{"loc": ["body", f], "msg": msgs[f]} for f in missing]


# ---------------------------------------------------------------- default_chain audit (pure)
OVERRIDE_ACTION = "aws_connection.endpoint_override_change"
PROBE_ACTION = "aws_connection.endpoint_probe"
REASON = "default_chain_endpoint_override"
OVERRIDE_NOTE = (
    "auth_mode default_chain: the server's own AWS credentials (environment, container "
    "credentials or EC2 IMDSv2) sign the requests sent to these endpoints; nothing is stored, "
    "so no re-entry was required (owner decision: audited, not blocked)"
)
PROBE_NOTE = (
    "auth_mode default_chain: the server's own AWS credentials signed the requests this test "
    "sent to these endpoints (draft or saved; nothing was saved by the test)"
)


def _host(url: str | None) -> str | None:
    from netmon.assistant.config import endpoint_host

    return endpoint_host(url)


def override_changes(
    before: dict[str, Any] | None,
    after: dict[str, Any],
    consumer: dict[str, str] | None = None,
) -> dict[str, list[Any]] | None:
    """A save of a `default_chain` connection that adds, changes or removes an endpoint
    override / the proxy (or switches INTO `default_chain` with some configured, the endpoints
    of its consumers included): the audit `changes` (hosts only), or None."""
    if after.get("auth_mode") != "default_chain":
        return None
    switched = (before or {}).get("auth_mode") != "default_chain"
    old, new = connection_urls(before), connection_urls(after)
    if switched and consumer:
        old, new = {**consumer, **old}, {**consumer, **new}
    diff = sorted(k for k in {*old, *new} if old.get(k) != new.get(k))
    if not diff and not (switched and new):
        return None
    keys = sorted({*diff, *new}) if switched else diff
    out: dict[str, list[Any]] = {k: [_host(old.get(k)), _host(new.get(k))] for k in keys}
    if switched:
        out["auth_mode"] = [(before or {}).get("auth_mode"), "default_chain"]
    out["note"] = [None, OVERRIDE_NOTE]
    return out


def probe_changes(v: dict[str, Any], saved: dict[str, Any] | None) -> dict[str, list[Any]] | None:
    """A Test of a `default_chain` connection with endpoint overrides / a custom proxy (the
    test always calls STS): the audit `changes` (hosts only, `draft`), or None."""
    if v.get("auth_mode") != "default_chain":
        return None
    urls = connection_urls(v)
    if not urls:
        return None
    stored = connection_urls(saved)
    out: dict[str, list[Any]] = {k: [None, _host(u)] for k, u in sorted(urls.items())}
    out["operation"] = [None, "test"]
    out["draft"] = [None, any(stored.get(k) != u for k, u in urls.items())]
    out["note"] = [None, PROBE_NOTE]
    return out
