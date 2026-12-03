"""[1.8.0] Assistant tables as files against the QA Bedrock mock: the agent tags row results
with ``table_ref``, the answer links the table, ``export_table`` gives a download card, and the
export endpoints build Excel / CSV from the system's data (full result, cap, redaction, owner
only, admin session only, audit, feature gate) or from the table as shown."""

from __future__ import annotations

import csv
import io
import zipfile
from typing import Any
from xml.etree import ElementTree as ET

import httpx
import pytest
from sqlalchemy import text

from netmon.assistant import tools
from netmon.services import xlsx
from tests.conftest import make_device, make_sensor, requires_db
from tests.fixtures_3b_agent import ask, done_message

pytestmark = requires_db
NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}

TABLE_SCENARIO = {
    "name": "qa_table",
    "purpose": ["ask"],
    "match": r"\[qa:table\]",
    "priority": 50,
    "turns": [
        {"tool_use": [{"name": "list_problems", "input": {"limit": 1}}]},
        {
            "text": "| Device | Status |\n|---|---|\n"
            '{{ $.data.items | each("| {device_name} | {status} |") }}\n\n'
            "[Download](nm:{{ $.table_ref }})\n\n"
            "Summary:\n\n| Kind | Count |\n|---|---|\n| down | {{ $.data.counts.down_count }} |"
        },
    ],
}
EXCEL_SCENARIO = {
    "name": "qa_excel",
    "purpose": ["ask"],
    "match": r"\[qa:excel\]",
    "priority": 50,
    "turns": [
        {"tool_use": [{"name": "list_problems", "input": {"limit": 1}}]},
        {
            "tool_use": [
                {
                    "name": "export_table",
                    "input": {"table_ref": "{{ $.table_ref }}", "format": "csv"},
                }
            ]
        },  # fmt: skip
        {"text": "The file is ready under this answer."},
    ],
}
FOREIGN_SCENARIO = {
    "name": "qa_excel_foreign",
    "purpose": ["ask"],
    "match": r"\[qa:foreign (table/\d+/\d+)\]",
    "priority": 50,
    "turns": [
        {
            "tool_use": [
                {
                    "name": "export_table",
                    "input": {"table_ref": '{{ $question | re("foreign (table/\\d+/\\d+)") }}'},
                }
            ]
        },  # fmt: skip
        {"text": "done"},
    ],
}


async def seed_down(c: httpx.AsyncClient, rt: Any, n: int = 3) -> list[dict[str, Any]]:
    out = []
    for i in range(n):
        d = await make_device(c, name=f"exp-sw{i}", host=f"10.9.0.{i + 1}")
        s = await make_sensor(c, d["id"], "ping")
        out.append(s)
        async with rt.sessionmaker() as session:
            await session.execute(
                text(
                    "UPDATE sensors SET status = 'down', status_message = :m, "
                    "last_status_change_at = now() - interval '5 minutes' WHERE id = :s"
                ),
                {"s": s["id"], "m": f"timeout; snmp community public{i} password=Hunter{i}"},
            )
            await session.commit()
    return out


def sheets(data: bytes) -> list[ET.Element]:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return [
            ET.fromstring(z.read(f"xl/worksheets/sheet{i}.xml"))
            for i in (1, 2)
            if f"xl/worksheets/sheet{i}.xml" in z.namelist()
        ]


def strings(sheet: ET.Element) -> list[str]:
    return [t.text or "" for t in sheet.iter(f"{{{NS['m']}}}t")]


def data_rows(sheet: ET.Element) -> int:
    return len(sheet.findall("m:sheetData/m:row", NS)) - 1


async def export_audits(rt: Any) -> list[dict[str, Any]]:
    async with rt.sessionmaker() as session:
        rows = (
            await session.execute(
                text("SELECT changes, actor_name FROM audit_log WHERE action = 'assistant.export' "
                     "ORDER BY id")  # fmt: skip
            )
        ).mappings().all()  # fmt: skip
    # audit `changes` are stored as {key: [before, after]}; keep the "after"
    return [
        {"actor_name": r["actor_name"], "changes": {k: v[1] for k, v in r["changes"].items()}}
        for r in rows
    ]


async def table_answer(admin: httpx.AsyncClient, asst: Any, q: str = "") -> dict[str, Any]:
    asst.add_scenario(TABLE_SCENARIO)
    status, events = await ask(admin, f"[qa:table] which sensors are down? {q}".strip())
    assert status == 200
    return done_message(events)


