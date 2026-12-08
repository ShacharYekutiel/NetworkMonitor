"""[infra-F0] F0-08 credentials: kind `http_api` (profile + node rows + test), the resolver
(inherit / manual / profile through groups and devices), secrets write-only and sealed (AAD
owner), rekey / transform_all coverage, TLS of `http_get` from the credential (verify + CA,
pinned certificate, nothing sent to a wrong certificate)."""

from __future__ import annotations

import datetime as dt
import ipaddress
import json
import secrets
import socket
import sys
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.infra import credentials as cr
from netmon.infra import http_test
from netmon.infra.collector.interface import DeviceRef, ExecCtx, ResolvedQuery
from netmon.infra.kinds import http_get, tlspin
from netmon.services import secretbox
from tests.conftest import default_group_id, make_device, requires_db

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "sim" / "httpapp"))
from harness import Appliance, start_appliance  # noqa: E402

PW = "s3cret-Pw-for-tests"  # test credential, never a real one
TOKEN = "t0ken-for-tests-only"


# ---------------------------------------------------------------- pure
def _in(**kw: Any) -> cr.HttpApiIn:
    return cr.HttpApiIn.model_validate(kw)


def _code(exc: Any) -> tuple[int, list[Any]]:
    return exc.status, exc.details[0]["loc"]


def test_prepare_rules() -> None:
    from netmon.api.errors import ApiError

    loc = ("body", "credentials")
    out = cr.prepare(_in(auth="basic", username="mon", password=PW), None, loc)
    assert out["password"] == PW and out["verify_tls"] is True
    # secrets: omitted / null keep, "" clears, a string replaces
    kept = cr.prepare(_in(username="other"), out, loc)
    assert kept["password"] == PW and kept["username"] == "other"
    assert cr.prepare(_in(password=None), out, loc)["password"] == PW
    with pytest.raises(ApiError):  # cleared password is fine, but basic still needs a username
        cr.prepare(_in(username=""), out, loc)
    assert cr.prepare(_in(password=""), out, loc)["password"] is None
    with pytest.raises(ApiError) as e:
        cr.prepare(_in(verify_tls=False), None, loc)
    assert _code(e.value) == (422, ["body", "credentials", "verify_tls"])
    pin = ":".join(["AB"] * 32)
    pinned = cr.prepare(_in(verify_tls=False, pinned_sha256=pin), None, loc)
    assert pinned["pinned_sha256"] == "ab" * 32
    with pytest.raises(ApiError) as e:
        cr.prepare(_in(pinned_sha256="xyz"), None, loc)
    assert _code(e.value)[1][-1] == "pinned_sha256"
    with pytest.raises(ApiError) as e:
        cr.prepare(_in(auth="bearer"), None, loc)
    assert _code(e.value)[1][-1] == "token"
    with pytest.raises(ApiError) as e:
        cr.prepare(_in(ca_pem="not a certificate"), None, loc)
    assert _code(e.value)[1][-1] == "ca_pem"
    with pytest.raises(ValueError):
        _in(verify_tls="false")  # strict boolean


def test_session_secret_by_mode() -> None:
    plain = {"auth": "none", "username": "u", "password": PW, "token": TOKEN}
    assert "password" not in cr.session_secret(plain) and "token" not in cr.session_secret(plain)
    assert cr.session_secret({**plain, "auth": "basic"})["password"] == PW
    s = cr.session_secret({**plain, "auth": "bearer"})
    assert s["token"] == TOKEN and "username" not in s


def test_httpcore_backend_hook_exists() -> None:
    """tlspin wraps httpcore's backend of the client's own transport: fail loudly if it moves."""
    c = httpx.AsyncClient()
    assert hasattr(c._transport._pool, "_network_backend")  # type: ignore[attr-defined]  # noqa: SLF001
    pinned = tlspin.client({"verify_tls": False, "pinned_sha256": "ab" * 32})
    inner = pinned._transport.inner  # type: ignore[attr-defined]  # noqa: SLF001
    assert isinstance(inner._pool._network_backend, tlspin.PinningBackend)  # noqa: SLF001


