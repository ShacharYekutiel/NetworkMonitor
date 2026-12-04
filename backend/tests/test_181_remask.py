# ruff: noqa: E501 - long literal vectors
"""[1.8.1] Re-masking stored config backup versions (netmon.configbackup.remask, migration 0029)
on a seeded history: counts, idempotence (run twice), interrupted and resumed, what is left
alone (unmasked versions, unknown drivers), ids / timestamps / order kept, the hash the next
backup compares against, the system event / audit record (counts only), and the first backup
after the upgrade not producing a spurious "configuration changed" version.

Runs in the DB mode of the session (be-both.sh runs the suite on TimescaleDB and plain
PostgreSQL)."""

from __future__ import annotations

import hashlib
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.configbackup import drivers, masking, normalize, remask
from netmon.runtime import Runtime
from tests.conftest import make_device
from tests.conftest import requires_db as _requires_db
from tests.ssh_sim import Sim
from tests.test_2b3_ingest import features
from tests.test_3_configbackup import ssh_device, status
from tests.test_181_masking import FIXTURES, MARK, stored_by_180

pytestmark = _requires_db
D = drivers.library().drivers


@pytest.fixture
async def sim() -> AsyncIterator[Sim]:
    s = await Sim().start()
    yield s
    s.stop()


def sha(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


async def insert(rt: Runtime, did: int, driver: str, content: str, *, ago_days: int,
                 latest: bool, masked: bool = True, initial: bool = False) -> int:  # fmt: skip
    async with rt.sessionmaker() as s:
        vid = (
            await s.execute(
                text(
                    "INSERT INTO config_versions (device_id, collected_at, trigger, driver, sha256, "
                    "content, masked, size_bytes, lines, added, removed, initial, is_latest) "
                    "VALUES (:d, :at, 'schedule', :drv, :sha, :c, :m, :size, :lines, 3, 2, :ini, "
                    ":latest) RETURNING id"
                ),
                {
                    "d": did,
                    "at": rt.clock.now() - timedelta(days=ago_days),
                    "drv": driver,
                    "sha": sha(content),
                    "c": content,
                    "m": masked,
                    "size": len(content.encode()),
                    "lines": content.count("\n"),
                    "ini": initial,
                    "latest": latest,
                },
            )  # fmt: skip
        ).scalar()
        await s.commit()
    return int(vid)


async def rows(rt: Runtime) -> dict[int, dict[str, Any]]:
    async with rt.sessionmaker() as s:
        res = await s.execute(
            text(
                "SELECT id, device_id, collected_at, trigger, driver, sha256, content, masked, "
                "size_bytes, lines, added, removed, initial, is_latest, mask_rev "
                "FROM config_versions ORDER BY id"
            )
        )
        return {int(r["id"]): dict(r) for r in res.mappings().all()}


async def seed(rt: Runtime, admin: httpx.AsyncClient) -> dict[str, Any]:
    fgt = await make_device(admin, name="fgt", host="127.0.0.1")
    cis = await make_device(admin, name="r1", host="127.0.0.2")
    raw_f = FIXTURES["fortigate"].read_text()
    raw_c = FIXTURES["cisco_ios"].read_text()
    ids: dict[str, Any] = {}
    # three FortiGate versions stored by 1.8.0 (oldest first), two Cisco versions
    ids["f"] = [
        await insert(rt, fgt["id"], "fortigate", stored_by_180("fortigate", raw_f.replace("fgt1", f"fgt-{i}")),
                     ago_days=30 - i, latest=i == 2, initial=i == 0)
        for i in range(3)
    ]  # fmt: skip
    ids["c"] = [
        await insert(rt, cis["id"], "cisco_ios", stored_by_180("cisco_ios", raw_c.replace("hostname r1", f"hostname r{i}")),
                     ago_days=20 - i, latest=i == 1, initial=i == 0)
        for i in range(2)
    ]  # fmt: skip
    # left alone: an unmasked version (masking was off) and one of an unknown driver
    plain = await make_device(admin, name="plain", host="127.0.0.3")
    ids["plain"] = await insert(rt, plain["id"], "fortigate", raw_f, ago_days=5, latest=True,
                                masked=False, initial=True)  # fmt: skip
    gone = await make_device(admin, name="gone", host="127.0.0.4")
    ids["unknown"] = await insert(rt, gone["id"], "no_such_driver", 'set name "XSECRETXu"\n',
                                  ago_days=5, latest=True, initial=True)  # fmt: skip
    ids["devices"] = (fgt["id"], cis["id"])
    ids["raw"] = (raw_f, raw_c)
    return ids


def check_remasked(before: dict[int, dict], after: dict[int, dict], ids: dict[str, Any]) -> None:
    for vid in [*ids["f"], *ids["c"]]:
        a, b = before[vid], after[vid]
        for col in ("device_id", "collected_at", "trigger", "driver", "masked", "added",
                    "removed", "initial", "is_latest"):  # fmt: skip
            assert a[col] == b[col], (vid, col)
        assert MARK not in b["content"]
        assert b["sha256"] == sha(b["content"])
        assert b["size_bytes"] == len(b["content"].encode()) and b["lines"] == b["content"].count(
            "\n"
        )
        assert b["mask_rev"] == masking.MASK_REV
    # unmasked version and unknown driver: untouched
    for key in ("plain", "unknown"):
        assert after[ids[key]] == before[ids[key]]
        assert after[ids[key]]["mask_rev"] == 0


async def test_remask_seeded_history(rt: Runtime, admin: httpx.AsyncClient) -> None:
    await features(admin, audit=True)
    ids = await seed(rt, admin)
    before = await rows(rt)
    assert all(r["mask_rev"] == 0 for r in before.values())
    assert any("XSECRETXc1" in before[v]["content"] for v in ids["f"])  # the 1.8.0 leak
    res = await remask.run(rt)
    assert res.done and res.checked == 5 and res.changed == 5 and res.unknown_driver == 1
    assert res.devices == set(ids["devices"]) and res.partial == 0
    after = await rows(rt)
    check_remasked(before, after, ids)
    # the latest version now equals what the 1.8.1 rules make of the device output
    raw_f, raw_c = ids["raw"]
    latest_f = after[ids["f"][2]]
    want = normalize.normalize(
        [("show full-configuration", raw_f.replace("fgt1", "fgt-2"))], D["fortigate"]
    )
    assert latest_f["sha256"] == want.sha256 and latest_f["content"] == want.text
    # order / numbering unchanged
    assert sorted(after, key=lambda v: (after[v]["collected_at"], v)) == sorted(
        before, key=lambda v: (before[v]["collected_at"], v)
    )
    # one system event and one audit record with the counts, never content
    r = await admin.get("/api/events", params={"kind": "system"})
    msgs = [e["message"] for e in r.json()["items"] if "re-masked" in e["message"]]
    assert msgs == [remask.message(res)]
    assert (
        "5 version(s) of 2 device(s)" in msgs[0] and "1 version(s) of an unknown driver" in msgs[0]
    )
    audit_rows = (await admin.get("/api/audit", params={"action": "config.remask"})).json()["items"]
    assert len(audit_rows) == 1
    assert audit_rows[0]["changes"]["versions"] == [None, 5]
    assert MARK not in str(audit_rows) and MARK not in str(msgs)
    # run twice: nothing left to do, no second event
    again = await remask.run(rt)
    assert again.checked == 0 and again.changed == 0 and again.unknown_driver == 1
    assert await rows(rt) == after
    r = await admin.get("/api/events", params={"kind": "system"})
    assert len([e for e in r.json()["items"] if "re-masked" in e["message"]]) == 1


async def test_remask_interrupted_and_resumed(
    rt: Runtime, admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = await seed(rt, admin)
    before = await rows(rt)
    calls = {"n": 0}
    real = remask.remask_row

    def flaky(content: str, driver_id: str) -> Any:
        calls["n"] += 1
        if calls["n"] == 3:
            raise RuntimeError("interrupted")
        return real(content, driver_id)

    monkeypatch.setattr(remask, "remask_row", flaky)
    with pytest.raises(RuntimeError):
        await remask.run(rt, batch=2)
    mid = await rows(rt)
    done = [v for v in (*ids["f"], *ids["c"]) if mid[v]["mask_rev"] == masking.MASK_REV]
    assert len(done) == 2  # committed one by one before the interruption
    monkeypatch.setattr(remask, "remask_row", real)
    res = await remask.run(rt, batch=2)
    assert res.checked == 3 and res.done
    check_remasked(before, await rows(rt), ids)


async def test_first_backup_after_upgrade_is_unchanged(
    rt: Runtime, admin: httpx.AsyncClient, sim: Sim
) -> None:
    """A version stored by 1.8.0 (secrets the old rules missed in clear, mask_rev 0) is the
    latest: the next backup of the unchanged device is `unchanged`, no new version, no
    config_change event, and the stored row is re-masked on the way."""
    await features(admin, config_backup=True)
    sim.config = FIXTURES["mikrotik_routeros"].read_text().rstrip("\n")
    d = await ssh_device(admin, sim, driver="mikrotik_routeros")
    did = d["id"]
    await rt.configbackup.attempt(did, "manual")
    st = await status(admin, did)
    assert st["last_result"] == "ok" and st["versions"] == 1
    drv = D["mikrotik_routeros"]
    raw = sim.config.replace("\n", "\r\n") + "\r\n"
    old = stored_by_180("mikrotik_routeros", raw)
    assert "XSECRETXc1" in old  # the 1.8.0 form leaks the community
    async with rt.sessionmaker() as s:
        await s.execute(
            text(
                "UPDATE config_versions SET content = :c, sha256 = :sha, mask_rev = 0 "
                "WHERE device_id = :d"
            ),
            {"c": old, "sha": sha(old), "d": did},
        )
        await s.commit()
    await rt.configbackup.attempt(did, "manual")
    st = await status(admin, did)
    assert st["last_result"] == "unchanged" and st["versions"] == 1
    evs = (await admin.get("/api/events", params={"kind": "config_change"})).json()["items"]
    assert evs == []
    (row,) = (await rows(rt)).values()
    assert row["mask_rev"] == masking.MASK_REV and MARK not in row["content"]
    want = normalize.normalize([("/export", raw)], drv)
    assert row["content"] == want.text and row["sha256"] == want.sha256


async def test_fail_closed_note_in_status(rt: Runtime, admin: httpx.AsyncClient, sim: Sim) -> None:
    await features(admin, config_backup=True)
    sim.config = '/snmp community\nadd name="unterminated\n-----BEGIN PRIVATE KEY-----\nk'
    d = await ssh_device(admin, sim, driver="mikrotik_routeros")
    await rt.configbackup.attempt(d["id"], "manual")
    st = await status(admin, d["id"])
    assert st["last_result"] == "ok"
    assert st["last_message"] and "could not be followed" in st["last_message"]
    assert "unterminated" not in st["last_message"]
    (row,) = (await rows(rt)).values()
    assert "unterminated" not in row["content"] and "\nk" not in row["content"]
