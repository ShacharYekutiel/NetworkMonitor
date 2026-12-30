"""[infra-S3] Structural audit masking of credential secrets: every registered credential kind
(network: snmp, ssh; infra: http_api, vsphere, storage_api, winrm) declares its write-only secret
fields (`KindSpec.secret_fields`), and the audit masks exactly those fields whatever they are
named, on top of SECRET_NAMES and the `_enc` / `_sealed` rules. The loop below sets every
declared secret field of every kind through the API (profile create / update / delete, the
node-table manual data) and asserts no value appears in an API response, an audit row (list,
CSV export, the stored `changes`) or a log record."""

from __future__ import annotations

import base64
import json
import logging
import secrets
import struct
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.services import audit, conn_profiles
from tests.conftest import make_device, requires_db

FEATURES = (
    "infra_virtualization", "infra_storage", "infra_servers", "infra_applications",
    "infra_mgmt_cmdlets",  # [infra-S6] the psrp kind
    "server_collectors", "ipmi",  # [1.11 stage E] the ipmi kind
)  # fmt: skip


def _mark(kind: str, field: str) -> str:
    """A unique, recognisable test value (never a real secret)."""
    return f"s3sec-{kind}-{field}-{secrets.token_hex(6)}"


def _keytab(realm: str) -> str:
    """A minimal MIT keytab (0x0502) holding `svc@<realm>`, base64."""

    def counted(b: bytes) -> bytes:
        return struct.pack(">H", len(b)) + b

    body = struct.pack(">H", 1) + counted(realm.encode()) + counted(b"svc")
    body += struct.pack(">IIB", 1, 0, 3) + struct.pack(">H", 18) + counted(secrets.token_bytes(32))
    return base64.b64encode(b"\x05\x02" + struct.pack(">i", len(body)) + body).decode()


def _ssh_key(passphrase: str) -> str:
    import asyncssh

    key = asyncssh.generate_private_key("ssh-ed25519")
    return key.export_private_key("openssh", passphrase=passphrase).decode()


def _snmp(kind: str) -> list[dict[str, Any]]:
    return [
        {"version": "v2c", "community": _mark(kind, "community")},
        {
            "version": "v3",
            "v3_username": "monitor",
            "v3_security_level": "authPriv",
            "v3_auth_protocol": "SHA",
            "v3_auth_key": _mark(kind, "auth"),
            "v3_priv_protocol": "AES128",
            "v3_priv_key": _mark(kind, "priv"),
        },
    ]


def _ssh(kind: str) -> list[dict[str, Any]]:
    pp = _mark(kind, "passphrase")
    return [
        {
            "username": "backup",
            "password": _mark(kind, "password"),
            "private_key": _ssh_key(pp),
            "passphrase": pp,
            "enable_password": _mark(kind, "enable"),
        }
    ]


def _http_api(kind: str) -> list[dict[str, Any]]:
    return [
        {"auth": "basic", "username": "api", "password": _mark(kind, "password")},
        {"auth": "bearer", "token": _mark(kind, "token")},
    ]


def _password_only(kind: str) -> list[dict[str, Any]]:
    return [{"username": "svc", "password": _mark(kind, "password")}]


def _winrm(kind: str) -> list[dict[str, Any]]:
    realm = f"R{secrets.token_hex(4).upper()}.EXAMPLE"
    return [
        {
            "auth": "kerberos",
            "username": f"svc@{realm}",
            "realm": realm,
            "password": _mark(kind, "password"),
            "keytab": _keytab(realm),
        },
        {
            "auth": "certificate",
            "client_cert_pem": "-----BEGIN CERTIFICATE-----\nTEST\n-----END CERTIFICATE-----\n",
            "client_key_pem": "-----BEGIN PRIVATE KEY-----\n"
            + _mark(kind, "key")
            + "\n-----END PRIVATE KEY-----\n",
        },
    ]


