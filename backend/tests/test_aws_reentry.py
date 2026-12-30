"""[1.10.0] 1.9's `credentials_required_for_endpoint_change` on the shared AWS connections
(`netmon.aws.reentry`, architecture § 15.1.17). An admin without the secret must not be able to
point an endpoint the stored material signs for (a connection's endpoint override or proxy, the
assistant's Bedrock / control / Knowledge Base endpoint, the default connection the assistant
uses, a copied certificate) at their own host. `evil` stands for that host: it must never see a
request unless the secret was entered in the same request. Replaces 1.9's
`test_3b_reentry.py` (the authentication moved off the assistant settings)."""

from __future__ import annotations

import logging
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from sqlalchemy import text

from netmon.aws import reentry
from netmon.runtime import Runtime
from tests import test_3b_conn_api as base
from tests.aws_helpers import split
from tests.conftest import requires_db
from tests.test_3b_conn_api import (
    AKID,
    ASIA_ID,
    ASIA_SECRET,
    ASIA_TOKEN,
    SECRET,
    STATIC_KEYS,
    MockBedrock,
    _register_session,
    conn,
    conn_id,
    feats,
    pki_file,
    put_conn,
    upload,
)

mock = base.mock
env = base.env

pytestmark = requires_db
CODE = "credentials_required_for_endpoint_change"
AKID2 = "AKIAMOCKSTATIC000002"
SECRET2 = STATIC_KEYS[AKID2]


@pytest.fixture(scope="module")
def evil(tmp_path_factory: pytest.TempPathFactory) -> Any:
    m = MockBedrock(pki_dir=str(tmp_path_factory.mktemp("evil-pki")))
    m.start()
    yield m
    m.stop()


@pytest.fixture
def clean_evil(evil: Any) -> Any:
    evil.reset()
    return evil


def fields_of(r: httpx.Response) -> list[str]:
    body = r.json()
    assert r.status_code == 422 and body["error"]["code"] == CODE, (r.status_code, body)
    return [d["loc"][-1] for d in body["error"]["details"]]


def sts(url: str) -> list[dict[str, str]]:
    return [{"service": "sts", "region": "us-east-1", "url": url}]


async def upload_leaf(c: httpx.AsyncClient, mock: Any) -> None:
    files = {
        "file": ("leaf.pem", pki_file(mock, "leaf-rsa.pem")),
        "key": ("leaf.key", pki_file(mock, "leaf-rsa.key")),
    }
    r = await upload(c, files)
    assert r.status_code == 200, r.text


async def audit_text(c: httpx.AsyncClient) -> str:
    return str((await c.get("/api/audit", params={"page_size": 500})).json()["items"])


# ---------------------------------------------------------------- connection level
async def test_connection_override_and_proxy_change_need_the_secret(
    env: httpx.AsyncClient, mock: Any, clean_evil: Any
) -> None:
    c, evil = env, clean_evil
    await feats(c, audit=True)
    await put_conn(c, mock)
    cid = await conn_id(c)
    r1 = await c.patch(f"/api/cloud/connections/{cid}", json={"endpoint_overrides": sts(evil.url)})
    r2 = await c.post(
        "/api/cloud/test",
        json={
            "target": "connection",
            "connection_id": cid,
            "connection": {"endpoint_overrides": sts(evil.url)},
        },
    )
    r3 = await c.patch(
        f"/api/cloud/connections/{cid}", json={"proxy_mode": "custom", "proxy_url": evil.url}
    )
    r4 = await c.post(
        "/api/cloud/test",
        json={
            "target": "connection",
            "connection_id": cid,
            "connection": {"proxy_mode": "custom", "proxy_url": evil.url},
        },
    )
    await c.post("/api/cloud/test", json={"target": "connection", "connection_id": cid})
    assert evil.requests() == [], "requests signed with the stored secret reached the new host"
    assert fields_of(r1) == fields_of(r2) == fields_of(r3) == fields_of(r4)
    assert fields_of(r1) == ["secret_access_key"] and SECRET not in r1.text
    s = (await c.get(f"/api/cloud/connections/{cid}")).json()
    assert s["endpoint_overrides"] == sts(mock.url) and s["proxy_mode"] == "direct"
    # a draft test that carries the secret is fine (sent where the admin says)
    r = await c.post(
        "/api/cloud/test",
        json={
            "target": "connection",
            "connection_id": cid,
            "connection": {"endpoint_overrides": sts(evil.url), "secret_access_key": SECRET},
        },
    )
    assert r.status_code == 200 and r.json()["ok"], r.text
    assert evil.requests("sts_get_caller_identity")
    # entered again: allowed; the same URL again (case): free; removal: free
    body = {"endpoint_overrides": sts(evil.url), "secret_access_key": SECRET}
    r = await c.patch(f"/api/cloud/connections/{cid}", json=body)
    assert r.status_code == 200, r.text
    r = await c.patch(
        f"/api/cloud/connections/{cid}", json={"endpoint_overrides": sts(evil.url.upper() + "/")}
    )
    assert r.status_code == 200, r.text
    r = await c.patch(f"/api/cloud/connections/{cid}", json={"endpoint_overrides": []})
    assert r.status_code == 200, r.text
    assert SECRET not in await audit_text(c)


