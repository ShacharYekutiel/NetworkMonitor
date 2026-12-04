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
``columns`` maps of ``mssql_instance.yaml`` and ``netmon/infra/sql``). The ``about`` row also keeps
its SERVERPROPERTY names (``ProductVersion`` …) as aliases for older tests; new tests use
snake_case.

- ``databases``: ONE joined row per database, as the shipped statement returns it (sys.databases +
  master_files / dm_os_volume_stats + dm_db_log_stats ≥ 13.0.5026 or the perf-counter fallback +
  msdb backupset): state, recovery model, log reuse wait, size, volume free, log used %, and the
  last full / differential / log backup times (NULL when there is none).
- Per-database tables (``PER_DATABASE``: ``db_roles``, ``db_permissions``) are answered with the
  rows of the connection's current database only (``DB_NAME()``: LOGIN7's database or the last
  ``USE [x];``), as the real per-database reads return them.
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
PER_DATABASE = frozenset({"db_roles", "db_permissions"})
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
    # msdb backupset, last finish per type (D full, I differential, L log); None = never
    backups = {
        "master": {"full_backup_at": _ago(20)},
        "msdb": {"full_backup_at": _ago(20)},
        "qa_app": {  # full overdue (item 19 defaults: 168 h), differential and log recent
            "full_backup_at": _ago(200),
            "diff_backup_at": _ago(30),
            "log_backup_at": _ago(2),
        },
    }
    for r in rows:
        for col in ("full_backup_at", "diff_backup_at", "log_backup_at"):
            r[col] = backups.get(r["name"], {}).get(col)
    return rows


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
    about: dict[str, Any] = {
        "product_version": v["ProductVersion"],
        "product_level": v["ProductLevel"],
        "edition": v["Edition"],
        "engine_edition": v["EngineEdition"],
        "instance_name": None,
        "machine_name": MACHINE,
        "is_clustered": 0,
        "is_hadr_enabled": 0,
        "encrypt_option": None,
    }
    # SERVERPROPERTY-name aliases (older tests); new tests use the snake_case columns
    about.update({k: v[k] for k in ("ProductVersion", "ProductLevel", "Edition", "EngineEdition")})
    about.update(
        {"InstanceName": None, "MachineName": MACHINE, "IsClustered": 0, "IsHadrEnabled": 0}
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
