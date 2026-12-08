"""[ops] Retention of operations (hourly `services/retention.run_once`): finished rows older than
`operations_retention_days` in batches, running rows never, export files expired exactly and
removed, orphan files and files of deleted rows removed."""

from __future__ import annotations

from typing import Any

import httpx
from sqlalchemy import text

from netmon.runtime import Runtime
from netmon.services import retention
from tests.conftest import requires_db
from tests.test_ops_service import user_id

pytestmark = requires_db


async def test_purge(rt: Runtime, admin: httpx.AsyncClient) -> None:
    uid = await user_id(rt)
    store = rt.operations.store
    store.ensure()
    for p in store.root.iterdir():  # independent of earlier tests (ids restart after TRUNCATE)
        p.unlink()
    async with rt.sessionmaker() as s:
        # 12 000 old finished rows (3 batches), 5 young ones, 1 running one started long ago
        await s.execute(
            text(
                "INSERT INTO operations (user_id, kind, state, created_at, finished_at) "
                "SELECT :u, 'topology.refresh', 'succeeded', now() - interval '40 days', "
                "now() - interval '40 days' FROM generate_series(1, 12000)"
            ),
            {"u": uid},
        )
        await s.execute(
            text(
                "INSERT INTO operations (user_id, kind, state, finished_at) "
                "SELECT :u, 'topology.refresh', 'failed', now() - interval '1 day' "
                "FROM generate_series(1, 5)"
            ),
            {"u": uid},
        )
        running = (
            await s.execute(
                text(
                    "INSERT INTO operations (user_id, kind, state, created_at) "
                    "VALUES (:u, 'discovery.scan', 'running', now() - interval '90 days') "
                    "RETURNING id"
                ),
                {"u": uid},
            )
        ).scalar()
        old_file = (
            await s.execute(
                text(
                    "INSERT INTO operations (user_id, kind, state, finished_at, file_state, "
                    "file_path, file_name, file_expires_at) VALUES (:u, 'export.audit_csv', "
                    "'succeeded', now() - interval '40 days', 'ready', '0.csv', 'a.csv', "
                    "now() + interval '1 day') RETURNING id"
                ),
                {"u": uid},
            )
        ).scalar()
        await s.execute(
            text("UPDATE operations SET file_path = id || '.csv' WHERE id = :i"), {"i": old_file}
        )
        expiring = (
            await s.execute(
                text(
                    "INSERT INTO operations (user_id, kind, state, finished_at, file_state, "
                    "file_name, file_expires_at) VALUES (:u, 'export.audit_csv', 'succeeded', "
                    "now(), 'ready', 'b.csv', now() - interval '1 minute') RETURNING id"
                ),
                {"u": uid},
            )
        ).scalar()
        await s.execute(
            text("UPDATE operations SET file_path = id || '.csv' WHERE id = :i"), {"i": expiring}
        )
        fresh = (
            await s.execute(
                text(
                    "INSERT INTO operations (user_id, kind, state, finished_at, file_state, "
                    "file_name, file_expires_at) VALUES (:u, 'export.audit_csv', 'succeeded', "
                    "now(), 'ready', 'c.csv', now() + interval '1 day') RETURNING id"
                ),
                {"u": uid},
            )
        ).scalar()
        await s.execute(
            text("UPDATE operations SET file_path = id || '.csv' WHERE id = :i"), {"i": fresh}
        )
        await s.execute(
            text(
                "INSERT INTO operation_failures (operation_id, seq, item_name, code) "
                "VALUES (:i, 1, 'x', 'y')"
            ),
            {"i": old_file},
        )
        await s.commit()
    for i in (old_file, expiring, fresh):
        (store.root / f"{i}.csv").write_bytes(b"data")
    (store.root / "424242.csv").write_bytes(b"orphan")
    out: dict[str, Any] = await retention.run_once(rt)
    assert out["operations"] == 12001
    assert out["operation_files_expired"] == 1
    assert out["operation_files_orphaned"] == 1
    assert sorted(p.name for p in store.root.iterdir()) == [f"{fresh}.csv"]
    async with rt.sessionmaker() as s:
        assert (await s.execute(text("SELECT count(*) FROM operations"))).scalar() == 5 + 3
        assert (
            await s.execute(text("SELECT state FROM operations WHERE id = :i"), {"i": running})
        ).scalar() == "running"
        assert (
            await s.execute(
                text("SELECT file_state FROM operations WHERE id = :i"), {"i": expiring}
            )
        ).scalar() == "expired"
        assert (await s.execute(text("SELECT count(*) FROM operation_failures"))).scalar() == 0
        await s.execute(text("DELETE FROM operations WHERE id = :i"), {"i": running})
        await s.commit()
    # a shorter retention applies at once
    r = await admin.put("/api/settings", json={"operations_retention_days": 1})
    assert r.status_code == 200
    out = await retention.run_once(rt)
    assert out["operations"] == 5
    await admin.put("/api/settings", json={"operations_retention_days": 30})