async def test_connection_session_token_entered_or_cleared(
    env: httpx.AsyncClient, mock: Any, clean_evil: Any
) -> None:
    c, evil = env, clean_evil
    _register_session(mock)
    await put_conn(
        c, mock, access_key_id=ASIA_ID, secret_access_key=ASIA_SECRET, session_token=ASIA_TOKEN
    )
    cid = await conn_id(c)
    r = await c.patch(f"/api/cloud/connections/{cid}", json={"endpoint_overrides": sts(evil.url)})
    assert fields_of(r) == ["secret_access_key", "session_token"]
    body = {"endpoint_overrides": sts(evil.url), "secret_access_key": ASIA_SECRET}
    r = await c.patch(f"/api/cloud/connections/{cid}", json=body)
    assert fields_of(r) == ["session_token"] and ASIA_TOKEN not in r.text
    r = await c.patch(f"/api/cloud/connections/{cid}", json={**body, "session_token": ""})
    assert r.status_code == 200 and r.json()["session_token_set"] is False, r.text
    assert evil.requests() == []


async def test_connection_mode_switch_back_onto_the_stored_secret(
    env: httpx.AsyncClient, mock: Any
) -> None:
    """The stored secret stays in the row while the connection is `default_chain`; switching
    back while an endpoint (the assistant's) is configured needs it entered again."""
    c = env
    await put_conn(c, mock)
    cid = await conn_id(c)
    r = await c.patch(f"/api/cloud/connections/{cid}", json={"auth_mode": "default_chain"})
    assert r.status_code == 200, r.text
    r = await c.patch(f"/api/cloud/connections/{cid}", json={"auth_mode": "access_key"})
    assert fields_of(r) == ["secret_access_key"]
    r = await c.patch(
        f"/api/cloud/connections/{cid}",
        json={"auth_mode": "access_key", "secret_access_key": SECRET},
    )
    assert r.status_code == 200, r.text


async def test_roles_anywhere_certificate_and_csr(
    env: httpx.AsyncClient, mock: Any, clean_evil: Any
) -> None:
    c, evil = env, clean_evil
    await put_conn(c, mock, "roles_anywhere")  # endpoints first, the certificate after
    await upload_leaf(c, mock)
    cid = await conn_id(c)
    assert (
        await c.post("/api/cloud/test", json={"target": "connection", "connection_id": cid})
    ).json()["ok"]
    bad = [{"service": "rolesanywhere", "region": "us-east-1", "url": evil.url}]
    r1 = await c.patch(f"/api/cloud/connections/{cid}", json={"endpoint_overrides": bad})
    r2 = await c.post(
        "/api/cloud/test",
        json={
            "target": "connection",
            "connection_id": cid,
            "connection": {"endpoint_overrides": bad},
        },
    )
    # the assistant's endpoint too (the session credentials derived from the key go there)
    r3 = await c.put("/api/assistant/settings", json={"endpoint_url": evil.url})
    assert evil.requests() == [], "a request signed with the stored key reached the new host"
    assert fields_of(r1) == fields_of(r2) == fields_of(r3) == ["certificate"]
    assert "upload" in r1.json()["error"]["details"][0]["msg"]
    assert "Settings → AWS" in r3.json()["error"]["details"][0]["msg"]
    r = await c.post(f"/api/cloud/connections/{cid}/cert/csr", json={"common_name": "netmon-x"})
    assert r.status_code == 200, r.text
    r = await c.patch(f"/api/cloud/connections/{cid}", json={"endpoint_overrides": bad})
    assert fields_of(r) == ["certificate", "csr"]
    # delete both, save, upload again
    assert (await c.delete(f"/api/cloud/connections/{cid}/cert/csr")).status_code == 204
    assert (await c.delete(f"/api/cloud/connections/{cid}/cert")).status_code == 204
    ok = [{"service": "rolesanywhere", "region": "us-east-1", "url": mock.url + "/"}]
    r = await c.patch(f"/api/cloud/connections/{cid}", json={"endpoint_overrides": ok})
    assert r.status_code == 200, r.text
    await upload_leaf(c, mock)


async def test_certificate_copy_is_not_a_reentry(
    env: httpx.AsyncClient, mock: Any, clean_evil: Any
) -> None:
    c, evil = env, clean_evil
    await put_conn(c, mock, "roles_anywhere")
    await upload_leaf(c, mock)
    src = await conn_id(c)
    body = {
        "name": "Elsewhere",
        "auth_mode": "roles_anywhere",
        "region": "us-east-1",
        "endpoint_overrides": [
            {"service": "rolesanywhere", "region": "us-east-1", "url": evil.url}
        ],
    }
    r = await c.post("/api/cloud/connections", json=body)
    assert r.status_code == 201, r.text
    dst = r.json()["id"]
    r = await c.post(f"/api/cloud/connections/{dst}/cert/copy", json={"from_connection_id": src})
    assert fields_of(r) == ["from_connection_id"]
    # same endpoints as the source: allowed
    r = await c.patch(
        f"/api/cloud/connections/{dst}",
        json={"endpoint_overrides": [{"service": "sts", "region": "us-east-1", "url": mock.url}]},
    )
    assert r.status_code == 200, r.text
    r = await c.post(f"/api/cloud/connections/{dst}/cert/copy", json={"from_connection_id": src})
    assert r.status_code == 200, r.text
    assert evil.requests() == []