# every registered kind needs bodies here: a new kind (or a new secret field) fails the test
BODIES: dict[str, Callable[[str], list[dict[str, Any]]]] = {
    "snmp": _snmp,
    "ssh": _ssh,
    "http_api": _http_api,
    "vsphere": _password_only,
    "storage_api": _password_only,
    "winrm": _winrm,
    "db": _password_only,  # [infra-S5]
    "ldap": lambda kind: [  # [infra-S6]
        {
            "hosts": ["dc1.corp.example"],
            "username": "svc@corp.example",
            "password": _mark(kind, "password"),
        }
    ],  # fmt: skip
    "psrp": lambda kind: [  # [infra-S6] Kerberos only: a password and a keytab
        {
            "username": "svc@CORP.EXAMPLE",
            "realm": "CORP.EXAMPLE",
            "password": _mark(kind, "password"),
            "keytab": _keytab("CORP.EXAMPLE"),
        }
    ],  # fmt: skip
    # IPMI 2.0: a password of at most 20 bytes, so a shorter unique mark
    "ipmi": lambda kind: [{"username": "monitor", "password": f"s3sec-{secrets.token_hex(7)}"}],
}


# ---------------------------------------------------------------- pure
def test_every_kind_declares_its_secret_fields() -> None:
    from netmon.configbackup.credentials import SECRET_FIELDS as SSH
    from netmon.infra import credentials as cr
    from netmon.services import secretbox

    assert set(BODIES) == set(conn_profiles.ALL_KINDS)
    declared = {k: sp.secret_fields for k, sp in conn_profiles.ALL_KINDS.items()}
    assert declared == {
        "snmp": secretbox.SNMP_FIELDS,
        "ssh": SSH,
        "http_api": cr.HTTP_API_FIELDS,
        "vsphere": cr.VSPHERE_FIELDS,
        "storage_api": cr.STORAGE_API_FIELDS,
        "winrm": cr.WINRM_FIELDS,
        "db": cr.DB_FIELDS,  # [infra-S5]
        "ldap": cr.LDAP_FIELDS,  # [infra-S6]
        "psrp": cr.PSRP_FIELDS,  # [infra-S6]
        "ipmi": cr.IPMI_FIELDS,  # [1.11 stage E]
    }
    # the sealed form of every node-table kind covers exactly its declared fields
    for kind, fields in secretbox.NODE_TABLE_FIELDS.items():
        assert conn_profiles.ALL_KINDS[kind].secret_fields == fields, kind


def test_declared_fields_masked_on_top_of_secret_names() -> None:
    # the kind-declared names (and their `_enc` forms) are masked anywhere in a change set ...
    for sp in conn_profiles.ALL_KINDS.values():
        for f in sp.secret_fields:
            for key in (f, f"{f}_enc", f"credentials.{f}", f"winrm_credentials.{f}_enc"):
                assert audit.redact({key: [None, "v"]}) == {key: [None, audit.MASK]}, key
    # ... and SECRET_NAMES / `_enc` / `_sealed` still are (on top, never instead)
    for name in (*audit.SECRET_NAMES, "anything_enc", "_sealed"):
        assert audit.redact({f"x.{name}": ["a", "b"]})[f"x.{name}"] == [audit.MASK, audit.MASK]
    assert audit.redact({"username": [None, "u"]}) == {"username": [None, "u"]}
    # nested values (lists of dicts) too
    out = audit.redact({"items": [None, [{"keytab": "K", "realm": "R"}]]})
    assert out == {"items": [None, [{"keytab": audit.MASK, "realm": "R"}]]}
    assert conn_profiles.secret_keys("winrm") == (
        "password",
        "keytab",
        "client_key_pem",
        "password_enc",
        "keytab_enc",
        "client_key_pem_enc",
    )
    assert conn_profiles.secret_keys("nope") == ()


def test_register_refuses_ordinary_field_names() -> None:
    before = set(audit._KIND_SECRET_NAMES)
    for name in sorted(audit.NOT_SECRET_NAMES):
        with pytest.raises(ValueError, match=name):
            audit.register_secret_fields(["keytab", name])
    assert audit._KIND_SECRET_NAMES == before  # nothing registered by a refused call
    assert {"name", "host", "username", "port", "id", "description", "kind", "auth"} <= (
        audit.NOT_SECRET_NAMES
    )
    # no kind declares one; the ordinary fields stay readable in an audit row
    for sp in conn_profiles.ALL_KINDS.values():
        assert not set(sp.secret_fields) & audit.NOT_SECRET_NAMES, sp.kind
    for name in audit.NOT_SECRET_NAMES:
        assert audit.redact({f"credentials.{name}": [None, "v"]})[f"credentials.{name}"][1] == "v"