async def test_answer_links_data_table_and_exports_full_result(
    rt: Any, admin: httpx.AsyncClient, asst: Any
):
    await seed_down(admin, rt, 3)
    msg = await table_answer(admin, asst, "my password=Hunter2")
    ref = f"table/{msg['id']}/1"
    assert f"(nm:{ref})" in msg["content"]
    assert ref not in [s["ref"] for s in msg["sources"]]
    # the model saw table_ref in the tool result
    req = [r for r in asst.requests("converse_stream") if r.get("purpose") == "ask"][-1]
    assert ref in str(req)
    assert msg["steps"][0]["rows"] == 1  # the chat's result: one row (limit 1)

    r = await admin.get(f"/api/assistant/tables/{msg['id']}/1", params={"format": "xlsx"})
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == xlsx.MEDIA_TYPE
    assert r.headers["cache-control"] == "no-store"
    cd = r.headers["content-disposition"]
    assert cd.startswith('attachment; filename="netmon-list_problems-') and cd.endswith('.xlsx"')
    assert "x-netmon-truncated" not in r.headers
    data, about = sheets(r.content)
    assert data_rows(data) == 3  # the file holds the full result, not the chat's one row
    s = strings(data)
    assert {"exp-sw0", "exp-sw1", "exp-sw2"} <= set(s) and "Device" in s
    # redaction: secrets never leave, also not into the file
    assert not any("Hunter" in x for x in s) and any("<secret removed>" in x for x in s)
    meta = strings(about)
    assert any("my password=<secret removed>" in x for x in meta)
    assert not any("Hunter2" in x for x in meta)
    assert "All rows are included." in meta and "admin" in meta
    # dates are real dates, numbers real numbers
    styles = {c.get("s") for c in data.iter(f"{{{NS['m']}}}c")}
    assert str(xlsx.S_DATETIME) in styles

    r = await admin.get(f"/api/assistant/tables/{msg['id']}/1", params={"format": "csv"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert r.content.startswith("﻿".encode())
    rows = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))
    assert rows[0][:2] == ["Sensor", "Device"]
    assert len([x for x in rows if len(x) > 1 and x[1].startswith("exp-sw")]) == 3
    assert ["# Rows", "3"] in rows

    audits = await export_audits(rt)
    assert [a["changes"]["format"] for a in audits] == ["xlsx", "csv"]
    assert audits[0]["changes"] == {
        "message_id": msg["id"], "source": "data", "seq": 1, "tool": "list_problems",
        "format": "xlsx", "rows": 3, "capped": False,
    }  # fmt: skip
    assert "Hunter" not in str(audits) and audits[0]["actor_name"] == "admin"


async def test_cap_is_applied_and_said(
    rt: Any, admin: httpx.AsyncClient, asst: Any, monkeypatch: pytest.MonkeyPatch
):
    await seed_down(admin, rt, 3)
    msg = await table_answer(admin, asst)
    from netmon.api import assistant_export as export_api

    async def two(_session: Any) -> int:  # [ops] the setting's range starts at 100
        return 2

    monkeypatch.setattr(export_api, "direct_max_rows", two)
    r = await admin.get(f"/api/assistant/tables/{msg['id']}/1")
    assert r.status_code == 200 and r.headers["x-netmon-truncated"] == "true"
    data, about = sheets(r.content)
    assert data_rows(data) == 2
    assert any(x.startswith("Capped at 2 rows") for x in strings(about))
    assert (await export_audits(rt))[-1]["changes"]["capped"] is True


async def test_table_as_shown(rt: Any, admin: httpx.AsyncClient, asst: Any):
    await seed_down(admin, rt, 2)
    msg = await table_answer(admin, asst)
    r = await admin.get(f"/api/assistant/messages/{msg['id']}/tables/1", params={"format": "xlsx"})
    assert r.status_code == 200, r.text
    data, about = sheets(r.content)
    assert strings(data)[:2] == ["Kind", "Count"] and data_rows(data) == 1
    num = [c for c in data.iter(f"{{{NS['m']}}}c") if c.get("r") == "B2"][0]
    assert num.get("t") is None and num.findtext("m:v", namespaces=NS) == "2"  # a real number
    assert any(x.startswith("As shown in the chat") for x in strings(about))
    r = await admin.get(f"/api/assistant/messages/{msg['id']}/tables/0", params={"format": "csv"})
    rows = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))
    assert rows[0] == ["Device", "Status"] and len(rows[1]) == 2  # the one row shown
    assert (await admin.get(f"/api/assistant/messages/{msg['id']}/tables/2")).status_code == 404
    a = (await export_audits(rt))[-1]["changes"]
    assert a["source"] == "shown" and a["index"] == 0 and a["format"] == "csv"


async def test_hebrew_user_gets_rtl_hebrew_file(rt: Any, admin: httpx.AsyncClient, asst: Any):
    await seed_down(admin, rt, 1)
    msg = await table_answer(admin, asst)
    async with rt.sessionmaker() as session:
        await session.execute(text("UPDATE users SET language = 'he' WHERE username = 'admin'"))
        await session.commit()
    r = await admin.get(f"/api/assistant/tables/{msg['id']}/1")
    data, about = sheets(r.content)
    assert data.find("m:sheetViews/m:sheetView", NS).get("rightToLeft") == "1"
    assert about.find("m:sheetViews/m:sheetView", NS).get("rightToLeft") == "1"
    assert "התקן" in strings(data) and "השאלה" in strings(about)


