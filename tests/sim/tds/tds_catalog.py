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
                "is_read_only": False,
                "size_mb": 64.0 * (i + 1),
                "volume_free_mb": 40960.0,
                "log_used_pct": 12.5 + i,
            }
        )
    rows[-1]["state_desc"] = "OFFLINE"  # qa_reports: one database not online
    rows[-2]["log_reuse_wait_desc"] = "LOG_BACKUP"
    return rows


def _backups() -> list[dict[str, Any]]:
    return [
        {"database_name": "master", "type": "D", "backup_finish_date": _ago(20)},
        {"database_name": "msdb", "type": "D", "backup_finish_date": _ago(20)},
        {"database_name": "qa_app", "type": "D", "backup_finish_date": _ago(200)},  # overdue
        {"database_name": "qa_app", "type": "I", "backup_finish_date": _ago(30)},
        {"database_name": "qa_app", "type": "L", "backup_finish_date": _ago(2)},
    ]


def _privileges(profile: str) -> dict[str, Any]:
    """Tables of the excess-rights reads (architecture § IT.10.7) for one login profile."""
    if profile == "unreadable":
        return {
            q: {"error": PERMISSION_DENIED}
            for q in ("server_roles", "server_permissions", "db_roles", "db_permissions")
        }
    roles = {r: profile == "sysadmin" for r in SERVER_ROLES}
    server_perms = list(READ_SERVER_PERMS)
    if profile == "sysadmin":
        server_perms += ["CONTROL SERVER", "ALTER ANY LOGIN"]
    db_roles, db_perms = [], []
    for db in USER_DBS:
        owner = profile == "sysadmin" or (profile == "db_owner_in_one" and db == "qa_app")
        writer = profile == "write_grant" and db == "qa_app"
        db_roles.append(
            {
                "database_name": db,
                "db_owner": owner,
                "db_ddladmin": owner,
                "db_datawriter": owner or writer,
                "db_securityadmin": owner,
                "db_accessadmin": owner,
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
        "db_roles": db_roles,
        "db_permissions": db_perms,
    }


def tables(version: str, profile: str = "readonly") -> dict[str, Any]:
    """All query-id tables of one fixture version and login profile."""
    if version not in VERSIONS:
        raise ValueError(f"unknown fixture version {version!r}; known: {sorted(VERSIONS)}")
    if profile not in PROFILES:
        raise ValueError(f"unknown profile {profile!r}; known: {PROFILES}")
    v = VERSIONS[version]
    express = v["EngineEdition"] == 4
    major = version_tuple(version)[0]
    about = {k: v[k] for k in ("ProductVersion", "ProductLevel", "Edition", "EngineEdition")}
    about.update(
        {
            "IsClustered": 0,
            "IsHadrEnabled": 0,
            "InstanceName": None,
            "MachineName": MACHINE,
            "encrypt_option": None,
        }
    )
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
        "backups": _backups(),
        "jobs": []
        if express
        else [
            {
                "job_id": "6f1c9a52-0000-4000-8000-000000000001",
                "name": "qa-nightly-full",
                "enabled": True,
                "last_run_outcome": 1,
                "last_run_at": _ago(6),
            },
            {
                "job_id": "6f1c9a52-0000-4000-8000-000000000002",
                "name": "qa-index-maint",
                "enabled": True,
                "last_run_outcome": 0,
                "last_run_at": _ago(30),
            },
        ],
        "blocking": [
            {
                "session_id": 61,
                "blocking_session_id": 58,
                "wait_type": "LCK_M_S",
                "wait_time": 45000,
                "database_id": 5,
            }
        ],
        "long_tx": [{"session_id": 58, "transaction_begin_time": _ago(0.5)}],
        "perf": [
            {"counter_name": "Page life expectancy", "instance_name": "", "cntr_value": 3600},
            {"counter_name": "Batch Requests/sec", "instance_name": "", "cntr_value": 123456},
            {"counter_name": "Buffer cache hit ratio", "instance_name": "", "cntr_value": 990},
            {
                "counter_name": "Buffer cache hit ratio base",
                "instance_name": "",
                "cntr_value": 1000,
            },
            {"counter_name": "User Connections", "instance_name": "", "cntr_value": 12},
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
    out.update(_privileges(profile))
    return out