# ---------------------------------------------------------------- [1.10.0] proof of possession
KEY = reentry.KEY_INPUT


def key_forms(pem: bytes) -> dict[str, str]:
    """The stored key in PKCS#8 and PKCS#1 (traditional) PEM, with CRLF / indentation noise,
    and the same key encrypted (never a match: no password input)."""
    k = serialization.load_pem_private_key(pem, None)
    p8 = k.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()  # fmt: skip
    p1 = k.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    ).decode()  # fmt: skip
    enc = k.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.BestAvailableEncryption(b"pw-not-sent"),
    ).decode()  # fmt: skip
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()  # fmt: skip
    assert "BEGIN RSA PRIVATE KEY" in p1 and "BEGIN PRIVATE KEY" in p8
    return {
        "pkcs8": "\n  " + p8.replace("\n", "\r\n") + "\n\n",
        "pkcs1": p1,
        "encrypted": enc,
        "other": other,
        "garbage": "-----BEGIN PRIVATE KEY-----\nnot a key\n-----END PRIVATE KEY-----\n",
    }


def fragments(pem: str) -> list[str]:
    """Distinctive pieces of a key PEM (every base64 line, a slice of the joined body)."""
    lines = [x.strip() for x in pem.splitlines() if x.strip() and not x.startswith("-----")]
    body = "".join(lines)
    return [*lines, body[40:80]]


async def conn_row(rt: Runtime, cid: int) -> str:
    """The stored settings (secrets as ciphertext) and AAD scope of a connection."""
    async with rt.engine.connect() as db:
        r = await db.execute(
            text("SELECT settings::text || aad_scope FROM cloud_connections WHERE id = :i"),
            {"i": cid},
        )
        return str(r.scalar_one())


async def leaks(rt: Runtime, c: httpx.AsyncClient, caplog: Any, forms: dict[str, str]) -> None:
    async with rt.engine.connect() as db:
        events = " ".join(
            r[0] for r in (await db.execute(text("SELECT row_to_json(e)::text FROM events e")))
        )
        rows = " ".join(
            r[0]
            for r in (
                await db.execute(text("SELECT row_to_json(c)::text FROM cloud_connections c"))
            )
        )
        asst = " ".join(
            r[0] for r in (await db.execute(text("SELECT row_to_json(s)::text FROM settings s")))
        )
    where = {
        "audit": await audit_text(c),
        "audit_csv": (await c.get("/api/audit/export.csv")).text,
        "events": events,
        "logs": caplog.text,
        "connections": rows,
        "settings": asst,
    }
    for name in ("pkcs8", "pkcs1", "other"):
        for frag in fragments(forms[name]):
            for w, blob in where.items():
                assert frag not in blob, (w, name)