async def test_access_rules(
    rt: Any, app: Any, admin: httpx.AsyncClient, viewer: httpx.AsyncClient, asst: Any
):
    await seed_down(admin, rt, 1)
    msg = await table_answer(admin, asst)
    url = f"/api/assistant/tables/{msg['id']}/1"
    shown = f"/api/assistant/messages/{msg['id']}/tables/0"
    # a viewer cannot use the assistant, so gets no file either
    assert (await viewer.get(url)).status_code == 403
    assert (await viewer.get(shown)).status_code == 403
    # another administrator: not their conversation
    r = await admin.post("/api/users", json={"username": "admin2", "password": "Adm1n-pass-2",
                                             "role": "admin"})  # fmt: skip
    assert r.status_code == 201
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as c2:
        await c2.post("/api/auth/login", json={"username": "admin2", "password": "Adm1n-pass-2"})
        assert (await c2.get(url)).status_code == 404
        assert (await c2.get(shown)).status_code == 404
    # API tokens: refused, like the chat
    r = await admin.post("/api/tokens", json={"name": "t", "role": "admin", "expires_days": 30})
    tok = r.json()["token"]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as anon:
        r = await anon.get(url, headers={"Authorization": f"Bearer {tok}"})
        assert r.status_code == 403
        assert (await anon.get(url)).status_code == 401
    # unknown tool call / bad format
    assert (await admin.get(f"/api/assistant/tables/{msg['id']}/9")).status_code == 404
    assert (await admin.get(url, params={"format": "pdf"})).status_code == 422
    # a demoted user loses the export with the chat
    async with rt.sessionmaker() as session:
        await session.execute(text("UPDATE users SET role = 'viewer' WHERE username = 'admin'"))
        await session.commit()
    assert (await admin.get(url)).status_code == 403
    assert await export_audits(rt) == []


async def test_feature_gates(
    rt: Any, admin: httpx.AsyncClient, asst: Any, monkeypatch: pytest.MonkeyPatch
):
    await seed_down(admin, rt, 1)
    msg = await table_answer(admin, asst)
    url = f"/api/assistant/tables/{msg['id']}/1"
    tool = tools.REGISTRY["list_problems"]
    monkeypatch.setattr(tool, "gate", lambda g: "feature_off:qa")
    r = await admin.get(url)
    assert r.status_code == 409 and r.json()["error"]["code"] == "feature_disabled"
    monkeypatch.undo()
    await rt.features.apply({"assistant": False})
    assert (await admin.get(url)).status_code == 409


async def test_export_table_tool_gives_a_download_card(
    rt: Any, admin: httpx.AsyncClient, asst: Any
):
    await seed_down(admin, rt, 2)
    asst.add_scenario(EXCEL_SCENARIO)
    status, events = await ask(admin, "[qa:excel] down sensors, give me this in Excel")
    msg = done_message(events)
    steps = msg["steps"]
    assert [s["tool"] for s in steps] == ["list_problems", "export_table"]
    exp = steps[1]
    ref = f"table/{msg['id']}/1"
    assert exp["ok"] is True and exp["args"] == {"table_ref": ref, "format": "csv"}
    # the export_table step is not itself a table
    assert (await admin.get(f"/api/assistant/tables/{msg['id']}/2")).status_code == 404
    r = await admin.get(f"/api/assistant/tables/{msg['id']}/1", params={"format": "csv"})
    assert r.status_code == 200
    # a table_ref of another user's conversation is refused by the tool
    async with rt.sessionmaker() as session:
        other = (
            await session.execute(
                text(
                    "INSERT INTO users (username, password_hash, role) VALUES "
                    "('other', 'x', 'admin') RETURNING id"
                )
            )
        ).scalar()
        await session.execute(
            text("UPDATE assistant_conversations SET user_id = :u WHERE id = :c"),
            {"u": other, "c": msg["conversation_id"]},
        )
        await session.commit()
    asst.add_scenario(FOREIGN_SCENARIO)
    status, events = await ask(admin, f"[qa:foreign {ref}] export it")
    m2 = done_message(events)
    assert m2["steps"][0]["tool"] == "export_table"
    assert m2["steps"][0]["ok"] is False and m2["steps"][0]["error"] == "not_found"


async def test_table_ref_only_for_purpose_ask(rt: Any, admin: httpx.AsyncClient, asst: Any):
    """Other purposes (Telegram chat, AI features) get no table_ref: they show no download."""
    from netmon.assistant import agent

    await seed_down(admin, rt, 1)
    asst.add_scenario({**TABLE_SCENARIO, "purpose": ["chat_ask"]})
    async with rt.sessionmaker() as session:
        uid = (
            await session.execute(text("SELECT id FROM users WHERE username = 'admin'"))
        ).scalar()
    run = await agent.start(
        rt,
        agent.AgentUser(id=int(uid), username="admin", role="admin", language="en"),
        "[qa:table] down?",
        options=agent.AgentOptions(purpose="chat_ask", channel="telegram"),
    )
    await run.done.wait()
    assert run.result is not None
    assert "nm:table/" not in run.result.text
    reqs = [r for r in asst.requests("converse_stream") if r.get("purpose") == "chat_ask"]
    # the scripted answer could not find $.table_ref in the tool result
    assert reqs and "missing $.table_ref" in str(reqs[-1].get("template_errors"))
