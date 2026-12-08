"""[ops] x [infra-S7] Operation `warnings` (api.md § [ops] Types "Warnings", 1.9.0 integration):
the `tree.move` and `discovery.import` kinds carry the NL-V 5 move warnings
(`vhost_credential_not_sent`) the synchronous endpoints answer, as `{code, message, params}` on
the operation (GET, list, frames). Never a secret: device ids and names only. The sanitizer keeps
known codes only and stores at most MAX_WARNINGS of `warnings_total`."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from netmon.operations import sanitize
from netmon.runtime import Runtime
from tests.conftest import default_group_id, make_device, requires_db
from tests.test_infra_http_vhost import VHOST
from tests.test_infra_http_vhost import vh_templates as vh_templates  # noqa: F401 - fixture
from tests.test_ops_convert_b import _scan_with_results, start, wait_done

SECRET = "pw-OPWARN-MARKER"


def test_sanitizer_known_codes_only_and_bounded() -> None:
    ok = {
        "code": "vhost_credential_not_sent",
        "message": "device x has a check with vhost",
        "params": {"device_id": 7, "device": "x", "password": SECRET, "nested": {"a": 1}},
    }
    w = sanitize.warning(ok)
    assert w == {
        "code": "vhost_credential_not_sent",
        "message": "device x has a check with vhost",
        "params": {"device_id": 7, "device": "x"},  # only the code's params, no secret
    }
    assert sanitize.warning({"code": "other", "params": {}}) is None
    assert sanitize.warning(None) is None


@pytest.fixture
def infra_apps(rt: Runtime) -> Iterator[None]:
    rt.features.values["infra_applications"] = True
    try:
        yield
    finally:
        rt.features.values.pop("infra_applications", None)


@requires_db
async def test_tree_move_operation_carries_the_vhost_warning(
    rt: Runtime,
    admin: httpx.AsyncClient,
    vh_templates: None,
    infra_apps: None,  # noqa: F811
) -> None:
    root = await default_group_id(admin)
    r = await admin.post("/api/groups", json={"name": "Plain", "parent_id": root})
    fg = int(r.json()["id"])
    r = await admin.post("/api/groups", json={"name": "Auth", "parent_id": root})
    ag = int(r.json()["id"])
    r = await admin.put(
        f"/api/groups/{ag}/node-credentials/http_api",
        json={"credentials": {"auth": "basic", "username": "u", "password": SECRET}},
    )
    assert r.status_code == 200, r.text
    farm = await make_device(admin, name="farm-op", host="127.0.0.1", infra_kind="service",
                             group_id=fg)  # fmt: skip
    plain = await make_device(admin, name="plain-op", host="127.0.0.2", group_id=fg)
    body = {"template_id": "t_vh", "params": {"apps": [{"id": "a", "host": VHOST}]}}
    r = await admin.post(f"/api/devices/{farm['id']}/bindings", json=body)
    assert r.status_code == 201, r.text

    r = await start(admin, "tree.move", {"device_ids": [plain["id"], farm["id"]],
                                         "target_group_id": ag})  # fmt: skip
    assert r.status_code == 202, r.text
    assert r.json()["operation"]["warnings"] == []  # nothing before the move ran
    op = await wait_done(admin, r.json()["operation"]["id"])
    assert op["state"] == "succeeded", op  # a warning never fails the move
    assert op["warnings_total"] == 1
    [w] = op["warnings"]
    assert w["code"] == "vhost_credential_not_sent"
    assert w["params"] == {"device_id": farm["id"], "device": "farm-op"}
    assert "farm-op" in w["message"]
    listed = (await admin.get("/api/operations?view=finished")).json()["items"]
    assert next(o for o in listed if o["id"] == op["id"])["warnings"] == op["warnings"]
    raw = (await admin.get(f"/api/operations/{op['id']}")).text
    assert SECRET not in raw

    # a move that reaches no vhost device: none
    r = await start(admin, "tree.move", {"device_ids": [plain["id"]], "target_group_id": fg})
    op2 = await wait_done(admin, r.json()["operation"]["id"])
    assert op2["state"] == "succeeded" and op2["warnings"] == [] and op2["warnings_total"] == 0


@requires_db
async def test_discovery_import_operation_carries_the_vhost_warnings(
    rt: Runtime, admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A newly imported device has no binding, so today's rule finds nothing (as the
    synchronous import: `[]`); the kind asks the same guard for the created devices and stores
    what it answers (the guard is replaced here to answer one per created device)."""
    from netmon.infra.bindings import vhost_guard

    gid = await default_group_id(admin)
    sid, ids = await _scan_with_results(rt, gid, 2)
    items = [{"result_id": i, "template_id": "generic_ping"} for i in ids]

    # the real guard: no warning for new devices
    r = await start(admin, "discovery.import", {"scan_id": sid, "items": items[:1]})
    op = await wait_done(admin, r.json()["operation"]["id"], timeout=60)
    assert op["state"] == "succeeded" and op["warnings"] == [] and op["warnings_total"] == 0

    seen: list[list[int]] = []

    async def fake(session: Any, *, device_ids: Any = (), group_ids: Any = ()) -> list[dict]:
        seen.append(sorted(device_ids))
        return [
            {"code": "vhost_credential_not_sent", "device_id": d, "device": f"dev-{d}"}
            for d in sorted(device_ids)
        ]

    monkeypatch.setattr(vhost_guard, "vhost_move_warnings", fake)
    r = await start(admin, "discovery.import", {"scan_id": sid, "items": items[1:]})
    op = await wait_done(admin, r.json()["operation"]["id"], timeout=60)
    assert op["state"] == "succeeded", op
    assert len(seen) == 1 and len(seen[0]) == 1
    assert op["warnings_total"] == 1
    assert op["warnings"][0]["params"] == {"device_id": seen[0][0], "device": f"dev-{seen[0][0]}"}
