"""[infra-S5] S5-Q0 — synthetic result tables of the TDS stub, per SQL Server version and profile.

**SYNTHETIC.** Every value here was written by the team from Microsoft's documentation as it is
remembered. Nothing was recorded from a real server, and every column is unverified per version.
The nightly containers (``backend/tests/test_infra_sql_mssql_server.py``) anchor the shapes. Names
are invented (``QA-SQL-01``, ``qa_app``, ``qa-nightly-full``), there are no IP addresses, and the
build numbers are made up within each major version.

A *table* is a list of row dicts keyed by a template **query id**. The stub answers a catalog
statement by projecting the table onto the statement's declared column list
(``TdsStub(statements={qid: (text, [columns])})``), so the same data serves every shape of a
statement. A table may also be ``{"error": (number, class, message)}``: the statement exists in the
catalog but fails on that version (e.g. ``sys.dm_os_host_info`` before 2017 → 208).

Column names are the shipped statements' result names (snake_case, ``AS product_version`` …; the
``columns`` maps of ``mssql_instance.yaml`` and ``netmon/infra/sql``).

- ``databases``: ONE joined row per database, as the shipped statement returns it (sys.databases +
  master_files / dm_os_volume_stats + dm_db_log_stats ≥ 13.0.5026 or the perf-counter fallback +
  msdb backupset): state, recovery model, log reuse wait, size, volume free, log used %, and the
  last full / differential / log backup times (NULL when there is none).
- Per-database tables (``PER_DATABASE``: ``db_roles``, ``db_permissions``, ``agent_roles``) are
  answered with the rows of the connection's current database only (``DB_NAME()``: LOGIN7's
  database or the last ``USE [x];``), as the real per-database reads return them.
- ``IS_SRVROLEMEMBER`` / ``IS_ROLEMEMBER`` results are ints 1 / 0, as on the server.

Dynamic columns filled by the stub per connection: ``encrypt_option`` ("TRUE" / "FALSE").
"""

from __future__ import annotations

import datetime as dt
from typing import Any

SYNTHETIC = True
MACHINE = "QA-SQL-01"
PROFILES = ("readonly", "sysadmin", "db_owner_in_one", "write_grant", "unreadable")
# a fixed "now" keeps the tables deterministic; backup ages are relative to it
NOW = dt.datetime(2026, 12, 1, 6, 0, 0)

# ProductVersion, ProductLevel, Edition, EngineEdition, host platform per fixture version
VERSIONS: dict[str, dict[str, Any]] = {
    "2016": {
        "ProductVersion": "13.0.6300.2",
        "ProductLevel": "SP3",
        "EngineEdition": 3,
        "Edition": "Developer Edition (64-bit)",
        "platform": "Windows",
    },
    "2017": {
        "ProductVersion": "14.0.3456.2",
        "ProductLevel": "RTM",
        "EngineEdition": 3,
        "Edition": "Developer Edition (64-bit)",
        "platform": "Linux",
    },
    "2019": {
        "ProductVersion": "15.0.4410.1",
        "ProductLevel": "RTM",
        "EngineEdition": 3,
        "Edition": "Developer Edition (64-bit)",
        "platform": "Linux",
    },
    "2022": {
        "ProductVersion": "16.0.4185.3",
        "ProductLevel": "RTM",
        "EngineEdition": 3,
        "Edition": "Developer Edition (64-bit)",
        "platform": "Windows",
    },
    "2025": {
        "ProductVersion": "17.0.1050.2",
        "ProductLevel": "RTM",
        "EngineEdition": 3,
        "Edition": "Enterprise Developer Edition (64-bit)",
        "platform": "Linux",
    },
    "express": {
        "ProductVersion": "16.0.4185.3",
        "ProductLevel": "RTM",
        "EngineEdition": 4,
        "Edition": "Express Edition (64-bit)",
        "platform": "Windows",
    },
}