async def test_connection_certificate_key_proof(
    rt: Runtime,
    env: httpx.AsyncClient,
    mock: Any,
    clean_evil: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Owner decision (1.10.0): the uploaded certificate's private key in the request replaces
    delete-and-upload-again; it is compared (key material, any PEM form), never stored."""
    c, evil = env, clean_evil
    caplog.set_level(logging.DEBUG)
    await feats(c, audit=True)
    await put_conn(c, mock, "roles_anywhere")
    await upload_leaf(c, mock)
    cid = await conn_id(c)
    forms = key_forms(pki_file(mock, "leaf-rsa.key"))
    before = await conn_row(rt, cid)
    bad = [{"service": "rolesanywhere", "region": "us-east-1", "url": evil.url}]
    seen: list[str] = []
    for name in ("other", "encrypted", "garbage"):
        r1 = await c.patch(
            f"/api/cloud/connections/{cid}", json={"endpoint_overrides": bad, KEY: forms[name]}
        )
        r2 = await c.post(
            "/api/cloud/test",
            json={
                "target": "connection",
                "connection_id": cid,
                "connection": {"endpoint_overrides": bad, KEY: forms[name]},
            },
        )
        assert fields_of(r1) == fields_of(r2) == ["certificate"], name
        assert r1.json()["error"]["details"][0]["msg"] == reentry.CONNECTION_MSG["certificate"]
        seen += [r1.text, r2.text]
    assert evil.requests() == [], "a request signed with the stored key reached the new host"
    assert await conn_row(rt, cid) == before  # nothing saved
    # the matching key, PKCS#8 (with CRLF / blank noise): a draft test goes where it says
    r = await c.post(
        "/api/cloud/test",
        json={
            "target": "connection",
            "connection_id": cid,
            "connection": {"endpoint_overrides": bad, KEY: forms["pkcs8"]},
        },
    )
    assert r.status_code == 200, r.text
    seen.append(r.text)
    assert evil.requests(), "the proven draft test was not sent"
    assert await conn_row(rt, cid) == before
    # the matching key, PKCS#1: the endpoint change is saved, the key is not
    r = await c.patch(
        f"/api/cloud/connections/{cid}", json={"endpoint_overrides": bad, KEY: forms["pkcs1"]}
    )
    assert r.status_code == 200, r.text
    seen.append(r.text)
    after = await conn_row(rt, cid)
    enc = lambda row: row.split('"ra_key_enc":')[1].split(",")[0]  # noqa: E731
    assert enc(after) == enc(before)  # the ciphertext is unchanged (not re-encrypted)
    assert KEY not in after and after.count("PRIVATE") == before.count("PRIVATE") == 0
    s = (await c.get(f"/api/cloud/connections/{cid}")).json()
    assert s["endpoint_overrides"] == bad and KEY not in str(s)
    seen.append(str(s))
    # back to the mock with the PKCS#8 form
    ok = [{"service": "rolesanywhere", "region": "us-east-1", "url": mock.url}]
    r = await c.patch(
        f"/api/cloud/connections/{cid}", json={"endpoint_overrides": ok, KEY: forms["pkcs8"]}
    )
    assert r.status_code == 200, r.text
    seen.append(r.text)
    for name in ("pkcs8", "pkcs1", "other"):
        for frag in fragments(forms[name]):
            assert frag not in " ".join(seen), name
    await leaks(rt, c, caplog, forms)


async def test_csr_key_cannot_be_proven(env: httpx.AsyncClient, mock: Any, clean_evil: Any) -> None:
    """A Generate CSR key never left the server: a new CSR as before (the uploaded key proves
    only the uploaded certificate)."""
    c, evil = env, clean_evil
    await put_conn(c, mock, "roles_anywhere")
    await upload_leaf(c, mock)
    cid = await conn_id(c)
    r = await c.post(f"/api/cloud/connections/{cid}/cert/csr", json={"common_name": "netmon-x"})
    assert r.status_code == 200, r.text
    forms = key_forms(pki_file(mock, "leaf-rsa.key"))
    bad = [{"service": "rolesanywhere", "region": "us-east-1", "url": evil.url}]
    r = await c.patch(
        f"/api/cloud/connections/{cid}", json={"endpoint_overrides": bad, KEY: forms["pkcs8"]}
    )
    assert fields_of(r) == ["csr"]
    assert r.json()["error"]["details"][0]["msg"] == reentry.CONNECTION_MSG["csr"]
    assert evil.requests() == []


async def test_assistant_moves_onto_a_certificate_in_one_step(
    rt: Runtime,
    env: httpx.AsyncClient,
    mock: Any,
    clean_evil: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The case of spec 90: an ON assistant with its own Bedrock endpoint moves onto a Roles
    Anywhere connection in one step (Test + save carry the private key), instead of OFF → delete
    the certificate → save → upload again → Test → ON."""
    c = env
    caplog.set_level(logging.DEBUG)
    settings = await put_conn(c, mock)  # "Default": access key; assistant endpoints = the mock
    await base.enable(c, settings)
    cf, _ = split({**conn(mock, "roles_anywhere"), "sts_endpoint_url": mock.url})
    r = await c.post("/api/cloud/connections", json={**cf, "name": "Cert"})
    assert r.status_code == 201, r.text
    rid = r.json()["id"]
    files = {
        "file": ("leaf.pem", pki_file(mock, "leaf-rsa.pem")),
        "key": ("leaf.key", pki_file(mock, "leaf-rsa.key")),
    }
    assert (await c.post(f"/api/cloud/connections/{rid}/cert", files=files)).status_code == 200
    forms = key_forms(pki_file(mock, "leaf-rsa.key"))
    before = await conn_row(rt, rid)
    move = {"connection_id": rid}
    seen: list[str] = []
    r = await c.post("/api/assistant/test", json={"settings": move})
    assert fields_of(r) == ["certificate"]
    assert r.json()["error"]["details"][0]["msg"] == reentry.CONSUMER_MSG["certificate"]
    for name in ("other", "encrypted"):
        r1 = await c.post("/api/assistant/test", json={"settings": {**move, KEY: forms[name]}})
        r2 = await c.put("/api/assistant/settings", json={**move, KEY: forms[name]})
        assert fields_of(r1) == fields_of(r2) == ["certificate"], name
        seen += [r1.text, r2.text]
    r = await c.post("/api/assistant/test", json={"settings": {**move, KEY: forms["pkcs1"]}})
    assert r.status_code == 200 and r.json()["ok"], r.text
    seen.append(r.text)
    test_id = r.json()["test_id"]
    r = await c.put(
        "/api/assistant/settings", json={**move, KEY: forms["pkcs8"], "test_id": test_id}
    )
    assert r.status_code == 200, r.text
    assert r.json()["connection_id"] == rid and r.json()["enabled"] is True
    seen.append(r.text)
    assert await conn_row(rt, rid) == before  # the connection is not changed
    # the Knowledge Base endpoint (signed with the same certificate) and the default connection
    r = await c.put(
        "/api/assistant/knowledge",
        json={"knowledge_base_id": "QAKBTEST01", "endpoint_url": clean_evil.url},
    )
    assert fields_of(r) == ["certificate"]
    r = await c.put(
        "/api/assistant/knowledge",
        json={"knowledge_base_id": "QAKBTEST01", "endpoint_url": clean_evil.url,
              KEY: forms["pkcs1"]},
    )  # fmt: skip
    assert r.status_code == 200, r.text
    seen.append(r.text)
    for name in ("pkcs8", "pkcs1", "other"):
        for frag in fragments(forms[name]):
            assert frag not in " ".join(seen), name
    await leaks(rt, c, caplog, forms)
    await feats(c, assistant=False)


async def test_set_default_with_certificate_key(
    env: httpx.AsyncClient, mock: Any, clean_evil: Any
) -> None:
    c = env
    await put_conn(c, mock)  # the assistant uses the default implicitly, with endpoints
    cf, _ = split({**conn(mock, "roles_anywhere"), "sts_endpoint_url": mock.url})
    rid = (await c.post("/api/cloud/connections", json={**cf, "name": "Cert"})).json()["id"]
    files = {
        "file": ("leaf.pem", pki_file(mock, "leaf-rsa.pem")),
        "key": ("leaf.key", pki_file(mock, "leaf-rsa.key")),
    }
    assert (await c.post(f"/api/cloud/connections/{rid}/cert", files=files)).status_code == 200
    forms = key_forms(pki_file(mock, "leaf-rsa.key"))
    r = await c.post(f"/api/cloud/connections/{rid}/default", json={KEY: forms["other"]})
    assert fields_of(r) == ["certificate"]
    r = await c.post(f"/api/cloud/connections/{rid}/default", json={KEY: forms["pkcs1"]})
    assert r.status_code == 200 and r.json()[0]["id"] == rid, r.text
    assert clean_evil.requests() == []


async def issue_for_csr(c: httpx.AsyncClient, mock: Any, cid: int) -> None:
    """Generate a CSR on the connection, sign it with the mock's issuing CA, upload the issued
    certificate without a key (the key stays the server's CSR key)."""
    from datetime import UTC, datetime, timedelta

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes

    r = await c.post(f"/api/cloud/connections/{cid}/cert/csr", json={"common_name": "netmon-csr"})
    assert r.status_code == 200, r.text
    csr = x509.load_pem_x509_csr((await c.get(f"/api/cloud/connections/{cid}/cert/csr")).content)
    ca = x509.load_pem_x509_certificate(pki_file(mock, "issuing.pem"))
    ca_key: Any = serialization.load_pem_private_key(pki_file(mock, "issuing.key"), None)
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(csr.subject)
        .issuer_name(ca.subject)
        .public_key(csr.public_key())
        .serial_number(0xC5C5)
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=200))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(csr.extensions.get_extension_for_class(x509.KeyUsage).value, critical=True)
        .add_extension(
            csr.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value, critical=False
        )
        .sign(ca_key, hashes.SHA256())
    )
    pem = cert.public_bytes(serialization.Encoding.PEM)
    r = await c.post(f"/api/cloud/connections/{cid}/cert", files={"file": ("issued.pem", pem)})
    assert r.status_code == 200, r.text