# ---------------------------------------------------------------- API
def _values(body: dict[str, Any], kind: str) -> list[str]:
    fields = conn_profiles.ALL_KINDS[kind].secret_fields
    return [v for f, v in body.items() if f in fields and v]


def _assert_absent(what: str, blob: str, values: list[str]) -> None:
    for v in values:
        assert v not in blob, f"{what}: a secret value leaked"
        # a long value (key / keytab) must not leak even as a fragment
        if len(v) > 64:
            assert v[16:56] not in blob, f"{what}: a secret fragment leaked"


@requires_db
@pytest.mark.parametrize("kind", sorted(BODIES))
async def test_no_secret_in_audit_response_or_logs(
    rt: Any, admin: httpx.AsyncClient, kind: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    await admin.put("/api/settings", json={"feature_audit_enabled": True})
    for f in FEATURES:
        rt.features.values[f] = True
    try:
        bodies = BODIES[kind](kind)
        sp = conn_profiles.ALL_KINDS[kind]
        covered = {f for b in bodies for f in b if f in sp.secret_fields and b[f]}
        assert covered == set(sp.secret_fields), "every declared secret field is exercised"
        seen: list[str] = []
        responses: list[Any] = []
        # profile: create with the first body, update with each further one, then delete
        r = await admin.post(
            "/api/connection-profiles",
            json={"kind": kind, "name": f"leak {kind}", "credentials": bodies[0]},
        )
        assert r.status_code == 201, r.text
        pid = r.json()["id"]
        responses.append(r.json())
        seen += _values(bodies[0], kind)
        for b in bodies[1:]:
            r = await admin.patch(f"/api/connection-profiles/{pid}", json={"credentials": b})
            assert r.status_code == 200, r.text
            responses.append(r.json())
            seen += _values(b, kind)
        # a second change of every secret (update rows hold both sides)
        for b in bodies:
            again = BODIES[kind](kind)[bodies.index(b)]
            r = await admin.patch(f"/api/connection-profiles/{pid}", json={"credentials": again})
            assert r.status_code == 200, r.text
            responses.append(r.json())
            seen += _values(again, kind)
        responses.append((await admin.get(f"/api/connection-profiles/{pid}")).json())
        responses.append((await admin.get("/api/connection-profiles")).json())
        # node-table kinds: the manual data on a device (api/infra.py audit path)
        if sp.node_table:
            d = await make_device(admin, name=f"leak-{kind}")
            url = f"/api/devices/{d['id']}/node-credentials/{kind}"
            for b in BODIES[kind](kind):
                r = await admin.put(url, json={"credentials": b})
                assert r.status_code == 200, r.text
                responses.append(r.json())
                seen += _values(b, kind)
            responses.append((await admin.get(f"/api/devices/{d['id']}/node-credentials")).json())
            r = await admin.put(url, json={"credentials": None})  # back to inherit
            assert r.status_code == 200, r.text
        r = await admin.delete(f"/api/connection-profiles/{pid}")
        assert r.status_code == 204, r.text

        _assert_absent("API response", json.dumps(responses), seen)
        rows = (await admin.get("/api/audit", params={"page_size": 200})).json()
        actions = {i["action"] for i in rows["items"]}
        assert {"connection_profile.create", "connection_profile.update"} <= actions
        assert "connection_profile.delete" in actions
        if sp.node_table:
            assert "device.update" in actions
        _assert_absent("audit list", json.dumps(rows), seen)
        csv = await admin.get("/api/audit/export.csv")
        assert csv.status_code == 200
        _assert_absent("audit export", csv.text, seen)
        async with rt.sessionmaker() as s:
            stored = (await s.execute(text("SELECT changes::text FROM audit_log"))).scalars().all()
        _assert_absent("audit_log.changes", "\n".join(stored), seen)
        # the update rows still say *that* a secret changed
        assert audit.MASK in "\n".join(stored)
        logs = "\n".join(
            f"{rec.getMessage()} {rec.args!r} {rec.__dict__.get('extra', '')}"
            for rec in caplog.records
        )
        _assert_absent("logs", logs, seen)
    finally:
        for f in FEATURES:
            rt.features.values.pop(f, None)