# ---------------------------------------------------------------- TLS fixtures
def _cert(tmp: Path) -> tuple[Path, Path, str, str]:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "appliance.test")])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=30))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    pem = cert.public_bytes(serialization.Encoding.PEM).decode()
    (tmp / "c.pem").write_text(pem)
    (tmp / "k.pem").write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    fp = cr.fingerprint(cert.public_bytes(serialization.Encoding.DER))
    return tmp / "c.pem", tmp / "k.pem", pem, fp


@pytest.fixture(scope="module")
def tls_app(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[Appliance, str, str]]:
    c, k, pem, fp = _cert(tmp_path_factory.mktemp("tls"))
    app = start_appliance(version="2.4.1", cert=str(c), key=str(k))
    try:
        yield app, pem, fp
    finally:
        app.stop()


async def _get(app: Appliance, secret: dict[str, Any]) -> Any:
    sess = http_get.HttpSession()
    await sess.open(DeviceRef(1, "a", "127.0.0.1", None), secret)
    q = ResolvedQuery(
        binding_id=1,
        query_id="about",
        kind="http_get",
        fields={"scheme": "https", "port": app.port, "path": "/api/about", "extract": []},
        variant=None,
        timeout_s=10,
    )
    try:
        return await http_get.execute(sess, q, ExecCtx())
    finally:
        await sess.close()


async def test_http_get_tls_from_the_credential(tls_app: tuple[Appliance, str, str]) -> None:
    app, pem, fp = tls_app
    app.reset()
    app.auth("basic", username="mon", password=PW)
    creds = {"username": "mon", "password": PW}
    # no CA: the self-signed certificate is not trusted (protection ON by default)
    r = await _get(app, creds)
    assert r.status == "error", r
    app.clear_log()
    # the CA from the credential
    r = await _get(app, {**creds, "ca_pem": pem})
    assert r.status == "ok", r
    # the CA of one credential never leaks into the process trust store
    assert (await _get(app, creds)).status == "error"
    # verification off only with the pinned certificate
    r = await _get(app, {**creds, "verify_tls": False, "pinned_sha256": fp})
    assert r.status == "ok", r
    app.clear_log()
    # a wrong pin: refused right after the handshake, before any HTTP byte (no credential sent)
    r = await _get(app, {**creds, "verify_tls": False, "pinned_sha256": "0" * 64})
    assert r.status == "error" and tlspin.PIN_MISMATCH in (r.message or ""), r
    assert app.log() == []