async def key_source(rt: Runtime, cid: int) -> Any:
    async with rt.engine.connect() as db:
        r = await db.execute(
            text("SELECT settings->>'ra_key_source' FROM cloud_connections WHERE id = :i"),
            {"i": cid},
        )
        return r.scalar_one()


async def test_certificate_key_source(
    rt: Runtime, env: httpx.AsyncClient, mock: Any, clean_evil: Any
) -> None:
    """[1.10.0] `ra_key_source` records where the stored certificate's key came from: an upload
    with the key ("upload", a proof can match), a CSR ("csr", the key never left the server:
    the `certificate` message says delete + new CSR, no key offer); cleared with the certificate,
    copied with it, exposed read-only as `certificate_key_source`."""
    c, evil = env, clean_evil
    await put_conn(c, mock, "roles_anywhere")
    cid = await conn_id(c)
    url = f"/api/cloud/connections/{cid}"
    assert (await c.get(url)).json()["certificate_key_source"] is None  # no certificate
    await upload_leaf(c, mock)
    view = await c.get(url)
    assert view.json()["certificate_key_source"] == "upload"
    assert await key_source(rt, cid) == "upload"
    assert "ra_key_source" not in view.text and "PRIVATE" not in view.text
    for frag in fragments(pki_file(mock, "leaf-rsa.key").decode()):
        assert frag not in view.text
    bad = [{"service": "rolesanywhere", "region": "us-east-1", "url": evil.url}]
    r = await c.patch(url, json={"endpoint_overrides": bad})
    assert fields_of(r) == ["certificate"]
    assert r.json()["error"]["details"][0]["msg"] == reentry.CONNECTION_MSG["certificate"]
    # deleted: cleared
    assert (await c.delete(f"{url}/cert")).status_code == 204
    assert await key_source(rt, cid) is None
    assert (await c.get(url)).json()["certificate_key_source"] is None
    # issued for a Generate CSR: "csr"; the messages offer no key
    await issue_for_csr(c, mock, cid)
    view = await c.get(url)
    assert view.json()["certificate_key_source"] == "csr" and view.json()["csr"] is None
    assert await key_source(rt, cid) == "csr"
    assert "PRIVATE" not in view.text
    r1 = await c.patch(url, json={"endpoint_overrides": bad})
    r2 = await c.post(
        "/api/cloud/test",
        json={
            "target": "connection",
            "connection_id": cid,
            "connection": {"endpoint_overrides": bad},
        },
    )
    r3 = await c.put("/api/assistant/settings", json={"endpoint_url": evil.url})
    assert fields_of(r1) == fields_of(r2) == fields_of(r3) == ["certificate"]
    for r in (r1, r2):
        assert r.json()["error"]["details"][0]["msg"] == reentry.CSR_CERT_CONNECTION_MSG
    assert r3.json()["error"]["details"][0]["msg"] == reentry.CSR_CERT_CONSUMER_MSG
    assert "private key" not in reentry.CSR_CERT_CONNECTION_MSG
    assert "new CSR" in reentry.CSR_CERT_CONSUMER_MSG
    # a key offered anyway (the uploaded leaf's) never matches the server's CSR key
    forms = key_forms(pki_file(mock, "leaf-rsa.key"))
    r = await c.patch(url, json={"endpoint_overrides": bad, KEY: forms["pkcs8"]})
    assert fields_of(r) == ["certificate"]
    assert evil.requests() == []
    # a copy carries the origin of its key
    sts_mock = [{"service": "sts", "region": "us-east-1", "url": mock.url}]
    body = {"name": "Copy", "auth_mode": "roles_anywhere", "region": "us-east-1"}
    body["endpoint_overrides"] = sts_mock
    dst = (await c.post("/api/cloud/connections", json=body)).json()["id"]
    r = await c.post(f"/api/cloud/connections/{dst}/cert/copy", json={"from_connection_id": cid})
    assert r.status_code == 200, r.text
    assert r.json()["certificate_key_source"] == "csr" and await key_source(rt, dst) == "csr"


