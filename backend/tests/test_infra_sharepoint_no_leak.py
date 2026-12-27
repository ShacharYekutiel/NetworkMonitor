"""[infra-S7] S7-08 NL-3 for the farm endpoints: no answer, audit row or event carries a password,
the registry `dsn` value, a response body or a response header outside the allow-list — even
when stored rows hold such values (a defect elsewhere must not leak through the farm card), and
the card's read is a fixed number of statements whatever the page size."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from sqlalchemy import event, text

from netmon.infra.sharepoint import card
from tests import h1_cards as h1
from tests.conftest import requires_db
from tests.test_infra_sharepoint_api import _member, _set
from tests.test_infra_sharepoint_farm import F1, _bound_farm, _collect, _row, _server

PW = "Sp-PW-LEAK-MARKER-71"  # test marker, never a real secret
DSN = "Data Source=sqlfarm;Initial Catalog=SharePoint_Config;User ID=sa;Password=" + PW
BODY = "<html>LEAK-BODY-MARKER</html>"
COOKIE = "FedAuth=LEAK-COOKIE-MARKER"
MARKERS = (PW, "LEAK-BODY-MARKER", "LEAK-COOKIE-MARKER", "Initial Catalog")


@pytest.fixture
async def apps(rt: Any, admin: httpx.AsyncClient) -> Any:
    await admin.put("/api/settings", json={"feature_audit_enabled": True})
    rt.features.values["infra_applications"] = True
    rt.features.values["infra_servers"] = True  # the members' winrm credential
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_applications", None)
        rt.features.values.pop("infra_servers", None)


@requires_db
async def test_no_secret_or_server_output_anywhere(rt: Any, apps: httpx.AsyncClient) -> None:
    farm, bid = await _bound_farm(rt, apps, "nl1", F1)
    a = await _server(rt, apps, "sp-nl1a", F1)
    b = await _server(rt, apps, "sp-nl1b", F1)
    r = await apps.put(
        f"/api/devices/{a['id']}/node-credentials/winrm",
        json={"credentials": {"username": "svc@corp.example", "password": PW,
                              "auth": "kerberos", "transport": "https"}},
    )  # fmt: skip
    assert r.status_code == 200, r.text
    assert PW not in r.text
    # rows holding what must never be shown
    async with rt.sessionmaker() as s:
        await s.execute(
            text(
                "UPDATE infra_instances SET attributes = attributes || CAST(:a AS jsonb) "
                "WHERE set_id IN (SELECT id FROM infra_instance_sets WHERE device_id = ANY(:d) "
                "AND set_key = 'setup')"
            ),
            {"a": json.dumps({"dsn": DSN, "password": PW}), "d": [a["id"], b["id"]]},
        )
        await s.commit()
    await _member(rt, a["id"], farm["id"], bid)
    await _set(rt, bid, farm["id"], "web_app_servers", [
        ("intranet/sp-nl1a", {"item": "intranet", "member": "sp-nl1a", "alive": 0,
                              "body": BODY, "Set-Cookie": COOKIE, "dsn": DSN})])  # fmt: skip
    await _collect(rt, b, {**_row(F1), "dsn": DSN, "body": BODY})  # a new server: event + notice
    url = f"/api/infra/sharepoint/{bid}"
    answers = [
        # [1.11 stage D] H1: the farm list / card routes are removed; their answers are still
        # what the members and notices are built from (tests/h1_cards.py)
        (await h1.get(rt, "/api/infra/sharepoint")).text,
        (await h1.get(rt, url)).text,
        (await apps.get(f"{url}/members/preview", params={"add_by_name": ["x.corp.example"]})).text,
    ]
    r = await apps.post(f"{url}/members", json={"items": [{"server": "sp-nl1b",
                                                            "action": "link"}]})  # fmt: skip
    assert r.status_code == 200, r.text
    answers.append(r.text)
    assert (await apps.delete(f"{url}/members/{a['id']}")).status_code == 204
    answers.append((await apps.get("/api/audit", params={"page_size": 100})).text)
    answers.append((await apps.get("/api/events", params={"limit": 100})).text)
    blob = "\n".join(answers)
    for m in MARKERS:
        assert m not in blob, m
    assert "sp-nl1b" in answers[1]  # the notice names the server (the allowed text)


@requires_db
async def test_statement_count_is_fixed(rt: Any, apps: httpx.AsyncClient) -> None:
    """The card's page reads in a fixed number of statements: 1 farm and 4 farms (with members,
    sets and sensors) cost the same; counted on the request's own connection only."""

    async def count(bids: list[int]) -> int:
        n = [0]
        async with rt.sessionmaker() as s:
            conn = await s.connection()

            def before(*_a: Any, **_k: Any) -> None:
                n[0] += 1

            event.listen(conn.sync_connection, "before_cursor_execute", before)
            try:
                items = await card.page(s, rt, binding_ids=bids, limit=50)
            finally:
                event.remove(conn.sync_connection, "before_cursor_execute", before)
        assert len(items) == len(bids)
        return n[0]

    bids = []
    for i in range(4):
        farm, bid = await _bound_farm(rt, apps, f"sc{i}", None)
        for j in range(2):
            srv = await _server(rt, apps, f"sp-sc{i}{j}", None)
            await _member(rt, srv["id"], farm["id"], bid)
        bids.append(bid)
    one, four = await count(bids[:1]), await count(bids)
    assert one == four, (one, four)
