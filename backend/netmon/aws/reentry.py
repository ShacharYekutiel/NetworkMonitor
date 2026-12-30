"""[1.10.0] Stored credentials must be entered again when an endpoint they are used against
changes (1.9's `credentials_required_for_endpoint_change`, owner decision), applied to the
shared AWS connections (architecture § 15.1.17, api.md "[4] … AWS connections" → "Endpoint
change re-entry").

Two levels, both pure:

- **Connection** (`PATCH /api/cloud/connections/{id}`, `POST /api/cloud/test` target
  `connection` with `connection_id` and a draft `connection`): an endpoint override or the
  custom proxy URL of the connection is added or changed, or the auth mode changes so that
  stored material it did not use before is now used while any endpoint (the connection's own, or
  one of a consumer that uses the connection) is configured → the stored material must be
  entered in the same request (`secret_access_key`, `session_token`; `certificate`: the
  certificate's private key in `certificate_private_key`, or delete, save, upload again; `csr`:
  delete, save, new CSR).
- **Consumer** (the assistant: `endpoint_url`, `control_endpoint_url`, the Knowledge Base
  `endpoint_url`; and `connection_id` / the default connection it resolves to): an endpoint is
  added or changed, or the consumer moves onto a connection whose stored material it did not use
  while it has endpoints → the connection's secret (and session token) must be entered in the
  same request and must EQUAL the stored value (constant time): the consumer owns no secret.
  An uploaded certificate: its private key in `certificate_private_key` (or delete it on
  Settings → AWS, save, upload again). A CSR: delete it, save, generate a new CSR.

[1.10.0, owner decision] Proof of possession replaces delete-and-re-upload for an UPLOADED
certificate and key (`ra_key_enc`): the request carries the private key (PEM, PKCS#8 or
PKCS#1 / SEC1), the server parses it and compares the key material (canonical PKCS#8 DER,
constant time) with the stored key. An encrypted or unreadable key never matches. The key is
never stored, logged, returned or audited. A key from Generate CSR (`ra_csr_key_enc`) never left
the server, so nobody can prove possession: a new CSR as before. The same holds for a
certificate issued for such a CSR (`ra_key_source: "csr"`): its `certificate` message says to
delete it and generate a new CSR, without the key offer (`key_proven` simply never matches).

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
    "certificate": "upload the certificate's private key to confirm (it is compared with the "
    "stored key, never stored), or delete the stored certificate, save the endpoint change, then "
    "upload the certificate and its key again",
    "csr": "delete the pending CSR, save the endpoint change, then generate a new CSR",
}
# a certificate copy carries no proof: the certificate and its key are uploaded instead
COPY_MSG = (
    "delete the stored certificate, save the endpoint change, then upload the certificate and "
    "its key again"
)
CONSUMER_MSG = {
    "secret_access_key": "enter the AWS connection's secret access key again (it must match the "
    "stored one; the connection is not changed)",
    "session_token": "enter the AWS connection's session token again (it must match the stored "
    "one)",
    "certificate": "the AWS connection's certificate would sign these requests: upload the "
    "certificate's private key to confirm (it is compared with the stored key, never stored), or "
    "delete the certificate on Settings → AWS, save this change, then upload it again",
    "csr": "the AWS connection has a pending CSR: delete it on Settings → AWS, save this change, "
    "then generate a new CSR",
}
# the confirmation input that proves possession of an uploaded certificate's key
KEY_INPUT = "certificate_private_key"
KEY_INPUT_MAX = 16384
CONFIRM_INPUTS = ("secret_access_key", "session_token", KEY_INPUT)
# `certificate` of a certificate issued for a Generate CSR (`ra_key_source: "csr"`): no key offer
CSR_CERT_CONNECTION_MSG = (
    "the certificate was issued for a CSR whose key was created on the server and never left "
    "it, so it cannot be confirmed: delete the certificate, save the endpoint change, then "
    "generate a new CSR and upload the issued certificate"
)
CSR_CERT_CONSUMER_MSG = (
    "the AWS connection's certificate would sign these requests; it was issued for a CSR whose "
    "key never left the server, so it cannot be confirmed: delete it on Settings → AWS, save "
    "this change, then generate a new CSR and upload the issued certificate"
)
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
    proved: set[str] | frozenset[str] = frozenset(),
) -> list[str]:
    """Connection level. `before` / `after` = connection views (stored / with the request's
    fields), `fields` = the request's inputs (`secret_access_key` / `session_token` entered or
    cleared count as re-entered), `consumer` = the endpoint URLs of the consumers that use the
    connection (they count as configured endpoints for an auth-mode switch), `proved` = the
    material proved by possession in the request (`proven`: `certificate`)."""
    moved = changed(connection_urls(before), connection_urls(after))
    has_urls = bool(connection_urls(after) or consumer)
    used_before = set(stored_material(before))
    out: list[str] = []
    for name in stored_material(after):
        if fields.get(name) is not None or name in proved:
            continue
        if moved or (name not in used_before and has_urls):
            out.append(name)
    return out


def _canonical_key(data: bytes) -> bytes | None:
    """PKCS#8 DER of an unencrypted RSA / EC private key (PEM in any of its forms, or DER),
    None when it cannot be read (encrypted, malformed, another key type)."""
    from cryptography.hazmat.primitives import serialization

    from netmon.aws import certs

    try:
        key = certs.load_key(data, None)
        return key.private_bytes(
            serialization.Encoding.DER,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    except Exception:  # noqa: BLE001 - any unreadable key is "no match", never an error
        return None


def key_proven(v: dict[str, Any] | None, given: Any, secret_key: str) -> bool:
    """The entered private key is the stored uploaded certificate's key (`ra_key_enc`). The
    entered text is only parsed and compared, never kept."""
    if not v or not isinstance(given, str) or not given.strip() or len(given) > KEY_INPUT_MAX:
        return False
    try:
        stored = conns.decrypt_field(v, "ra_key_enc", secret_key) or ""
    except (conns.Unreadable, KeyError):
        return False
    if not stored:
        return False
    a = _canonical_key(stored.encode())
    b = _canonical_key(given.encode())
    return a is not None and b is not None and hmac.compare_digest(a, b)


def proven(v: dict[str, Any] | None, entered: dict[str, Any], secret_key: str) -> set[str]:
    """Connection-level material names the request proved by possession (`certificate`)."""
    return {"certificate"} if key_proven(v, entered.get(KEY_INPUT), secret_key) else set()


def _matches(v: dict[str, Any], name: str, entered: dict[str, Any], secret_key: str) -> bool:
    if name == "certificate":
        return key_proven(v, entered.get(KEY_INPUT), secret_key)
    given = entered.get(name)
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
        if _matches(after_view, name, entered, secret_key):
            continue
        out.append(name)
    return out


def key_from_csr(v: dict[str, Any] | None) -> bool:
    """The stored certificate's key was created on the server for a CSR (nobody holds it)."""
    return bool(v and v.get("ra_key_source") == "csr")


def details(
    missing: list[str], *, consumer: bool = False, view: dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    """`view` = the connection whose material is missing (the `certificate` message of a
    CSR-issued certificate offers no key)."""
    msgs = dict(CONSUMER_MSG if consumer else CONNECTION_MSG)
    if key_from_csr(view):
        msgs["certificate"] = CSR_CERT_CONSUMER_MSG if consumer else CSR_CERT_CONNECTION_MSG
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