def test_key_source_details_units() -> None:
    v = {"auth_mode": "roles_anywhere", "ra_key_source": "csr"}
    assert reentry.details(["certificate"], view=v)[0]["msg"] == reentry.CSR_CERT_CONNECTION_MSG
    assert (
        reentry.details(["certificate"], consumer=True, view=v)[0]["msg"]
        == reentry.CSR_CERT_CONSUMER_MSG
    )
    for src in ("upload", None):
        u = {**v, "ra_key_source": src}
        assert (
            reentry.details(["certificate"], view=u)[0]["msg"]
            == reentry.CONNECTION_MSG["certificate"]
        )
    assert reentry.details(["csr"], view=v)[0]["msg"] == reentry.CONNECTION_MSG["csr"]


def test_key_proof_units() -> None:
    """`key_proven` with views whose stored key is encrypted like the real ones."""
    from netmon.aws import connections as conns

    sk = "unit-test-secret-key-" + "0" * 32
    k = ec.generate_private_key(ec.SECP256R1())
    p8 = k.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()  # fmt: skip
    sec1 = k.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    ).decode()  # fmt: skip
    der = k.private_bytes(
        serialization.Encoding.DER, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )  # fmt: skip
    scope = conns.new_scope()
    v = {
        "auth_mode": "roles_anywhere",
        "_aad_scope": scope,
        "ra_key_enc": conns.encrypt_field(scope, "ra_key_enc", p8, sk),
    }
    assert reentry.key_proven(v, p8, sk) and reentry.key_proven(v, "  " + sec1 + "\n", sk)
    assert not reentry.key_proven(v, der.hex(), sk)
    other = ec.generate_private_key(ec.SECP256R1()).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()  # fmt: skip
    for given in (other, "", None, 5, "x" * (reentry.KEY_INPUT_MAX + 1)):
        assert not reentry.key_proven(v, given, sk)
    assert not reentry.key_proven(v, p8, "another-secret-key-" + "1" * 32)  # unreadable
    assert not reentry.key_proven({**v, "ra_key_enc": None}, p8, sk)
    assert reentry.proven(v, {KEY: sec1}, sk) == {"certificate"}
    moved = {**v, "endpoint_overrides": sts("https://x.example")}
    assert reentry.connection_required(v, moved, {}) == ["certificate"]
    assert reentry.connection_required(v, moved, {}, None, {"certificate"}) == []
    # a CSR key is never proven by an uploaded key
    csr = {**moved, "ra_csr_key_enc": "c"}
    assert reentry.connection_required(v, csr, {}, None, {"certificate"}) == ["csr"]
    assert reentry.consumer_required({}, {"endpoint_url": "https://b"}, None, v, {}, sk) == [
        "certificate"
    ]
    assert (
        reentry.consumer_required({}, {"endpoint_url": "https://b"}, None, v, {KEY: sec1}, sk) == []
    )


