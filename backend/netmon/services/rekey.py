"""[1.4.2] Re-encrypt every stored secret from one `secret.key` to another
(`netmon secrets rekey`, docs/production.md "[1.4.2] secret.key").

Registry of everything encrypted with `netmon.services.crypto`: the 1.4.2 secrets at rest
(netmon.services.secretbox) and the older ones (SSH credentials, LDAP bind password, Kerberos
keytab, OIDC client secret, assistant AWS secrets) and [4] the shared AWS connections
(`cloud_connections.settings`, AAD `<aad_scope>.<field>`). One transaction: a value that the old
key cannot decrypt aborts the whole re-key (nothing changed).
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import text

from netmon.services import crypto, secretbox

SSH_FIELDS = ("password", "private_key", "passphrase", "enable_password")
# settings key -> [(stored field, AAD)]
SETTINGS_FIELDS: dict[str, list[tuple[str, bytes]]] = {
    "ldap": [("bind_password_enc", b"ldap.bind_password")],
    "kerberos": [("keytab_enc", b"kerberos.keytab")],
    "oidc": [("client_secret_enc", b"oidc.client_secret")],
    "assistant": [
        ("secret_access_key_enc", b"assistant.secret_access_key"),
        ("session_token_enc", b"assistant.session_token"),
        ("ra_key_enc", b"assistant.ra_key"),
        ("ra_csr_key_enc", b"assistant.ra_csr_key"),
    ],
}


# [infra-F0] node-table credential kinds -> their secret fields (netmon.infra.credentials)
NODE_TABLE_FIELDS: dict[str, tuple[str, ...]] = {
    "http_api": ("password", "token"),
    "vsphere": ("password",),  # [infra-S1]
    "storage_api": ("password",),  # [infra-S2]
    "winrm": ("password", "keytab", "client_key_pem"),  # [infra-S3]
    "db": ("password",),  # [infra-S5]
    "ldap": ("password",),  # [infra-S6]
    "psrp": ("password", "keytab"),  # [infra-S6]
    "ipmi": ("password",),  # [1.11 stage E]
}


class RekeyError(RuntimeError):
    pass


# [4] (AAD, old ciphertext) -> new ciphertext within one re-key: a value stored verbatim in two
# places (the "Default" AWS connection and its mirror in the 1.4.x `assistant` keys, same AAD)
# stays byte-identical after the re-key, as the legacy mirror expects.
Memo = dict[tuple[bytes, str], str]


def _re(old: str, new: str, value: Any, aad: bytes, where: str, memo: Memo | None = None) -> str:
    if memo is not None and (aad, value) in memo:
        return memo[(aad, value)]
    try:
        plain = crypto.decrypt(old, value, aad)
    except crypto.DecryptError:
        raise RekeyError(
            f"{where} cannot be decrypted with the old key; nothing was changed"
        ) from None
    out = crypto.encrypt(new, plain, aad)
    if memo is not None:
        memo[(aad, value)] = out
    return out


def _fields(
    old: str,
    new: str,
    obj: Any,
    pairs: list[tuple[str, bytes]],
    where: str,
    memo: Memo | None = None,
) -> Any:
    if not isinstance(obj, dict):
        return None
    out, changed = dict(obj), False
    for field, aad in pairs:
        if out.get(field):
            out[field] = _re(old, new, out[field], aad, f"{where}.{field}", memo)
            changed = True
    return out if changed else None


def _box(old: str, new: str, obj: Any, fields: tuple[str, ...], owner: str) -> Any:
    return _fields(
        old, new, obj, [(f + secretbox.ENC, secretbox.aad(owner, f)) for f in fields], owner
    )


def _sealed(old: str, new: str, value: Any, owner: str) -> Any:
    if isinstance(value, dict) and secretbox.SEALED in value:
        aad = secretbox.aad(owner, "value")
        return {secretbox.SEALED: _re(old, new, value[secretbox.SEALED], aad, owner)}
    return None


def rekey_all(conn: Any, old: str, new: str) -> int:
    """Synchronous SQLAlchemy connection. Returns the number of rows rewritten."""
    n = 0
    memo: Memo = {}

    def upd(sql: str, value: Any, **params: Any) -> None:
        nonlocal n
        conn.execute(text(sql), {"v": json.dumps(value), **params})
        n += 1

    for table, kind in (("groups", "group"), ("devices", "device")):
        rows = conn.execute(
            text(f"SELECT id, snmp_credentials, ssh_credentials FROM {table}")  # noqa: S608
        ).all()
        for r in rows:
            owner = secretbox.snmp_owner(kind, r.id)
            new_snmp = _box(old, new, r.snmp_credentials, secretbox.SNMP_FIELDS, owner)
            if new_snmp is not None:
                upd(
                    f"UPDATE {table} SET snmp_credentials = CAST(:v AS jsonb) WHERE id = :i",
                    new_snmp,
                    i=r.id,
                )  # noqa: S608, E501
            pairs = [(f"{f}_enc", f"ssh.{f}".encode()) for f in SSH_FIELDS]
            new_ssh = _fields(old, new, r.ssh_credentials, pairs, f"{kind}:{r.id}:ssh")
            if new_ssh is not None:
                upd(
                    f"UPDATE {table} SET ssh_credentials = CAST(:v AS jsonb) WHERE id = :i",
                    new_ssh,
                    i=r.id,
                )  # noqa: S608, E501
    # [profiles] connection profiles: SNMP (owner conn_profile:<id>), SSH ([3] form, ssh.<field>)
    if conn.execute(text("SELECT to_regclass('public.connection_profiles') IS NOT NULL")).scalar():
        for r in conn.execute(text("SELECT id, kind, data FROM connection_profiles")).all():
            if r.kind == "snmp":
                owner = secretbox.conn_profile_owner(r.id)
                v = _box(old, new, r.data, secretbox.SNMP_FIELDS, owner)
            elif r.kind in NODE_TABLE_FIELDS:  # [infra-F0] http_api (owner conn_profile:<id>)
                owner = secretbox.conn_profile_owner(r.id)
                v = _box(old, new, r.data, NODE_TABLE_FIELDS[r.kind], owner)
            else:
                pairs = [(f"{f}_enc", f"ssh.{f}".encode()) for f in SSH_FIELDS]
                v = _fields(old, new, r.data, pairs, f"conn_profile:{r.id}:ssh")
            if v is not None:
                upd(
                    "UPDATE connection_profiles SET data = CAST(:v AS jsonb) WHERE id = :i",
                    v,
                    i=r.id,
                )
    # [infra-F0] manual credentials of the node-table kinds (owner node_credential:<id>)
    if conn.execute(text("SELECT to_regclass('public.node_credentials') IS NOT NULL")).scalar():
        for r in conn.execute(text("SELECT id, kind, data FROM node_credentials")).all():
            fields = NODE_TABLE_FIELDS.get(r.kind)
            if not fields:
                continue
            v = _box(old, new, r.data, fields, f"node_credential:{r.id}")
            if v is not None:
                upd("UPDATE node_credentials SET data = CAST(:v AS jsonb) WHERE id = :i", v, i=r.id)
    # [idea-S9] shared credential accounts (owner credential_account:<id>, the password)
    if conn.execute(text("SELECT to_regclass('public.credential_accounts') IS NOT NULL")).scalar():
        for r in conn.execute(text("SELECT id, data FROM credential_accounts")).all():
            v = _box(old, new, r.data, ("password",), f"credential_account:{r.id}")
            if v is not None:
                upd(
                    "UPDATE credential_accounts SET data = CAST(:v AS jsonb) WHERE id = :i",
                    v,
                    i=r.id,
                )
    ssh_pairs = [(f"{f}_enc", f"ssh.{f}".encode()) for f in SSH_FIELDS]
    for r in conn.execute(text("SELECT id, options FROM discovery_profiles")).all():
        owner = secretbox.profile_owner(r.id)
        v = _box(old, new, r.options, secretbox.DISCOVERY_OPTION_FIELDS, owner)
        # [profiles] typed SSH credentials of the opt-in SSH login check ([3] form)
        base = v if v is not None else r.options
        ssh = base.get("ssh_credentials") if isinstance(base, dict) else None
        new_ssh = _fields(old, new, ssh, ssh_pairs, f"{owner}:ssh") if ssh else None
        if new_ssh is not None:
            v = {**base, "ssh_credentials": new_ssh}
        if v is not None:
            upd(
                "UPDATE discovery_profiles SET options = CAST(:v AS jsonb) WHERE id = :i", v, i=r.id
            )  # noqa: E501
    # [profiles] SSH login candidates of discovery scans ([3] form)
    if conn.execute(
        text(
            "SELECT 1 FROM information_schema.columns WHERE table_name = 'discovery_scans' "
            "AND column_name = 'ssh_candidates'"
        )
    ).first():
        for r in conn.execute(
            text("SELECT id, ssh_candidates FROM discovery_scans WHERE ssh_candidates <> '[]'")
        ).all():
            cands, changed = [], False
            for cand in r.ssh_candidates or []:
                nc = _fields(old, new, cand, ssh_pairs, f"{secretbox.scan_owner(r.id)}:ssh")
                changed = changed or nc is not None
                cands.append(nc if nc is not None else cand)
            if changed:
                upd(
                    "UPDATE discovery_scans SET ssh_candidates = CAST(:v AS jsonb) WHERE id = :i",
                    cands,
                    i=r.id,
                )
    for r in conn.execute(text("SELECT id, credentials FROM discovery_scans")).all():
        c = r.credentials
        if isinstance(c, list) and len(c) == 1:
            v = _sealed(old, new, c[0], secretbox.scan_owner(r.id))
            if v is not None:
                upd(
                    "UPDATE discovery_scans SET credentials = CAST(:v AS jsonb) WHERE id = :i",
                    [v],
                    i=r.id,
                )  # noqa: E501
    for r in conn.execute(text("SELECT id, type, config FROM notification_channels")).all():
        fields = secretbox.CHANNEL_FIELDS.get(r.type, ())
        v = _box(old, new, r.config, fields, secretbox.channel_owner(r.id))
        if v is not None:
            upd(
                "UPDATE notification_channels SET config = CAST(:v AS jsonb) WHERE id = :i",
                v,
                i=r.id,
            )  # noqa: E501
    for r in conn.execute(text("SELECT key, value FROM settings")).all():
        v: Any = None
        if r.key in SETTINGS_FIELDS:
            v = _fields(old, new, r.value, SETTINGS_FIELDS[r.key], f"settings:{r.key}", memo)
        elif r.key == "smtp":
            v = _box(old, new, r.value, secretbox.SMTP_FIELDS, "settings:smtp")
        elif r.key == "trap_communities":
            v = _sealed(old, new, r.value, "settings:trap_communities")
        elif r.key == "trap_v3_users" and isinstance(r.value, list):
            users, changed = [], False
            for u in r.value:
                owner = secretbox.trap_user_owner(u.get("username") if isinstance(u, dict) else "")
                nu = _box(old, new, u, secretbox.TRAP_USER_FIELDS, owner)
                changed = changed or nu is not None
                users.append(nu if nu is not None else u)
            v = users if changed else None
        if v is not None:
            upd("UPDATE settings SET value = CAST(:v AS jsonb) WHERE key = :k", v, k=r.key)
    # [4] shared AWS connections (migration P4-1; absent on a database at 0012)
    if conn.execute(text("SELECT to_regclass('cloud_connections')")).scalar() is not None:
        from netmon.aws import connections as aws_conns

        for r in conn.execute(text("SELECT id, aad_scope, settings FROM cloud_connections")).all():
            pairs = [
                (stored, aws_conns.aad(r.aad_scope, name))
                for stored, name in aws_conns.SECRET_FIELDS.items()
            ]
            v = _fields(old, new, r.settings, pairs, f"aws_connection:{r.id}", memo)
            if v is not None:
                upd(
                    "UPDATE cloud_connections SET settings = CAST(:v AS jsonb) WHERE id = :i",
                    v,
                    i=r.id,
                )
    return n
