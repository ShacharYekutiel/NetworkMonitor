"""[infra-S5] S5-Q0 — the product's shipped SQL Server statements for the TDS stub.

Needs the backend importable (``backend`` on ``sys.path``, the backend's interpreter): reads
``mssql_instance.yaml`` through the product's own template loader, the privilege reads
(``netmon.infra.sql.privileges.STATEMENTS``) and the connection test's own ``about`` / ``host``
texts (``netmon.infra.sql.conntest``). Used by ``backend/tests/conftest_tds.py``
(``mssql_catalog``) and by ``tds_stub.py --mssql-catalog`` (the browser E2E).

Every variant of a query is registered (``<id>``, ``<id>#1``, …), all answered from the query's
table, so the stub answers whatever variant the product picks; anything else is a violation.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

BACKEND = Path(__file__).resolve().parents[3] / "backend"
LIB = BACKEND / "netmon" / "templates" / "library" / "microsoft"


def statements(template: str = "mssql_instance") -> list[tuple[str, str, list[str], str]]:
    """[(statement id, text, columns, table)] of the shipped catalog."""
    if str(BACKEND) not in sys.path:
        sys.path.insert(0, str(BACKEND))
    import yaml

    from netmon.infra.sql import conntest, privileges
    from netmon.templates import library, schema2

    data = yaml.safe_load((LIB / f"{template}.yaml").read_text(encoding="utf-8"))
    tpl = library.validate_template(data, data["id"], schema2.LoadContext(source="shipped"))
    out: list[tuple[str, str, list[str], str]] = []
    for q in tpl["queries"]:
        for i, part in enumerate(q.get("variants") or [q]):
            f = part["fields"]
            sid = q["id"] if i == 0 else f"{q['id']}#{i}"
            out.append((sid, f["statement"], list(f["columns"].values()), q["id"]))
    cols = {
        "server_roles": ["role", "is_member"],
        "server_permissions": ["permission_name"],
        "privilege_databases": ["name"],
        "db_roles": ["database_name", *privileges.DB_ROLES],
        "db_permissions": ["database_name", "permission_name"],
        "agent_roles": ["database_name", *privileges.AGENT_ROLES],
    }
    out += [(qid, text, cols[qid], qid) for qid, text in privileges.STATEMENTS.items()]
    about = next(s for s in out if s[0] == "about")
    if " ".join(conntest.ABOUT.split()) != " ".join(about[1].split()):
        out.append(("about#conntest", conntest.ABOUT, about[2], "about"))
    out.append(("host#conntest", conntest.HOST, ["host_platform"], "host"))
    return out


def register(stub: Any, template: str = "mssql_instance") -> dict[str, str]:
    """Adds the shipped catalog to ``stub``; returns {statement id: table}."""
    out = {}
    for sid, text, cols, table in statements(template):
        stub.add_statement(sid, text, cols, table=table)
        out[sid] = table
    return out