# ---------------------------------------------------------------- consumer level (assistant)
@pytest.mark.parametrize("field", ["endpoint_url", "control_endpoint_url"])
async def test_assistant_endpoint_change_needs_the_connection_secret(
    env: httpx.AsyncClient, mock: Any, clean_evil: Any, field: str
) -> None:
    c, evil = env, clean_evil
    await feats(c, audit=True)
    await put_conn(c, mock)
    r = await c.put("/api/assistant/settings", json={field: evil.url + "/"})
    r1 = await c.post("/api/assistant/test", json={"settings": {field: evil.url}})
    r2 = await c.post("/api/assistant/models", json={"settings": {field: evil.url}})
    await c.post("/api/assistant/test", json={})
    await c.post("/api/assistant/models", json={})
    assert evil.requests() == [], "requests signed with the stored secret reached the new host"
    assert fields_of(r) == fields_of(r1) == fields_of(r2) == ["secret_access_key"]
    assert (await c.get("/api/assistant/settings")).json()[field] == mock.url  # nothing saved
    # the assistant owns no secret: the entered one must be the connection's
    r = await c.put("/api/assistant/settings", json={field: evil.url, "secret_access_key": SECRET2})
    assert fields_of(r) == ["secret_access_key"] and SECRET2 not in r.text
    r = await c.put("/api/assistant/settings", json={field: evil.url, "secret_access_key": SECRET})
    assert r.status_code == 200, r.text
    assert SECRET not in r.text
    r = await c.put("/api/assistant/settings", json={field: evil.url.upper() + "/"})
    assert r.status_code == 200, r.text
    r = await c.put("/api/assistant/settings", json={field: None})
    assert r.status_code == 200 and r.json()[field] is None, r.text
    text = await audit_text(c)
    assert SECRET not in text and SECRET2 not in text


async def test_assistant_session_token_must_match(
    env: httpx.AsyncClient, mock: Any, clean_evil: Any
) -> None:
    c, evil = env, clean_evil
    _register_session(mock)
    await put_conn(
        c, mock, access_key_id=ASIA_ID, secret_access_key=ASIA_SECRET, session_token=ASIA_TOKEN
    )
    r = await c.put("/api/assistant/settings", json={"endpoint_url": evil.url})
    assert fields_of(r) == ["secret_access_key", "session_token"]
    body = {"endpoint_url": evil.url, "secret_access_key": ASIA_SECRET, "session_token": "QQ=="}
    r = await c.put("/api/assistant/settings", json=body)
    assert fields_of(r) == ["session_token"]
    r = await c.put("/api/assistant/settings", json={**body, "session_token": ASIA_TOKEN})
    assert r.status_code == 200 and ASIA_TOKEN not in r.text, r.text
    assert evil.requests() == []


async def test_knowledge_base_endpoint(env: httpx.AsyncClient, mock: Any, clean_evil: Any) -> None:
    c, evil = env, clean_evil
    r = await c.put(
        "/api/assistant/knowledge",
        json={"knowledge_base_id": "QAKBTEST01", "endpoint_url": mock.url},
    )
    assert r.status_code == 200, r.text  # no connection yet: free
    await base.enable(c, await put_conn(c, mock))
    r1 = await c.post(
        "/api/assistant/knowledge/test", json={"settings": {"endpoint_url": evil.url}}
    )
    r2 = await c.put("/api/assistant/knowledge", json={"endpoint_url": evil.url})
    await c.post("/api/assistant/knowledge/test", json={})
    assert evil.requests() == [], "a Retrieve signed with the stored secret reached the new host"
    assert fields_of(r1) == fields_of(r2) == ["secret_access_key"]
    r = await c.put(
        "/api/assistant/knowledge", json={"endpoint_url": evil.url, "secret_access_key": "x" * 40}
    )
    assert fields_of(r) == ["secret_access_key"] and "x" * 40 not in r.text
    r = await c.post(
        "/api/assistant/knowledge/test",
        json={"settings": {"endpoint_url": evil.url, "secret_access_key": SECRET}},
    )
    assert r.status_code == 200 and evil.requests("retrieve"), r.text
    r = await c.put("/api/assistant/knowledge", json={"endpoint_url": None})
    assert r.status_code == 200, r.text
    assert SECRET not in await audit_text(c)
    await feats(c, assistant=False)