# ---------------------------------------------------------------- API
@pytest.fixture
async def infra(rt: Any, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    await admin.put("/api/settings", json={"feature_audit_enabled": True})
    rt.features.values["infra_servers"] = True
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_servers", None)


def _no_secret(obj: Any) -> None:
    text_ = json.dumps(obj)
    assert PW not in text_ and TOKEN not in text_, text_


@requires_db
async def test_http_api_profile_off_and_write_only(
    rt: Any, admin: httpx.AsyncClient, infra: httpx.AsyncClient
) -> None:
    body = {
        "kind": "http_api",
        "name": "API",
        "credentials": {"auth": "basic", "username": "mon", "password": PW},
    }
    rt.features.values.pop("infra_servers", None)
    r = await admin.post("/api/connection-profiles", json=body)
    assert r.status_code == 409 and r.json()["error"]["code"] == "feature_disabled"
    rt.features.values["infra_servers"] = True
    r = await infra.post("/api/connection-profiles", json=body)
    assert r.status_code == 201, r.text
    p = r.json()
    _no_secret(p)
    assert p["credentials"]["password"] is None and p["credentials"]["password_set"] is True
    async with rt.sessionmaker() as s:
        data = (
            await s.execute(
                text("SELECT data FROM connection_profiles WHERE id = :i"), {"i": p["id"]}
            )
        ).scalar_one()
    assert "password" not in data and data["password_enc"]  # encrypted only
    plain, bad = secretbox.open_with(
        rt.secret_key, data, cr.HTTP_API_FIELDS, f"conn_profile:{p['id']}"
    )
    assert not bad and plain["password"] == PW
    # PATCH without the password keeps it; audit never holds it
    r = await infra.patch(
        f"/api/connection-profiles/{p['id']}", json={"credentials": {"username": "mon2"}}
    )
    assert r.status_code == 200 and r.json()["credentials"]["password_set"] is True
    rows = (await infra.get("/api/audit", params={"entity_type": "connection_profile"})).json()
    _no_secret(rows)
    r = await infra.patch(
        f"/api/connection-profiles/{p['id']}",
        json={"credentials": {"verify_tls": False}},
    )
    assert r.status_code == 422
    assert r.json()["error"]["details"][0]["loc"] == ["body", "credentials", "verify_tls"]


@requires_db
async def test_node_credentials_modes_and_resolver(rt: Any, infra: httpx.AsyncClient) -> None:
    from netmon.models import Device

    gid = await default_group_id(infra)
    d = await make_device(infra, name="api-dev")
    url_g = f"/api/groups/{gid}/node-credentials"
    url_d = f"/api/devices/{d['id']}/node-credentials"
    items = (await infra.get(url_g)).json()["items"]
    assert [(i["kind"], i["mode"]) for i in items] == [
        ("http_api", "inherit"),
        ("vsphere", "inherit"),  # [infra-S1]
        ("storage_api", "inherit"),  # [infra-S2]
        ("winrm", "inherit"),  # [infra-S3]
        ("db", "inherit"),  # [infra-S5]
        ("ldap", "inherit"),  # [infra-S6]
        ("psrp", "inherit"),  # [infra-S6]
    ]
    assert (await infra.put(f"{url_g}/snmp", json={"credentials": {}})).status_code == 404
    # manual on the group: the device inherits it
    r = await infra.put(
        f"{url_g}/http_api",
        json={"credentials": {"auth": "bearer", "token": TOKEN}},
    )
    assert r.status_code == 200, r.text
    st = r.json()
    _no_secret(st)
    assert st["mode"] == "manual" and st["credentials"]["token_set"] is True
    dev = (await infra.get(url_d)).json()["items"][0]
    assert dev["mode"] == "inherit" and dev["effective"]["source"] == "group"
    async with rt.sessionmaker() as s:
        res = await cr.resolve_device(s, await s.get(Device, d["id"]), "http_api")
        assert res.handle is not None and res.handle.ref.startswith("node:")
        assert (await cr.open_handle(s, res.handle))["token"] == TOKEN
        row = (await s.execute(text("SELECT id, data FROM node_credentials"))).one()
    assert "token" not in row.data and row.data["token_enc"]  # sealed for the row (AAD owner)
    with pytest.raises(Exception):  # noqa: B017, PT011 - another owner cannot open it
        secretbox._dec(  # noqa: SLF001
            rt.secret_key, row.data["token_enc"], "node_credential:999999", "token"
        )
    # a profile on the device wins; manual data of the device stays dormant
    p = (
        await infra.post(
            "/api/connection-profiles",
            json={
                "kind": "http_api",
                "name": "P",
                "credentials": {"auth": "basic", "username": "u", "password": PW},
            },
        )
    ).json()
    r = await infra.put(
        f"{url_d}/http_api",
        json={"credentials": {"auth": "basic", "username": "d", "password": PW}},
    )
    assert r.json()["mode"] == "manual"
    r = await infra.put(f"{url_d}/http_api", json={"profile_id": p["id"]})
    st = r.json()
    assert (st["mode"], st["profile_name"], st["has_saved_manual"]) == ("profile", "P", True)
    assert st["credentials"] is None  # dormant data never leaves
    async with rt.sessionmaker() as s:
        res = await cr.resolve_device(s, await s.get(Device, d["id"]), "http_api")
    assert res.handle.ref == f"profile:{p['id']}" and res.name == "P"
    # leaving the profile restores the dormant manual data; credentials null -> inherit
    r = await infra.put(f"{url_d}/http_api", json={"profile_id": None})
    assert r.json()["mode"] == "manual" and r.json()["credentials"]["username"] == "d"
    r = await infra.put(f"{url_d}/http_api", json={"credentials": None})
    assert r.json()["mode"] == "inherit"
    # copy-from-profile: manual copy with the profile's secrets, re-sealed for the node
    r = await infra.post(f"{url_d}/http_api/copy-from-profile", json={"profile_id": p["id"]})
    assert r.status_code == 200 and r.json()["mode"] == "manual"
    assert r.json()["credentials"]["password_set"] is True
    # a profile of another kind
    snmp = (
        await infra.post(
            "/api/connection-profiles",
            json={"kind": "snmp", "name": "S", "credentials": {"community": "x"}},
        )
    ).json()
    r = await infra.put(f"{url_d}/http_api", json={"profile_id": snmp["id"]})
    assert r.status_code == 422 and r.json()["error"]["code"] == "profile_kind_mismatch"
    audit_rows = (await infra.get("/api/audit", params={"entity_type": "device"})).json()
    _no_secret(audit_rows)
    # OFF: every route 409
    rt.features.values.pop("infra_servers", None)
    assert (await infra.get(url_d)).status_code == 409
    assert (await infra.get(f"/api/devices/{d['id']}/infra/collection")).status_code == 409


@requires_db
async def test_rekey_and_transform_cover_node_credentials(
    rt: Any, infra: httpx.AsyncClient
) -> None:
    from netmon.services import rekey

    gid = await default_group_id(infra)
    r = await infra.put(
        f"/api/groups/{gid}/node-credentials/http_api",
        json={"credentials": {"auth": "basic", "username": "u", "password": PW}},
    )
    assert r.status_code == 200
    p = (
        await infra.post(
            "/api/connection-profiles",
            json={
                "kind": "http_api",
                "name": "R",
                "credentials": {"auth": "bearer", "token": TOKEN},
            },
        )
    ).json()
    for keep in (True, False, None):
        async with rt.engine.begin() as conn:
            await conn.run_sync(
                lambda c, k=keep: secretbox.transform_all(c, rt.secret_key, k)  # type: ignore[misc]
            )
            data = (await conn.execute(text("SELECT data FROM node_credentials"))).scalar_one()
            assert "password" not in data and data["password_enc"], keep
            await conn.rollback()
    new_key = secrets.token_urlsafe(48)
    async with rt.engine.connect() as conn:
        n = await conn.run_sync(lambda c: rekey.rekey_all(c, rt.secret_key, new_key))
        assert n >= 2
        node = (await conn.execute(text("SELECT id, data FROM node_credentials"))).one()
        prof = (
            await conn.execute(
                text("SELECT data FROM connection_profiles WHERE id = :i"), {"i": p["id"]}
            )
        ).scalar_one()
        await conn.rollback()
    plain, bad = secretbox.open_with(new_key, node.data, cr.HTTP_API_FIELDS, cr.node_owner(node.id))
    assert not bad and plain["password"] == PW
    plain, bad = secretbox.open_with(new_key, prof, cr.HTTP_API_FIELDS, cr.profile_owner(p["id"]))
    assert not bad and plain["token"] == TOKEN


@requires_db
async def test_http_api_connection_test(
    rt: Any,
    infra: httpx.AsyncClient,
    tls_app: tuple[Appliance, str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, pem, fp = tls_app
    app.reset()
    app.auth("basic", username="mon", password=PW)
    monkeypatch.setattr(http_test, "PORT", app.port)
    base = {"kind": "http_api", "host": "127.0.0.1", "path": "/api/v2/health"}
    good = {"auth": "basic", "username": "mon", "password": PW}
    # untrusted certificate: tls step fails and reports the fingerprint to pin
    r = await infra.post("/api/connection-profiles/test", json={**base, "credentials": good})
    assert r.status_code == 502, r.text
    err = r.json()["error"]
    assert err["code"] == "http_error" and err["details"][0]["step"] == "tls"
    assert err["details"][0]["certificate_sha256"] == fp
    # localised step details (additive `detail_l10n`, the English `detail` unchanged)
    tls_step = err["details"][0]["steps"][-1]
    assert tls_step["detail"].startswith("the certificate is not trusted")
    assert tls_step["detail_l10n"]["he"].startswith("האישור של ההתקן אינו מהימן")
    assert err["details"][0]["steps"][0]["detail_l10n"] == {"en": "Connected", "he": "החיבור הצליח"}
    # pinned: connect, tls, auth ok
    pinned = {**good, "verify_tls": False, "pinned_sha256": fp}
    r = await infra.post("/api/connection-profiles/test", json={**base, "credentials": pinned})
    assert r.status_code == 200, r.text
    out = r.json()
    assert [s["step"] for s in out["steps"]] == ["connect", "tls", "auth"]
    assert out["http_status"] == 200 and out["kind"] == "http_api"
    assert [set(s) for s in out["steps"]] == [{"step", "ok", "detail", "ms", "detail_l10n"}] * 3
    assert out["steps"][1]["detail_l10n"]["he"] == f"האישור התקבל (SHA-256 {fp})"
    assert out["steps"][2]["detail_l10n"] == {
        "en": "The device answered: HTTP 200",
        "he": "ההתקן ענה: HTTP 200",
    }
    _no_secret(out)
    # a wrong password: the auth step
    bad = {**pinned, "password": "wrong-pw"}
    r = await infra.post("/api/connection-profiles/test", json={**base, "credentials": bad})
    assert r.status_code == 502 and r.json()["error"]["details"][0]["step"] == "auth"
    auth_step = r.json()["error"]["details"][0]["steps"][-1]
    assert auth_step["detail"] == "HTTP 401: authentication failed"
    assert auth_step["detail_l10n"]["he"] == "HTTP 401: ההתקן דחה את פרטי ההתחברות האלה"
    # a CA from the credential: verified
    r = await infra.post(
        "/api/connection-profiles/test", json={**base, "credentials": {**good, "ca_pem": pem}}
    )
    assert r.status_code == 200, r.text
    # path only for http_api
    r = await infra.post(
        "/api/connection-profiles/test",
        json={"kind": "snmp", "host": "127.0.0.1", "path": "/", "credentials": {}},
    )
    assert r.status_code == 422


@requires_db
async def test_http_api_connection_test_port(
    rt: Any,
    infra: httpx.AsyncClient,
    tls_app: tuple[Appliance, str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """IT-X16: optional `port` (1–65535, default 443, HTTPS only), echoed in the answer."""
    app, _pem, fp = tls_app
    app.reset()
    app.auth("basic", username="mon", password=PW)
    dialled: list[int] = []
    real = http_test.open_checked_connection
    # A port nothing listens on, standing in for 443: a parallel run on this host (an
    # Exchange / SMTP simulator with low ports allowed) may hold 127.0.0.1:443.
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        closed = s.getsockname()[1]

    async def spy(host: str, port: int, **kw: Any) -> Any:
        dialled.append(port)
        return await real(host, closed if port == 443 else port, **kw)

    monkeypatch.setattr(http_test, "open_checked_connection", spy)
    creds = {"auth": "basic", "username": "mon", "password": PW}
    creds |= {"verify_tls": False, "pinned_sha256": fp}
    base = {"kind": "http_api", "host": "127.0.0.1", "path": "/api/v2/health", "credentials": creds}
    r = await infra.post("/api/connection-profiles/test", json={**base, "port": app.port})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["port"] == app.port and out["certificate_sha256"] == fp
    assert out["steps"][0]["detail"] == f"127.0.0.1:{app.port}"
    assert set(dialled) == {app.port}
    _no_secret(out)
    # no port: 443 is dialled (redirected to the closed port: the connect step fails)
    dialled.clear()
    r = await infra.post("/api/connection-profiles/test", json=base)
    assert r.status_code == 502, r.text
    assert r.json()["error"]["details"][0]["step"] == "connect"
    connect = r.json()["error"]["details"][0]["steps"][0]
    assert connect["detail_l10n"] == {
        "en": "The device refused the connection",
        "he": "ההתקן דחה את החיבור",
    }, connect
    assert dialled == [443]
    for bad in (0, 70000, "x"):
        r = await infra.post("/api/connection-profiles/test", json={**base, "port": bad})
        assert r.status_code == 422, (bad, r.text)
        assert r.json()["error"]["details"][0]["loc"] == ["body", "port"]
    # port only for http_api
    r = await infra.post(
        "/api/connection-profiles/test",
        json={"kind": "snmp", "host": "127.0.0.1", "port": 161, "credentials": {}},
    )
    assert r.status_code == 422 and r.json()["error"]["details"][0]["loc"] == ["body", "port"]


@requires_db
async def test_devices_effective_counts_inherited_http_api(
    rt: Any, infra: httpx.AsyncClient
) -> None:
    """IT-X17: `devices_effective` of an `http_api` profile counts the devices whose effective
    credential resolves to it (direct or inherited through groups), with the resolver's rules
    (an assignment, else a manual node row, decides at each node)."""
    from netmon.infra import credentials as cr
    from netmon.models import Device

    root = await default_group_id(infra)

    async def group(name: str, parent: int) -> int:
        r = await infra.post("/api/groups", json={"name": name, "parent_id": parent})
        assert r.status_code == 201, r.text
        return int(r.json()["id"])

    g1 = await group("G1", root)
    g2 = await group("G2", g1)
    p = (
        await infra.post(
            "/api/connection-profiles",
            json={
                "kind": "http_api",
                "name": "API",
                "credentials": {"auth": "bearer", "token": TOKEN},
            },
        )
    ).json()
    devs = {
        "d0": await make_device(infra, name="d0", group_id=root),
        "d1": await make_device(infra, name="d1", group_id=g1),
        "d2": await make_device(infra, name="d2", group_id=g2),
        "d3": await make_device(infra, name="d3", group_id=g2),
        "d4": await make_device(infra, name="d4", group_id=g1),
    }
    manual = {"credentials": {"auth": "basic", "username": "u", "password": PW}}
    on = {"profile_id": p["id"]}
    assert (
        await infra.put(f"/api/groups/{root}/node-credentials/http_api", json=on)
    ).status_code == 200
    assert (
        await infra.put(f"/api/groups/{g2}/node-credentials/http_api", json=manual)
    ).status_code == 200
    r = await infra.put(f"/api/devices/{devs['d4']['id']}/node-credentials/http_api", json=on)
    assert r.status_code == 200

    async def effective() -> tuple[int, int, set[str]]:
        a = (await infra.get(f"/api/connection-profiles/{p['id']}")).json()["usage"]
        b = (await infra.get(f"/api/connection-profiles/{p['id']}/usage")).json()
        names = set()
        async with rt.sessionmaker() as s:  # the collector's resolver agrees, device by device
            for name, d in devs.items():
                res = await cr.resolve_device(s, await s.get(Device, d["id"]), "http_api")
                if res.handle is not None and res.handle.ref == f"profile:{p['id']}":
                    names.add(name)
        return a["devices_effective"], b["devices_effective"], names

    # d0 (root), d1 (G1 inherits root), d4 (direct); d2 / d3 take G2's manual row
    assert await effective() == (3, 3, {"d0", "d1", "d4"})
    # a manual row on G1 now stops the inheritance for d1; d4's own assignment wins
    assert (
        await infra.put(f"/api/groups/{g1}/node-credentials/http_api", json=manual)
    ).status_code == 200
    assert await effective() == (2, 2, {"d0", "d4"})
    # the list endpoint carries the same count
    items = (await infra.get("/api/connection-profiles")).json()["items"]
    assert next(i for i in items if i["id"] == p["id"])["usage"]["devices_effective"] == 2