SERVER_ROLES = (
    "sysadmin",
    "serveradmin",
    "securityadmin",
    "setupadmin",
    "processadmin",
    "diskadmin",
    "dbcreator",
    "bulkadmin",
)
READ_SERVER_PERMS = (
    "CONNECT SQL",
    "VIEW SERVER STATE",
    "VIEW ANY DEFINITION",
    "VIEW ANY DATABASE",
    "CONNECT ANY DATABASE",
)
READ_DB_PERMS = ("CONNECT", "SELECT", "VIEW DATABASE STATE", "VIEW DEFINITION")
USER_DBS = ("qa_app", "qa_reports")
PERMISSION_DENIED = (229, 14, "The SELECT permission was denied on the object.")
PER_DATABASE = frozenset({"db_roles", "db_permissions", "agent_roles"})
INVALID_OBJECT = (208, 16, "Invalid object name.")


def version_tuple(version: str) -> tuple[int, ...]:
    return tuple(int(x) for x in VERSIONS[version]["ProductVersion"].split("."))


def _ago(hours: float) -> dt.datetime:
    return NOW - dt.timedelta(hours=hours)


def _databases() -> list[dict[str, Any]]:
    rows = []
    for i, (name, recovery) in enumerate(
        [("master", "SIMPLE"), ("tempdb", "SIMPLE"), ("model", "FULL"), ("msdb", "SIMPLE")]
        + [(n, "FULL") for n in USER_DBS]
    ):
        rows.append(
            {
                "database_id": i + 1,
                "name": name,
                "state_desc": "ONLINE",
                "recovery_model_desc": recovery,
                "log_reuse_wait_desc": "NOTHING",
                "is_read_only": 0,
                "size_mb": 64 * (i + 1),
                "volume_free_mb": 40960,
                "volume_total_mb": 102400,
                "log_used_pct": 12.5 + i,
            }
        )
    rows[-1]["state_desc"] = "OFFLINE"  # qa_reports: one database not online
    rows[-1]["log_used_pct"] = None  # the statement reads log use of online databases only
    rows[-2]["log_reuse_wait_desc"] = "LOG_BACKUP"
    # msdb backupset, last finish per type (D full, I differential, L log); None = never
    backups = {
        "master": {"full_backup_at": _ago(20)},
        "msdb": {"full_backup_at": _ago(20)},
        "qa_app": {  # full overdue (item 19 defaults: warning 168 h, down 336 h); log recent
            "full_backup_at": _ago(200),
            "log_backup_at": _ago(2),
        },
        "qa_reports": {"full_backup_at": _ago(10), "log_backup_at": _ago(1)},
    }
    for r in rows:
        b = backups.get(r["name"], {})
        for col in ("full_backup_at", "diff_backup_at", "log_backup_at"):
            r[col] = b.get(col)
        full_or_diff = max(
            (t for t in (r["full_backup_at"], r["diff_backup_at"]) if t), default=None
        )
        # DATEDIFF(hour, …, GETDATE()) with GETDATE() = NOW
        r["full_backup_age_h"] = _hours(full_or_diff)
        r["log_backup_age_h"] = (
            _hours(r["log_backup_at"]) if r["recovery_model_desc"] != "SIMPLE" else None
        )
        r["never_backed_up"] = int(full_or_diff is None)
    return rows