async def test_moving_the_assistant_onto_other_material(
    env: httpx.AsyncClient, mock: Any, clean_evil: Any
) -> None:
    """`connection_id` and the default connection: another connection's material reaching the
    assistant's endpoints needs that secret; the same material (same key) is free."""
    c, evil = env, clean_evil
    await feats(c, audit=True)
    await put_conn(c, mock)  # "Default", AKID / SECRET; assistant endpoints = the mock
    base_body = {"auth_mode": "access_key", "region": "us-east-1", "proxy_mode": "direct"}
    other = await c.post(
        "/api/cloud/connections",
        json={**base_body, "name": "Other", "access_key_id": AKID2, "secret_access_key": SECRET2},
    )
    same = await c.post(
        "/api/cloud/connections",
        json={**base_body, "name": "Same", "access_key_id": AKID, "secret_access_key": SECRET},
    )
    oid, sid = other.json()["id"], same.json()["id"]
    r = await c.put("/api/assistant/settings", json={"connection_id": oid})
    assert fields_of(r) == ["secret_access_key"]
    r = await c.post("/api/assistant/test", json={"settings": {"connection_id": oid}})
    assert fields_of(r) == ["secret_access_key"]
    r = await c.put("/api/assistant/settings", json={"connection_id": sid})
    assert r.status_code == 200, r.text  # same secret
    r = await c.put(
        "/api/assistant/settings", json={"connection_id": oid, "secret_access_key": SECRET2}
    )
    assert r.status_code == 200, r.text
    # back to the implicit default, then make "Other" the default
    r = await c.put(
        "/api/assistant/settings", json={"connection_id": None, "secret_access_key": SECRET}
    )
    assert r.status_code == 200, r.text
    r = await c.post(f"/api/cloud/connections/{oid}/default")
    assert fields_of(r) == ["secret_access_key"]
    assert r.json()["error"]["details"][0]["msg"] == reentry.CONSUMER_MSG["secret_access_key"]
    r = await c.post(f"/api/cloud/connections/{oid}/default", json={"secret_access_key": SECRET2})
    assert r.status_code == 200 and r.json()[0]["id"] == oid, r.text
    assert evil.requests() == []
    text = await audit_text(c)
    assert SECRET not in text and SECRET2 not in text


# ---------------------------------------------------------------- default_chain (audited)
async def test_default_chain_connection_override_and_probe_are_audited(
    env: httpx.AsyncClient, mock: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = env
    await feats(c, audit=True)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", AKID)
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", SECRET)
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    await put_conn(c, mock, "default_chain")
    cid = await conn_id(c)
    url = "https://user:pw@10.9.8.7:8443/p?X=tok"
    rows = (
        await c.get("/api/audit", params={"action": reentry.OVERRIDE_ACTION, "page_size": 50})
    ).json()["items"]
    assert len(rows) == 1 and rows[0]["changes"]["override:sts:us-east-1"] == [
        None,
        reentry._host(mock.url),  # noqa: SLF001
    ]
    r = await c.post("/api/cloud/test", json={"target": "connection", "connection_id": cid})
    assert r.status_code == 200 and r.json()["ok"], r.text
    probes = (
        await c.get("/api/audit", params={"action": reentry.PROBE_ACTION, "page_size": 50})
    ).json()["items"]
    assert len(probes) == 1 and probes[0]["changes"]["draft"] == [None, False]
    assert probes[0]["reason"] == reentry.REASON
    # an override change is not blocked (nothing stored) but audited, host only
    assert reentry.override_changes(
        {"auth_mode": "default_chain"},
        {"auth_mode": "default_chain", "endpoint_overrides": [
            {"service": "sts", "region": "us-east-1", "url": url}]},
    ) == {
        "override:sts:us-east-1": [None, "https://10.9.8.7:8443"],
        "note": [None, reentry.OVERRIDE_NOTE],
    }  # fmt: skip
    text = await audit_text(c)
    assert SECRET not in text and AKID not in text


# ---------------------------------------------------------------- pure rule
def test_reentry_rule_units() -> None:
    ak = {"auth_mode": "access_key", "secret_access_key_enc": "x", "endpoint_overrides": []}
    moved = {**ak, "endpoint_overrides": sts("https://a.example")}
    assert reentry.connection_required(ak, moved, {}) == ["secret_access_key"]
    assert reentry.connection_required(ak, moved, {"secret_access_key": "s"}) == []
    assert reentry.connection_required(moved, ak, {}) == []  # removed: free
    same = {**moved, "endpoint_overrides": sts("HTTPS://A.example/")}
    assert reentry.connection_required(moved, same, {}) == []
    proxy = {**ak, "proxy_mode": "custom", "proxy_url": "http://p.example:3128"}
    assert reentry.connection_required(ak, proxy, {}) == ["secret_access_key"]
    ra = {"auth_mode": "roles_anywhere", "ra_key_enc": "k", "ra_csr_key_enc": "c"}
    assert reentry.connection_required(ra, {**ra, "endpoint_overrides": sts("https://x")}, {}) == [
        "certificate",
        "csr",
    ]
    dc = {**ak, "auth_mode": "default_chain"}
    assert reentry.connection_required(dc, {**dc, "endpoint_overrides": sts("https://x")}, {}) == []
    # switching back onto the stored secret: only while an endpoint is configured
    assert reentry.connection_required(dc, ak, {}) == []
    assert reentry.connection_required(dc, ak, {}, {"endpoint_url": "https://b"}) == [
        "secret_access_key"
    ]
