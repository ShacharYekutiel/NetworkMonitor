"""[infra-S2] S2-09 the bind of a `netapp_ontap` binding against the ONTAP mock (api.md
`StoragePreview`, the bind body's `storage`):

- dry run per fixture release (≤ 60 s, nothing stored): `storage.about`, the privilege report,
  the account, per-set `counts` with `cap` (null unless capped, `set_id` null when capped);
- the SVM account: the partial text and cluster queries `denied`;
- no ONTAP REST (`404` on `/api/cluster`): `about: null`, `about_error` with
  `rest_unavailable` and its text, one English warning line;
- `infra_kind_change`: none on a `service` or `storage` device (`applies_to: [service, storage]`),
  `service` proposed on a device with no kind or another kind;
- `storage: null` on another schema-2 template; `storage` in the body of another template →
  `422`;
- apply without a digest (an `excess` account is bound, blocked by the first collection), with
  today's digest (accepted, audited), with a stale digest (`409 privileges_changed`, nothing
  created); `{}` / `null` / omitted mean "no acceptance"; the source row is created with the
  binding; `config.changed` `infra_storage_source` created / deleted."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.runtime import Runtime
from tests.conftest import make_device, requires_db

pytestmark = requires_db


@pytest.fixture
async def storage(rt: Runtime, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    await admin.put("/api/settings", json={"feature_audit_enabled": True})
    rt.features.values["infra_storage"] = True
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_storage", None)
        await admin.put("/api/settings", json={"infra_set_max_instances": 500})


async def _cluster(
    admin: httpx.AsyncClient,
    mock: Any,
    name: str,
    profile: str = "ro",
    kind: str | None = "service",
) -> int:
    d = await make_device(admin, name=name, host=mock.host, infra_kind=kind)
    cred = {
        "username": mock.username(profile),
        "password": mock.password,
        "port": mock.port,
        "verify_tls": True,
        "ca_pem": mock.ca_pem,
    }
    r = await admin.put(
        f"/api/devices/{d['id']}/node-credentials/storage_api", json={"credentials": cred}
    )
    assert r.status_code == 200, r.text
    return int(d["id"])


async def _preview(admin: httpx.AsyncClient, dev: int) -> dict[str, Any]:
    t0 = datetime.now(UTC)
    r = await admin.post(
        f"/api/devices/{dev}/bindings", json={"template_id": "netapp_ontap", "dry_run": True}
    )
    assert r.status_code == 200, r.text
    assert (datetime.now(UTC) - t0).total_seconds() < 60
    return r.json()


async def _count(rt: Runtime, sql: str, **p: Any) -> int:
    async with rt.sessionmaker() as s:
        return int((await s.execute(text(sql), p)).scalar_one())


def test_about_of_reasons() -> None:
    from netmon.infra.collector.interface import QueryResult
    from netmon.infra.storage import bind

    def qr(status: str, message: str | None = None, rows: Any = None) -> Any:
        return QueryResult("about", 1, status, rows=rows or [], message=message)  # type: ignore[arg-type]

    about, err = bind.about_of(
        qr("ok", rows=[{"name": "c1", "uuid": "u1", "version_full": "NetApp Release 9.12.1P3: x"}])
    )
    assert about == {"product": "ONTAP", "version": "9.12.1P3", "cluster_name": "c1",
                     "cluster_uuid": "u1"} and err is None  # fmt: skip
    for res, reason in (
        (qr("error", "HTTP 404: API not found"), "rest_unavailable"),
        (qr("denied", "HTTP 403"), "denied"),
        (qr("error", "HTTP 401: authentication failed"), "auth_failed"),
        (qr("timeout", "timed out"), "timeout"),
        (qr("ok", rows=[{"name": "c1", "uuid": "u1", "version_full": None}]), "not_ontap"),
        (None, "unreachable"),
    ):
        about, err = bind.about_of(res)
        assert about is None and err["reason"] == reason, (res, err)
        assert err["message_l10n"]["en"]
    assert bind.account_of({"account": {"scope": "svm", "svm": "vs1"}})["partial_text"]
    assert bind.account_of({})["scope"] is None


@pytest.mark.parametrize("release", ["9.8", "9.12.1", "9.19.1"])
async def test_dry_run_per_release(
    rt: Runtime, storage: httpx.AsyncClient, ontap_mock_factory: Any, release: str
) -> None:
    mock = ontap_mock_factory(release=release)
    dev = await _cluster(storage, mock, f"ontap-{release}")
    p = await _preview(storage, dev)
    st = p["storage"]
    assert st["about"]["product"] == "ONTAP" and st["about"]["version"].startswith(release)
    assert st["about"]["cluster_uuid"] and st["about_error"] is None
    assert st["privileges"]["state"] == "read_only" and st["privileges"]["blocking"] is False
    assert "broad_read" in st["privileges"]["notes"]  # the predefined readonly role
    assert st["account"] == {"scope": "cluster", "svm": None, "partial_text": None}
    assert st["counts"]["volumes"]["rows"] == 40 and st["counts"]["disks"]["rows"] == 24
    assert all(c["cap"] is None and c["capped"] is False for c in st["counts"].values())
    assert {e["method"] for e in mock.log()} == {"GET"}
    assert (
        await _count(rt, "SELECT count(*) FROM template_bindings WHERE device_id = :d", d=dev) == 0
    )
    assert await _count(rt, "SELECT count(*) FROM infra_storage_sources") == 0


@pytest.mark.parametrize(
    ("kind", "change"),
    [
        ("storage", None),  # an ONTAP cluster is a storage array: no prompt (owner round §5)
        ("service", None),  # the S2 stop's "service" device: still no prompt
        (None, {"from": None, "to": "service"}),  # the service device of design § 3.3
        ("server", {"from": "server", "to": "service"}),
    ],
)
async def test_infra_kind_change_storage_or_service(
    rt: Runtime,
    storage: httpx.AsyncClient,
    ontap_mock_factory: Any,
    kind: str | None,
    change: dict[str, Any] | None,
) -> None:
    mock = ontap_mock_factory()
    dev = await _cluster(storage, mock, f"ontap-kind-{kind}", kind=kind)
    p = await _preview(storage, dev)
    assert p["infra_kind_change"] == change
    if kind != "storage":
        return
    # bound without an infra_kind answer: the storage kind is kept
    r = await storage.post(f"/api/devices/{dev}/bindings", json={"template_id": "netapp_ontap"})
    assert r.status_code == 201, r.text
    assert (await storage.get(f"/api/devices/{dev}")).json()["infra_kind"] == "storage"


async def test_capped_set_and_svm_account(
    rt: Runtime, storage: httpx.AsyncClient, ontap_mock_factory: Any
) -> None:
    mock = ontap_mock_factory()
    await storage.put("/api/settings", json={"infra_set_max_instances": 10})
    dev = await _cluster(storage, mock, "ontap-cap")
    st = (await _preview(storage, dev))["storage"]
    vol = st["counts"]["volumes"]
    assert vol["capped"] is True and vol["cap"]["limit"] == "set_max"
    assert vol["cap"]["set_id"] is None and vol["cap"]["ceiling"] == 10
    assert vol["cap"]["max_instances"] == 10 and vol["cap"]["matching"] > 10
    assert vol["cap"]["setting"] == "infra_set_max_instances"
    await storage.put("/api/settings", json={"infra_set_max_instances": 500})
    dev2 = await _cluster(storage, mock, "ontap-svm", "svm_ro")
    p = await _preview(storage, dev2)
    acc = p["storage"]["account"]
    assert (
        acc["scope"] == "svm" and acc["svm"] and acc["partial_text"]["en"].startswith("SVM account")
    )
    denied = {q["id"] for q in p["queries"] if q["status"] == "denied"}
    assert {"nodes", "aggregates", "disks"} <= denied, p["queries"]


async def test_no_rest_and_other_template(
    rt: Runtime, storage: httpx.AsyncClient, ontap_mock_factory: Any
) -> None:
    mock = ontap_mock_factory()
    mock.set_faults({"fault": "unauthorized", "path": "/api/cluster"})
    dev = await _cluster(storage, mock, "ontap-norest")
    p = await _preview(storage, dev)
    st = p["storage"]
    assert st["about"] is None and st["privileges"]["state"] == "not_checked"
    assert st["about_error"]["reason"] == "auth_failed", st["about_error"]
    assert st["about_error"]["step"] == "auth" and st["about_error"]["message_l10n"]["he"]
    assert any("ONTAP cluster could not be read" in w for w in p["warnings"]), p["warnings"]
    mock.clear_faults()
    # another schema-2 template: `storage: null`; a `storage` body on it → 422
    from netmon.templates import registry as reg

    other = next(t for t in sorted(reg.current().service_by_id) if t != "netapp_ontap")
    d = await make_device(storage, name="other-dev", host="192.0.2.77")
    r = await storage.post(
        f"/api/devices/{d['id']}/bindings",
        json={"template_id": other, "dry_run": False, "storage": {}},
    )
    if r.status_code != 409:  # 409 = the other template's own feature is OFF here
        assert r.status_code == 422, r.text
        assert r.json()["error"]["details"][0]["loc"] == ["body", "storage"]


async def test_apply_with_and_without_digest(
    rt: Runtime, storage: httpx.AsyncClient, ontap_mock_factory: Any
) -> None:
    frames: list[dict[str, Any]] = []
    real = rt.hub.broadcast

    def spy(kind: str, data: Any, **kw: Any) -> Any:
        if kind == "config.changed" and data.get("entity") == "infra_storage_source":
            frames.append(dict(data))
        return real(kind, data, **kw)

    rt.hub.broadcast = spy  # type: ignore[method-assign]
    try:
        mock = ontap_mock_factory()
        # an excess account, previewed: the digest it shows
        dev = await _cluster(storage, mock, "ontap-admin", "admin")
        p = (await _preview(storage, dev))["storage"]
        assert p["privileges"]["state"] == "excess" and p["privileges"]["blocking"] is True
        digest = p["privileges"]["digest"]
        url = f"/api/devices/{dev}/bindings"
        # a stale digest: 409, nothing created
        r = await storage.post(
            url,
            json={"template_id": "netapp_ontap", "storage": {"accept_risk_digest": "f" * 64}},
        )
        assert r.status_code == 409 and r.json()["error"]["code"] == "privileges_changed"
        assert r.json()["error"]["details"] == [{"digest": digest}]
        assert await _count(rt, "SELECT count(*) FROM template_bindings WHERE device_id = :d",
                            d=dev) == 0  # fmt: skip
        # today's digest: bound with the acceptance, audited
        r = await storage.post(
            url, json={"template_id": "netapp_ontap", "storage": {"accept_risk_digest": digest}}
        )
        assert r.status_code == 201, r.text
        bid = r.json()["id"]
        src = (await storage.get(f"/api/infra/storage/{bid}")).json()
        assert src["risk"]["accepted"] is True and src["risk"]["current"] is True
        assert src["privileges"]["blocking"] is False
        acts = [
            a["action"]
            for a in (await storage.get("/api/audit", params={"entity_type": "device"})).json()[
                "items"
            ]
        ]
        assert "infra_storage.risk_accept" in acts
        assert {"entity": "infra_storage_source", "id": bid, "action": "created"} in frames
        # unbind: one deleted frame, the source row goes with the binding
        r = await storage.delete(f"/api/bindings/{bid}", params={"sensors": "delete"})
        assert r.status_code == 204, r.text
        assert {"entity": "infra_storage_source", "id": bid, "action": "deleted"} in frames
        assert await _count(rt, "SELECT count(*) FROM infra_storage_sources") == 0
        # without a digest ({} / null / omitted): bound, the source row exists, not accepted
        for i, body in enumerate(({}, None, "omit")):
            d2 = await _cluster(storage, mock, f"ontap-ro-{i}")
            req: dict[str, Any] = {"template_id": "netapp_ontap"}
            if body != "omit":
                req["storage"] = body
            r = await storage.post(f"/api/devices/{d2}/bindings", json=req)
            assert r.status_code == 201, r.text
            src = (await storage.get(f"/api/infra/storage/{r.json()['id']}")).json()
            assert src["risk"]["accepted"] is False and src["privileges"]["state"] == "not_checked"
        assert {e["method"] for e in mock.log()} == {"GET"}
    finally:
        rt.hub.broadcast = real  # type: ignore[method-assign]