def _hours(t: dt.datetime | None) -> int | None:
    return None if t is None else int((NOW - t).total_seconds() // 3600)


# topologies (TdsStub(topology=...)): an Always On replica, an FCI
AG_NAME = "QA-AG1"
AG_LISTENER = "qa-ag1-listener.example.test"
FCI_NAME = "QA-SQLFCI"
TOPOLOGIES = ("standalone", "ag_replica", "fci")


def _ag(local: str) -> dict[str, list[dict[str, Any]]]:
    replicas = [(MACHINE, "PRIMARY"), ("QA-SQL-02", "SECONDARY")]
    return {
        "ag_replicas": [
            {
                "replica_key": f"{AG_NAME}/{name}",
                "ag_name": AG_NAME,
                "replica_server_name": name,
                "role_desc": role if name == local else None,
                "synchronization_health_desc": "HEALTHY",
                "connected_state_desc": "CONNECTED" if name == local else None,
            }
            for name, role in replicas
        ],
        "ag_databases": [
            {
                "replica_db_key": f"{AG_NAME}/qa_app/{name}",
                "ag_name": AG_NAME,
                "database_name": "qa_app",
                "replica_server_name": name,
                "synchronization_state_desc": "SYNCHRONIZED",
                "log_send_queue_size": 0,
                "redo_queue_size": 0,
            }
            for name, _ in replicas
        ],
        "ag_listeners": [{"ag_name": AG_NAME, "dns_name": AG_LISTENER, "port": 1433}],
    }


def online_databases() -> list[str]:
    return [r["name"] for r in _databases() if r["state_desc"] == "ONLINE"]


def _privileges(profile: str) -> dict[str, Any]:
    """Tables of the excess-rights reads (architecture § IT.10.7) for one login profile."""
    if profile == "unreadable":
        return {
            q: {"error": PERMISSION_DENIED}
            for q in (
                "server_roles",
                "server_permissions",
                "privilege_databases",
                "db_roles",
                "db_permissions",
                "agent_roles",
            )
        }
    roles = {r: int(profile == "sysadmin") for r in SERVER_ROLES}
    server_perms = list(READ_SERVER_PERMS)
    if profile == "sysadmin":
        server_perms += ["CONTROL SERVER", "ALTER ANY LOGIN"]
    db_roles, db_perms = [], []
    for db in online_databases():
        owner = profile == "sysadmin" or (profile == "db_owner_in_one" and db == "qa_app")
        writer = profile == "write_grant" and db == "qa_app"
        db_roles.append(
            {
                "database_name": db,
                "db_owner": int(owner),
                "db_ddladmin": int(owner),
                "db_datawriter": int(owner or writer),
                "db_securityadmin": int(owner),
                "db_accessadmin": int(owner),
            }
        )
        perms = list(READ_DB_PERMS)
        if owner:
            perms += ["ALTER", "CONTROL", "DELETE", "INSERT", "UPDATE"]
        elif writer:
            perms += ["INSERT", "UPDATE"]
        db_perms += [{"database_name": db, "permission_name": p} for p in perms]
    return {
        "server_roles": [{"role": r, "is_member": m} for r, m in roles.items()],
        "server_permissions": [{"permission_name": p} for p in server_perms],
        # online databases the login can open (HAS_DBACCESS), in database_id order
        "privilege_databases": [{"name": n} for n in online_databases()],
        "db_roles": db_roles,
        "db_permissions": db_perms,
        # owner item 58: msdb's SQL Agent roles, as the setup guide grants them (SQLAgentReaderRole,
        # which IS_ROLEMEMBER also reports as SQLAgentUserRole); a sysadmin is in every role
        "agent_roles": [
            {
                "database_name": "msdb",
                "SQLAgentUserRole": 1,
                "SQLAgentReaderRole": 1,
                "SQLAgentOperatorRole": int(profile == "sysadmin"),
            }
        ],
    }


def tables(version: str, profile: str = "readonly", topology: str = "standalone") -> dict[str, Any]:
    """All query-id tables of one fixture version, login profile and topology."""
    if topology not in TOPOLOGIES:
        raise ValueError(f"unknown topology {topology!r}; known: {TOPOLOGIES}")
    if version not in VERSIONS:
        raise ValueError(f"unknown fixture version {version!r}; known: {sorted(VERSIONS)}")
    if profile not in PROFILES:
        raise ValueError(f"unknown profile {profile!r}; known: {PROFILES}")
    v = VERSIONS[version]
    express = v["EngineEdition"] == 4
    major = version_tuple(version)[0]
    about: dict[str, Any] = {
        "product_version": v["ProductVersion"],
        "product_level": v["ProductLevel"],
        "edition": v["Edition"],
        "engine_edition": v["EngineEdition"],
        "instance_name": None,
        "machine_name": FCI_NAME if topology == "fci" else MACHINE,
        "is_clustered": int(topology == "fci"),
        "is_hadr_enabled": int(topology == "ag_replica"),
        "encrypt_option": None,
    }
    out: dict[str, Any] = {
        "about": [about],
        "host": (
            [
                {
                    "host_platform": v["platform"],
                    "host_distribution": "Ubuntu"
                    if v["platform"] == "Linux"
                    else "Windows Server 2022",
                    "host_release": "22.04" if v["platform"] == "Linux" else "10.0",
                }
            ]
            if major >= 14
            else {"error": INVALID_OBJECT}
        ),
        "databases": _databases(),
        "jobs": []
        if express
        else [
            {
                "job_id": "6f1c9a52-0000-4000-8000-000000000001",
                "name": "qa-nightly-full",
                "enabled": 1,
                "last_run_outcome": 1,
                "last_run_at": _ago(6),
            },
            {
                "job_id": "6f1c9a52-0000-4000-8000-000000000002",
                "name": "qa-index-maint",
                "enabled": 1,
                "last_run_outcome": 0,
                "last_run_at": _ago(30),
            },
        ],
        "blocking": [
            {
                "session_id": 61,
                "blocking_session_id": 58,
                "wait_type": "LCK_M_S",
                "wait_time": 45000,  # under the 60 s rule: not counted
                "database_id": 5,
                "database_name": "qa_app",
            }
        ],
        "long_tx": [
            {
                "transaction_id": "1001",
                "session_id": 58,
                "transaction_begin_time": _ago(0.5),
                "age_s": 1800,
            }
        ],
        # the perf statement aggregates sys.dm_os_performance_counters into one row
        "perf": [
            {
                "page_life_expectancy": 3600,
                "batch_requests_total": 123456,
                "buffer_cache_hit_pct": 99.0,
                "user_connections": 12,
            }
        ],
        "services": [
            {
                "servicename": "SQL Server (MSSQLSERVER)",
                "status_desc": "Running",
                "startup_type_desc": "Automatic",
            },
        ]
        + (
            []
            if express
            else [
                {
                    "servicename": "SQL Server Agent (MSSQLSERVER)",
                    "status_desc": "Running",
                    "startup_type_desc": "Automatic",
                },
            ]
        ),
        "ag_replicas": [],
        "ag_databases": [],
        "ag_listeners": [],
    }
    if topology == "ag_replica":
        out.update(_ag(MACHINE))
    out.update(_privileges(profile))
    return out


# ------------------------------------------------------------------ capture files (S5-Q4)
MAJOR_FIXTURE = {13: "2016", 14: "2017", 15: "2019", 16: "2022", 17: "2025"}


def tables_from_capture(
    doc: dict[str, Any], profile: str = "readonly"
) -> tuple[dict[str, Any], str, str]:
    """(tables, product version, base fixture version) of a ``netmon infra-capture`` file of a
    ``db`` binding: the captured tables over the base fixture's (privilege reads by ``profile``);
    DATETIME columns (``types``) back to datetimes."""
    if doc.get("source") != "db":
        raise ValueError("not a capture of a db binding")
    product = str((doc.get("about") or {}).get("product_version") or "")
    try:
        major = int(product.split(".")[0])
    except ValueError:
        major = 16
    base = MAJOR_FIXTURE.get(major, "2022")
    out = tables(base, profile)
    for qid, t in (doc.get("tables") or {}).items():
        types = t.get("types") or {}
        rows = []
        for r in t.get("rows") or []:
            row = dict(r)
            for col, kind in types.items():
                if kind == "datetime" and isinstance(row.get(col), str):
                    row[col] = dt.datetime.fromisoformat(row[col].replace("Z", "+00:00")).replace(
                        tzinfo=None
                    )
            rows.append(row)
        out[qid] = rows
    if out.get("about"):
        out["about"][0].setdefault("encrypt_option", None)
    return out, product or VERSIONS[base]["ProductVersion"], base
