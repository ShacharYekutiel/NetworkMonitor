#!/usr/bin/env python3
"""[1.11 F] Upgrade test: a 1.10.0 installation with realistic data, upgraded in place to this
checkout (migrations 0050 -> 0055), then the downgrade refusals and the forced downgrade back to
1.10 (tests/upgrade/README.md).

    python tests/upgrade/upgrade_110.py --old <checkout of v1.10.0> --mode ts|pg \
        --pg "postgresql://postgres@127.0.0.1:25741/postgres" [--work DIR] [--keep]

Steps (each prints PASS / FAIL lines; the exit code is the number of failures):

1. Simulators on 127.0.0.1, free ports: snmpsim (v2c, an SNMPv3 authPriv user, a printer with its
   supplies table, a switch with ports), an HTTP target, the fake AD (LDAPS), one fake SSH device,
   the AWS mock (STS / EC2 over HTTPS).
2. The 1.10.0 server (`--old`) on a fresh database, seeded through its own API: devices with SNMP
   v2c / v3 credentials and a connection profile, sensors (one disabled), the printer template
   with its table kept in sync, port overrides and a manual topology link, LDAP sign-in settings,
   an SSH profile, a shared login, an AWS connection (access key) with an inventory account,
   toggles ON and OFF. Flap history and a flow-log source (which needs a passing flow-log test)
   are written in SQL in the 1.10 shape. SSH, LDAP and AWS tests pass on 1.10.
3. Snapshot of every table, the 1.10 server stopped, `netmon migrate` of this checkout.
4. Every 1.10 row is still there with the same values (renamed tables, columns and settings keys
   followed; columns 1.11 added are not compared); nothing enabled, disabled, paused or resumed.
5. This checkout's server: every stored secret opens with the installation's key (a rekey in a
   rolled-back transaction); the SNMP sensors are up; the SSH, LDAP and AWS tests pass again.
6. Downgrade: refused while a raw flow record exists (0055) and while a template link made in 1.11
   exists (0050); `NETMON_FORCE_DOWNGRADE=1` goes back to 0049, every 1.10 row is again as in the
   snapshot, the secrets open with 1.10.0's code and its server's sensors are up.

No AWS resource is created: every AWS call goes to the mock. Nothing outside 127.0.0.1 is contacted.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

HERE = Path(__file__).resolve().parent
NEW = HERE.parents[1]
FAILS: list[str] = []
ADMIN = ("admin", "Upgrade-test-pass-1")
SNMP_V3 = {"user": "netmon-v3", "auth": "upgrade-auth-key-1", "priv": "upgrade-priv-key-1"}
AWS_AK = "AKIAMOCKSTATIC000001"  # the AWS mock's static user (tests/sim/aws/mock_sts.py)
AWS_SK = "mockStaticSecretKey/000000000000000000000"
LDAP_BIND = (
    "CN=svc-netmon,OU=Service Accounts,OU=Example,DC=example,DC=net",
    "Passw0rd!",
)  # tests/sim/ldap/example.yaml
SSH_LOGIN = ("netmon-backup", "Backup-pass-1")  # tests/sim/ssh/fake_device.py defaults

# 1.10 table -> 1.11 table (0055 renames in place); the rest keep their names
RENAMED = {
    "aws_connections": "cloud_connections",
    "aws_accounts": "cloud_accounts",
    "aws_resources": "cloud_resources",
    "aws_resource_changes": "cloud_resource_changes",
    "aws_flowlog_sources": "cloud_traffic_sources",
    "aws_flowlog_objects": "cloud_traffic_objects",
    "aws_flowlog_cwl_tail": "cloud_traffic_tail",
    "aws_flow_interfaces": "cloud_traffic_interfaces",
    "aws_flow_records": "cloud_traffic_records",
}
# columns 0055 renamed inside a renamed table
RENAMED_COLS = {
    "cloud_resources": {"vpc_id": "network", "region": "location"},
    "cloud_resource_changes": {"vpc_id": "network", "region": "location"},
}
# tables whose content changes by design or by time (compared separately or not at all)
VOLATILE = {
    "alembic_version",
    "sessions",
    "audit_log",
    "events",
    "measurements",
    "measurements_1m",
    "measurements_1h",
    "flow_minute",
    "poll_stats",
    "settings",
    "aws_ip_index",
    "aws_flow_addresses",
    "flow_exporters",
    "upgrade_reports",
    "login_attempts",
    "notification_log",
}
# columns that change with time on their own (a check ran)
TIME_COLS = {
    "last_check_at",
    "last_status_change_at",
    "updated_at",
    "last_seen",
    "last_value",
    "status",
    "status_message",
    "state_json",
    "last_sync_at",
    "last_result",
    "next_run_at",
    "last_run_at",
    "last_refresh_at",
    "last_success_at",
    "detected_at",
    "last_poll_at",
    "last_used_at",
    "value",
    "time",
    # written by this test's own logins and connection tests after the upgrade
    "last_login_at",
    "last_test",
}


def say(ok: bool, what: str, detail: Any = "") -> None:
    line = f"{'PASS' if ok else 'FAIL'} {what}" + (
        f" — {detail}" if detail not in ("", None) else ""
    )
    print(line, flush=True)
    if not ok:
        FAILS.append(line)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def db_url(admin: str, name: str) -> str:
    u = urlsplit(admin)
    return urlunsplit((u.scheme, u.netloc, "/" + name, u.query, u.fragment))


class Procs:
    def __init__(self) -> None:
        self.items: list[tuple[str, subprocess.Popen]] = []

    def start(
        self, name: str, cmd: list[str], log: Path, env: dict | None = None, cwd: Path | None = None
    ) -> subprocess.Popen:
        f = open(log, "w")  # noqa: SIM115 - closed with the process
        p = subprocess.Popen(
            cmd, stdout=f, stderr=subprocess.STDOUT, env=env, cwd=cwd, start_new_session=True
        )
        self.items.append((name, p))
        return p

    def stop(self, p: subprocess.Popen, timeout: float = 30) -> None:
        if p.poll() is None:
            os.killpg(p.pid, signal.SIGTERM)
            try:
                p.wait(timeout)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid, signal.SIGKILL)
                p.wait(10)

    def stop_all(self) -> None:
        for _, p in reversed(self.items):
            self.stop(p, 10)


def wait_line(log: Path, needle: str, timeout: float = 60) -> None:
    end = time.time() + timeout
    while time.time() < end:
        if log.exists() and needle in log.read_text(errors="replace"):
            return
        time.sleep(0.3)
    raise RuntimeError(
        f"{log.name}: no {needle!r} after {timeout}s:\n{log.read_text(errors='replace')[-2000:]}"
    )


# ------------------------------------------------------------------------------------------ servers
def server_env(a: argparse.Namespace, port: int, extra: dict | None = None) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
    env.update(
        {
            "DATABASE_URL": a.db_url,
            "NETMON_DATA_DIR": str(a.data),
            "NETMON_HOST": "127.0.0.1",
            "NETMON_PORT": str(port),
            "NETMON_TEST_MODE": "1",
            "NETMON_SETUP_TOKEN": "upgrade-test-token",
            "NETMON_EXTRA_CA_FILE": a.ca_files,
            "NETMON_TRAP_PORT": "0",
            "NETMON_SYSLOG_PORT": "0",
            "NETMON_SYSLOG_TCP_PORT": "0",
            "NETMON_NETFLOW_PORT": "0",
            "NETMON_IPFIX_PORT": "0",
            "NETMON_SFLOW_PORT": "0",
            "NETMON_LOG_LEVEL": "info",
        }
    )
    if a.mode == "pg":
        env["NETMON_DISABLE_TIMESCALE"] = "1"
    else:
        env.pop("NETMON_DISABLE_TIMESCALE", None)
    env.update(extra or {})
    return env


def netmon(
    a: argparse.Namespace, tree: Path, args: list[str], extra: dict | None = None, port: int = 0
) -> subprocess.CompletedProcess:
    env = server_env(a, port or free_port(), extra)
    env["PYTHONPATH"] = str(tree / "backend")
    code = "import sys; from netmon.cli import main; sys.argv[0]='netmon'; sys.exit(main())"
    return subprocess.run(
        [a.python, "-c", code, *args],
        env=env,
        cwd=a.work,
        capture_output=True,
        text=True,
        timeout=1800,
    )


def start_server(
    a: argparse.Namespace, procs: Procs, tree: Path, tag: str
) -> tuple[subprocess.Popen, str]:
    port = free_port()
    env = server_env(a, port)
    env["PYTHONPATH"] = str(tree / "backend")
    code = "import sys; from netmon.cli import main; sys.argv[0]='netmon'; sys.exit(main())"
    log = a.work / f"server-{tag}.log"
    p = procs.start(f"server-{tag}", [a.python, "-c", code, "serve"], log, env=env, cwd=a.work)
    base = f"http://127.0.0.1:{port}"
    end = time.time() + 180
    while time.time() < end:
        if p.poll() is not None:
            raise RuntimeError(f"server {tag} exited:\n{log.read_text()[-3000:]}")
        try:
            if httpx.get(base + "/api/health", timeout=2).status_code == 200:
                return p, base
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    raise RuntimeError(f"server {tag} not ready:\n{log.read_text()[-3000:]}")


def client(base: str) -> httpx.Client:
    c = httpx.Client(base_url=base, timeout=60)
    st = c.get("/api/setup/status").json()
    if st.get("setup_required"):
        r = c.post(
            "/api/setup",
            json={
                "username": ADMIN[0],
                "password": ADMIN[1],
                "email": None,
                "language": "en",
                "setup_token": "upgrade-test-token",
            },
            headers={"X-Setup-Token": "upgrade-test-token"},
        )
        r.raise_for_status()
    r = c.post("/api/auth/login", json={"username": ADMIN[0], "password": ADMIN[1]})
    r.raise_for_status()
    return c


def ok_json(r: httpx.Response, what: str) -> Any:
    if r.status_code >= 300:
        raise RuntimeError(f"{what}: {r.status_code} {r.text[:600]}")
    return r.json() if r.content else None


# ------------------------------------------------------------------------------------------ SQL
async def sql(url: str, stmts: list[tuple[str, dict]] | str) -> list[list[dict]]:
    import asyncpg

    conn = await asyncpg.connect(url)
    out = []
    try:
        for s, p in [(stmts, {})] if isinstance(stmts, str) else stmts:
            keys = list(p)
            q = s
            for i, k in enumerate(keys, 1):
                q = q.replace(f":{k}", f"${i}")
            rows = await conn.fetch(q, *[p[k] for k in keys])
            out.append([dict(r) for r in rows])
    finally:
        await conn.close()
    return out


async def snapshot(url: str) -> dict[str, list[dict]]:
    import asyncpg

    conn = await asyncpg.connect(url)
    try:
        tables = [
            r["table_name"]
            for r in await conn.fetch(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public' "
                "AND table_type = 'BASE TABLE' ORDER BY 1"
            )
        ]
        snap: dict[str, list[dict]] = {}
        for t in tables:
            if t.startswith("_") or "_p20" in t:  # partitions: the parent holds their rows
                continue
            rows = await conn.fetch(
                f'SELECT row_to_json(_snap_row)::text AS j FROM "{t}" _snap_row'
            )  # noqa: S608
            snap[t] = sorted(
                (json.loads(r["j"]) for r in rows), key=lambda d: json.dumps(d, sort_keys=True)
            )
        pks = await conn.fetch(
            "SELECT tc.table_name AS t, kcu.column_name AS c "
            "FROM information_schema.table_constraints tc "
            "JOIN information_schema.key_column_usage kcu "
            "ON kcu.constraint_name = tc.constraint_name "
            "AND kcu.table_schema = tc.table_schema WHERE tc.table_schema = 'public' "
            "AND tc.constraint_type = 'PRIMARY KEY' ORDER BY kcu.ordinal_position"
        )
        snap["__pk"] = {}
        for r in pks:
            snap["__pk"].setdefault(r["t"], []).append(r["c"])
        snap["__revision"] = [
            dict(r) for r in await conn.fetch("SELECT version_num FROM alembic_version")
        ]
        return snap
    finally:
        await conn.close()


def keyed(rows: list[dict], pk: list[str] | None) -> dict[Any, dict]:
    """Rows by primary key (the whole row when the table has none)."""
    if pk:
        return {json.dumps([r.get(c) for c in pk]): r for r in rows}
    return {json.dumps(r, sort_keys=True): r for r in rows}


def compare(
    before: dict,
    after: dict,
    *,
    direction: str,
    ignore_tables: set[str] = frozenset(),
    expect: dict | None = None,
) -> None:
    """Every row of `before` is in `after` with the same values on the columns both have."""
    expect = expect or {}
    bad = 0
    for t, rows in before.items():
        if t.startswith("__") or t in VOLATILE or t in ignore_tables:
            continue
        nt = RENAMED.get(t, t) if direction == "up" else t
        if nt not in after:
            say(False, f"{direction}: table {t} is present", f"missing as {nt}")
            bad += 1
            continue
        cmap = RENAMED_COLS.get(nt, {}) if direction == "up" else {}
        pk = before["__pk"].get(t)
        a_rows = keyed(after[nt], pk)
        diffs = []
        for key, r in keyed(rows, pk).items():
            other = a_rows.get(key)
            if other is None:
                diffs.append(f"row {key} missing")
                continue
            for col, v in r.items():
                ncol = cmap.get(col, col)
                if ncol not in other or col in TIME_COLS:
                    continue
                if other[ncol] != v and (t, col) not in expect:
                    diffs.append(f"row {key} {col}: {v!r} -> {other[ncol]!r}")
        if diffs:
            bad += 1
            say(False, f"{direction}: {t} rows kept", f"{len(diffs)} differences: {diffs[:5]}")
    skip = VOLATILE | set(ignore_tables)
    n = sum(1 for t in before if not t.startswith("__") and t not in skip)
    say(bad == 0, f"{direction}: every compared table keeps its rows and values", f"{n} tables")


# ------------------------------------------------------------------------------ seed 1.10
def seed_110(a: argparse.Namespace, c: httpx.Client) -> dict:
    out: dict[str, Any] = {}
    s = a.sims
    # toggles ON and OFF (traps ON, syslog OFF, config backup ON, flows OFF, AWS inventory ON,
    # flow logs OFF,
    # the servers area ON, storage OFF, dashboards ON)
    ok_json(
        c.put(
            "/api/settings",
            json={
                "feature_traps_enabled": True,
                "feature_syslog_enabled": False,
                "feature_config_backup_enabled": True,
                "feature_flows_enabled": False,
                "feature_aws_inventory_enabled": True,
                "feature_aws_flow_logs_enabled": False,
                "feature_infra_servers_enabled": True,
                "feature_infra_storage_enabled": False,
                "feature_dashboards_enabled": True,
                "feature_ldap_enabled": False,
                "feature_flapping_enabled": True,
                "feature_noc_enabled": False,
            },
        ),
        "toggles",
    )
    g = ok_json(c.get("/api/tree"), "tree")["groups"][0]["id"]
    out["group"] = g
    v2 = {
        "version": "v2c",
        "port": s["snmp_port"],
        "timeout_s": 2,
        "retries": 1,
        "community": "public",
    }
    v3 = {
        "version": "v3",
        "port": s["snmp_port"],
        "timeout_s": 2,
        "retries": 1,
        "v3_username": SNMP_V3["user"],
        "v3_security_level": "authPriv",
        "v3_auth_protocol": "SHA",
        "v3_auth_key": SNMP_V3["auth"],
        "v3_priv_protocol": "AES128",
        "v3_priv_key": SNMP_V3["priv"],
    }
    d_v2 = ok_json(
        c.post(
            "/api/devices",
            json={
                "group_id": g,
                "name": "sim-v2c",
                "host": "127.0.0.1",
                "snmp_credentials": v2,
                "auto_sensors": [],
            },
        ),
        "device v2c",
    )
    d_v3 = ok_json(
        c.post(
            "/api/devices",
            json={
                "group_id": g,
                "name": "sim-v3",
                "host": "127.0.0.1",
                "snmp_credentials": v3,
                "auto_sensors": [],
            },
        ),
        "device v3",
    )
    prof = ok_json(
        c.post(
            "/api/connection-profiles",
            json={"kind": "snmp", "name": "Sim v2c profile", "credentials": v2},
        ),
        "snmp profile",
    )
    d_prof = ok_json(
        c.post(
            "/api/devices",
            json={
                "group_id": g,
                "name": "sim-profile",
                "host": "127.0.0.1",
                "snmp_profile_id": prof["id"],
                "auto_sensors": [],
            },
        ),
        "device with profile",
    )
    ssh_prof = ok_json(
        c.post(
            "/api/connection-profiles",
            json={
                "kind": "ssh",
                "name": "Fake switch SSH",
                "credentials": {
                    "username": SSH_LOGIN[0],
                    "password": SSH_LOGIN[1],
                    "port": s["ssh_port"],
                },
            },
        ),
        "ssh profile",
    )
    d_ssh = ok_json(
        c.post(
            "/api/devices",
            json={
                "group_id": g,
                "name": "fake-switch",
                "host": "127.0.0.1",
                "ssh_profile_id": ssh_prof["id"],
                "auto_sensors": [],
            },
        ),
        "ssh device",
    )
    out.update(
        d_v2=d_v2["id"],
        d_v3=d_v3["id"],
        d_prof=d_prof["id"],
        d_ssh=d_ssh["id"],
        prof=prof["id"],
        ssh_prof=ssh_prof["id"],
    )
    sens = {}
    for name, dev, typ, cfg in (
        ("Uptime v2c", d_v2, "snmp_system", {}),
        ("Uptime v3", d_v3, "snmp_system", {}),
        ("Uptime profile", d_prof, "snmp_system", {}),
        ("Web", d_v2, "http", {"url": f"http://127.0.0.1:{s['http_port']}/health"}),
        ("Paused web", d_v2, "http", {"url": f"http://127.0.0.1:{s['http_port']}/health"}),
    ):
        r = c.post(
            "/api/sensors",
            json={
                "device_id": dev["id"],
                "type": typ,
                "name": name,
                "interval_s": 30,
                "config": cfg,
            },
        )
        sens[name] = ok_json(r, f"sensor {name}")["id"]
    ok_json(
        c.patch(f"/api/sensors/{sens['Paused web']}", json={"enabled": False}), "pause a sensor"
    )
    out["sensors"] = sens
    # a device template with a table (printer supplies), kept in sync
    pv2 = {**v2, "port": s["printer_port"], "community": "printers"}
    d_pr = ok_json(
        c.post(
            "/api/devices",
            json={
                "group_id": g,
                "name": "sim-printer",
                "host": "127.0.0.1",
                "snmp_credentials": pv2,
                "auto_sensors": [],
            },
        ),
        "printer device",
    )
    out["d_printer"] = d_pr["id"]
    ok_json(
        c.post(f"/api/devices/{d_pr['id']}/apply-template", json={"template_id": "printer"}),
        "apply printer",
    )
    pre = ok_json(
        c.post(f"/api/devices/{d_pr['id']}/template-sync/printer/preview"), "sync preview"
    )
    ok_json(
        c.put(f"/api/devices/{d_pr['id']}/template-sync/printer", json={"enabled": True}), "sync ON"
    )
    out["template_sync"] = {
        k: (len(v) if isinstance(v, list) else v) for k, v in pre.items() if k in ("present", "new")
    }
    # ports of a switch: inventory, then a connected-kind override and an importance mark; a
    # manual topology
    # link to another device
    d_sw = ok_json(
        c.post(
            "/api/devices",
            json={
                "group_id": g,
                "name": "sim-switch",
                "host": "127.0.0.1",
                "snmp_credentials": {**v2, "port": s["switch_port"]},
                "auto_sensors": [],
                "port_inventory": "on",
            },
        ),
        "switch device",
    )
    out["d_switch"] = d_sw["id"]
    ok_json(c.post(f"/api/devices/{d_sw['id']}/ports/refresh"), "ports refresh")
    ports: list = []
    for _ in range(60):
        r = c.get(f"/api/devices/{d_sw['id']}/ports")
        ports = (r.json().get("ports") if r.status_code == 200 else None) or []
        if ports:
            break
        time.sleep(1)
    out["ports"] = len(ports)
    if ports:
        ix = ports[0]["if_index"]
        ok_json(
            c.put(f"/api/devices/{d_sw['id']}/ports/{ix}/connected-kind", json={"kind": "server"}),
            "port kind",
        )
        ok_json(
            c.put(f"/api/devices/{d_sw['id']}/ports/{ix}/importance", json={"important": True}),
            "importance",
        )
        ok_json(
            c.post(
                "/api/topology/links",
                json={
                    "a_device_id": d_sw["id"],
                    "a_if_index": ix,
                    "a_port": None,
                    "b_device_id": d_v3["id"],
                    "b_neighbor_id": None,
                    "b_if_index": None,
                    "b_port": "uplink",
                },
            ),
            "topology link",
        )
    # LDAP sign-in settings (the bind password is sealed), feature OFF
    ok_json(
        c.put(
            "/api/settings",
            json={
                "ldap": {
                    "servers": [f"127.0.0.1:{s['ldaps_port']}"],
                    "domain": "example.net",
                    "security": "ldaps",
                    "tls_verify": True,
                    "bind_dn": LDAP_BIND[0],
                    "bind_password": LDAP_BIND[1],
                    "base_dn": "DC=example,DC=net",
                }
            },
        ),
        "ldap settings",
    )
    # a shared login (credential account)
    r = c.post(
        "/api/credential-accounts",
        json={"name": "Shared svc", "username": "EXAMPLE\\svc-netmon", "password": "Shared-pass-1"},
    )
    out["shared_login"] = (
        ok_json(r, "shared login")["id"] if r.status_code < 300 else f"skipped {r.status_code}"
    )
    # AWS: a connection (access key, every call to the mock), an inventory account
    ov = [
        {"service": "sts", "region": "us-east-1", "url": s["aws_url"]},
        {"service": "ec2", "region": "us-east-1", "url": s["aws_url"]},
        {"service": "ec2", "region": "eu-west-1", "url": s["aws_url"]},
    ]
    conn = ok_json(
        c.post(
            "/api/aws/connections",
            json={
                "name": "Mock AWS",
                "auth_mode": "access_key",
                "region": "us-east-1",
                "proxy_mode": "direct",
                "endpoint_overrides": ov,
                "access_key_id": AWS_AK,
                "secret_access_key": AWS_SK,
            },
        ),
        "aws connection",
    )
    out["aws_conn"] = conn["id"]
    r = c.post(
        "/api/cloud/accounts",
        json={
            "name": "Mock account",
            "account_id": "111122223333",
            "connection_id": conn["id"],
            "regions": ["eu-west-1"],
            "enabled": False,
        },
    )
    out["aws_account"] = (
        r.json().get("id") if r.status_code < 300 else f"refused {r.status_code} {r.text[:200]}"
    )
    return out


async def seed_110_sql(a: argparse.Namespace, ids: dict) -> None:
    """The 1.10 rows that need a live flow-log test or days of history, in 1.10's own shape."""
    d = ids["d_switch"]
    await sql(
        a.db_url,
        [
            (
                "INSERT INTO port_flap_episodes "
                "(device_id, if_index, port_name, started_at, ended_at, transitions) VALUES "
                "(:d, 1, 'Gi1/0/1', now() - interval '3 days', "
                "now() - interval '3 days' + interval '20 minutes', 14), "
                "(:d, 2, 'Gi1/0/2', now() - interval '1 day', "
                "now() - interval '1 day' + interval '5 minutes', 6)",
                {"d": d},
            ),
            (
                "INSERT INTO aws_flowlog_sources (name, enabled, destination, "
                "connection_id, region, "
                "bucket, bucket_owner, prefix) VALUES ('Mock VPC logs', false, 's3', :c, "
                "'eu-west-1', 'mock-flow-logs', '111122223333', "
                "'AWSLogs/')",
                {"c": ids["aws_conn"]},
            ),
        ],
    )


# ------------------------------------------------------------------------------------------ main
def start_sims(a: argparse.Namespace, procs: Procs, tree: Path) -> dict:
    sim = tree / "tests" / "sim"
    s: dict[str, Any] = {}
    s["snmp_port"] = free_port()
    log = a.work / "snmpsim.log"
    procs.start(
        "snmpsim",
        [
            a.python,
            str(sim / "snmp_agent.py"),
            "--port",
            str(s["snmp_port"]),
            "--v3-user",
            SNMP_V3["user"],
            "--v3-auth-key",
            SNMP_V3["auth"],
            "--v3-priv-key",
            SNMP_V3["priv"],
            "--v3-auth-proto",
            "SHA",
            "--v3-priv-proto",
            "AES",
        ],
        log,
    )
    wait_line(log, "READY")
    s["printer_port"] = free_port()
    log = a.work / "snmpsim-printer.log"
    procs.start(
        "snmpsim-printer",
        [
            a.python,
            str(sim / "snmp_agent.py"),
            "--port",
            str(s["printer_port"]),
            "--data",
            str(sim / "discovery" / "printer"),
        ],
        log,
    )
    wait_line(log, "READY")
    s["switch_port"] = free_port()
    log = a.work / "snmpsim-switch.log"
    procs.start(
        "snmpsim-switch",
        [
            a.python,
            str(sim / "snmp_agent.py"),
            "--port",
            str(s["switch_port"]),
            "--data",
            str(sim / "discovery" / "switch"),
        ],
        log,
    )
    wait_line(log, "READY")
    s["http_port"] = free_port()
    procs.start(
        "http",
        [a.python, str(sim / "http_target.py"), "--port", str(s["http_port"])],
        a.work / "http.log",
    )
    certs = a.work / "certs"
    subprocess.run(
        [a.python, str(sim / "ldap" / "make_certs.py"), str(certs)], check=True, capture_output=True
    )
    s["ldaps_port"] = free_port()
    log = a.work / "fake_ad.log"
    procs.start(
        "fake_ad",
        [
            a.python,
            str(sim / "ldap" / "fake_ad.py"),
            "--certs",
            str(certs),
            "--ldaps-port",
            str(s["ldaps_port"]),
            "--ldap-port",
            "-1",
        ],
        log,
    )
    wait_line(log, "READY")
    s["ssh_port"] = free_port()
    log = a.work / "ssh.log"
    procs.start(
        "ssh",
        [
            a.python,
            str(sim / "ssh" / "fake_device.py"),
            "--state-dir",
            str(a.work / "ssh"),
            "--device",
            f"fake-switch=arubaos_switch@127.0.0.1:{s['ssh_port']}",
        ],
        log,
    )
    wait_line(log, "READY")
    pki = a.work / "aws-pki"
    subprocess.run(
        [a.python, str(sim / "bedrock" / "pki.py"), str(pki)], check=True, capture_output=True
    )
    hp, sp = free_port(), free_port()
    log = a.work / "aws_mock.log"
    procs.start(
        "aws",
        [
            a.python,
            str(sim / "bedrock" / "mock_bedrock.py"),
            "--port",
            str(hp),
            "--https-port",
            str(sp),
            "--pki",
            str(pki),
        ],
        log,
    )
    end = time.time() + 60
    while time.time() < end:
        try:
            httpx.get(f"http://127.0.0.1:{hp}/_requests", timeout=2)
            break
        except httpx.HTTPError:
            time.sleep(0.5)
    s["aws_url"] = f"https://127.0.0.1:{sp}"
    a.ca_files = f"{certs / 'ca.pem'}:{pki / 'trust.pem'}"
    return s


def wait_up(c: httpx.Client, sid: int, timeout: float = 120) -> dict:
    end = time.time() + timeout
    last: dict = {}
    while time.time() < end:
        last = c.get(f"/api/sensors/{sid}").json()
        if last.get("status") == "up":
            return last
        c.post(f"/api/sensors/{sid}/check")
        time.sleep(3)
    return last


def secrets_open(a: argparse.Namespace, tree: Path) -> tuple[bool, str]:
    """Every stored secret opens with the installation's key (a rekey, rolled back)."""
    code = f"""
import asyncio, sys
sys.path.insert(0, {str(tree / "backend")!r})
from netmon.config import load_settings
from netmon.cli import _existing_secret_key
from netmon.db.engine import make_engine
from netmon.services import rekey
async def main():
    s = load_settings(); key = _existing_secret_key(s)
    e = make_engine(s.async_database_url)
    async with e.connect() as conn:
        tr = await conn.begin()
        n = await conn.run_sync(lambda c: rekey.rekey_all(c, key, 'x' * 64))
        await tr.rollback()
    await e.dispose()
    print('OPENED', n)
asyncio.run(main())
"""
    env = server_env(a, 0)
    r = subprocess.run([a.python, "-c", code], env=env, capture_output=True, text=True, timeout=300)
    return r.returncode == 0 and "OPENED" in r.stdout, (r.stdout + r.stderr).strip()[-400:]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--old", required=True, type=Path, help="a checkout of v1.10.0")
    ap.add_argument("--mode", choices=["ts", "pg"], required=True)
    ap.add_argument(
        "--pg", required=True, help="admin URL of the PostgreSQL server (CREATE DATABASE)"
    )
    ap.add_argument("--python", default=sys.executable)
    ap.add_argument("--work", type=Path, default=None)
    ap.add_argument("--keep", action="store_true", help="keep the database and the work directory")
    a = ap.parse_args()
    a.python = str(Path(a.python).absolute())
    a.old = a.old.resolve()
    a.work = (a.work or Path(tempfile.mkdtemp(prefix=f"netmon-upg110-{a.mode}-"))).resolve()
    a.work.mkdir(parents=True, exist_ok=True)
    a.data = a.work / "data"
    a.data.mkdir(exist_ok=True)
    name = f"netmon_upg110_{a.mode}_{os.getpid()}"
    a.db_url = db_url(a.pg, name)
    asyncio.run(sql(a.pg, f'CREATE DATABASE "{name}"'))
    procs = Procs()
    print(f"work {a.work}  database {name}", flush=True)
    try:
        a.sims = start_sims(a, procs, NEW)
        # ---- 1.10.0
        r = netmon(a, a.old, ["migrate"])
        say(
            r.returncode == 0,
            "1.10.0 migrate (fresh install)",
            r.stderr[-300:] if r.returncode else "",
        )
        old, base = start_server(a, procs, a.old, "110")
        c = client(base)
        ver = c.get("/api/health/details").json().get("version")
        say(ver == "1.10.0", "1.10.0 server runs", ver)
        ids = seed_110(a, c)
        asyncio.run(seed_110_sql(a, ids))
        print("seeded", json.dumps(ids), flush=True)
        for n in ("Uptime v2c", "Uptime v3", "Uptime profile", "Web"):
            st = wait_up(c, ids["sensors"][n])
            say(
                st.get("status") == "up",
                f"1.10: sensor {n} up before the upgrade",
                st.get("status_message"),
            )
        r = c.post(
            f"/api/connection-profiles/{ids['ssh_prof']}/test", json={"device_id": ids["d_ssh"]}
        )
        say(
            r.status_code == 200 and r.json().get("ok") is True,
            "1.10: SSH profile logs in to the fake device",
            r.text[:300],
        )
        r = c.post("/api/ldap/test", json={})
        say(
            r.status_code == 200 and r.json().get("ok") is True,
            "1.10: LDAP test binds with the stored password",
            r.text[:300],
        )
        r = c.post(
            "/api/aws/connections/test", json={"connection_id": ids["aws_conn"], "connection": None}
        )
        steps = (
            {x.get("step"): x.get("ok") for x in (r.json().get("steps") or [])}
            if r.status_code == 200
            else {}
        )
        say(
            steps.get("identity") is True,
            "1.10: AWS connection test passes identity against the mock STS",
            steps or r.text[:300],
        )
        procs.stop(old)
        before = asyncio.run(snapshot(a.db_url))
        say(
            before["__revision"][0]["version_num"].startswith("0049"),
            "1.10 database at 0049",
            before["__revision"],
        )
        (a.work / "before.json").write_text(json.dumps(before, default=str))
        # ---- upgrade in place
        t0 = time.time()
        r = netmon(a, NEW, ["migrate"])
        say(
            r.returncode == 0,
            "1.11 migrate (0050 -> 0055)",
            (r.stdout + r.stderr)[-400:] if r.returncode else f"{time.time() - t0:.1f}s",
        )
        after = asyncio.run(snapshot(a.db_url))
        (a.work / "after.json").write_text(json.dumps(after, default=str))
        say(
            after["__revision"][0]["version_num"].startswith("0055"),
            "database at 0055",
            after["__revision"],
        )
        compare(before, after, direction="up")
        # history: every 1.10 measurement and event is still there
        for t in ("measurements", "events"):
            if t in before:
                pk = before["__pk"].get(t) or (
                    ["id"] if before[t] and "id" in before[t][0] else None
                )
                missing = set(keyed(before[t], pk)) - set(keyed(after.get(t, []), pk))
                say(
                    not missing,
                    f"up: every 1.10 row of {t} is kept",
                    f"{len(before[t])} rows, {len(missing)} missing",
                )
        # settings: every 1.10 key keeps its value (renamed keys under their new names)
        bset = {r["key"]: r["value"] for r in before["settings"]}
        aset = {r["key"]: r["value"] for r in after["settings"]}
        ren = {
            "feature_aws_inventory_enabled": "feature_cloud_inventory_enabled",
            "feature_aws_flow_logs_enabled": "feature_cloud_traffic_enabled",
        }

        def new_key(k: str) -> str:
            if k in ren:
                return ren[k]
            for o, n in (
                ("aws_inventory_", "cloud_inventory_"),
                ("aws_flowlogs_", "cloud_traffic_"),
                ("aws_change_retention_days", "cloud_change_retention_days"),
                ("aws_deleted_keep_days", "cloud_deleted_keep_days"),
            ):
                if k.startswith(o):
                    return n + k[len(o) :]
            return k

        lost = [k for k, v in bset.items() if aset.get(new_key(k), aset.get(k)) != v]
        say(not lost, "settings: every 1.10 value kept (renamed keys followed)", lost[:10])
        # the 1.10 table sync is a template link with an snmp_table rule, active, last run kept
        sync = before["device_template_sync"]
        links = [
            x for x in after.get("template_bindings", []) if x["device_id"] == ids["d_printer"]
        ]
        rules = [
            x for x in after.get("discovery_rules", []) if links and x["link_id"] == links[0]["id"]
        ]
        say(
            len(sync) == 1
            and sync[0]["enabled"] is True
            and len(links) == 1
            and links[0]["state"] == "active"
            and len(rules) == 1
            and rules[0]["kind"] == "snmp_table"
            and rules[0]["legacy_source"] == "template_sync"
            and str(rules[0]["last_sync_at"])[:19] == str(sync[0]["last_sync_at"])[:19],
            "the 1.10 table sync is an active template link with its snmp_table rule and last run",
            {
                "links": [(x["template_id"], x["state"]) for x in links],
                "rules": [r["kind"] for r in rules],
            },
        )
        printer_sensors = [x["id"] for x in before["sensors"] if x["device_id"] == ids["d_printer"]]
        linked = [
            x["id"]
            for x in after["sensors"]
            if x["device_id"] == ids["d_printer"] and x.get("link_id")
        ]
        say(
            sorted(printer_sensors) == sorted(linked),
            "every sensor of the printer belongs to its link",
            {"before": printer_sensors, "linked": linked},
        )
        # nothing started or stopped
        bs = {r["id"]: r["enabled"] for r in before["sensors"]}
        as_ = {r["id"]: r["enabled"] for r in after["sensors"]}
        changed = {k: (bs[k], as_.get(k)) for k in bs if as_.get(k) != bs[k]}
        say(not changed, "no sensor enabled or disabled by the upgrade", changed)
        bb = {r["id"]: r.get("state") for r in before.get("template_bindings", [])}
        ab = {r["id"]: r.get("state") for r in after.get("template_bindings", [])}
        bchanged = {k: (bb[k], ab.get(k)) for k in bb if ab.get(k) != bb[k]}
        say(not bchanged, "no 1.10 template binding paused or resumed by the upgrade", bchanged)
        # ---- 1.11 server: credentials still open and work against the simulators
        okk, detail = secrets_open(a, NEW)
        say(okk, "every stored secret opens with the installation's key (rekey dry run)", detail)
        new, base = start_server(a, procs, NEW, "111")
        c = client(base)
        for n in ("Uptime v2c", "Uptime v3", "Uptime profile", "Web"):
            st = wait_up(c, ids["sensors"][n])
            say(
                st.get("status") == "up",
                f"1.11: sensor {n} up after the upgrade",
                st.get("status_message"),
            )
        st = c.get(f"/api/sensors/{ids['sensors']['Paused web']}").json()
        say(
            st.get("enabled") is False,
            "1.11: the disabled sensor stays disabled",
            st.get("enabled"),
        )
        r = c.post(
            f"/api/connection-profiles/{ids['ssh_prof']}/test", json={"device_id": ids["d_ssh"]}
        )
        say(
            r.status_code == 200 and r.json().get("ok") is True,
            "1.11: SSH profile logs in to the fake device",
            r.text[:300],
        )
        r = c.post("/api/ldap/test", json={})
        say(
            r.status_code == 200 and r.json().get("ok") is True,
            "1.11: LDAP test binds with the stored password",
            r.text[:300],
        )
        r = c.post(
            "/api/cloud/test",
            json={"target": "connection", "connection_id": ids["aws_conn"], "connection": None},
        )
        steps = (
            {s.get("step"): s.get("ok") for s in (r.json().get("steps") or [])}
            if r.status_code == 200
            else {}
        )
        say(
            steps.get("identity") is True,
            "1.11: AWS connection test passes identity against the mock STS",
            r.text[:300] if not steps.get("identity") else steps,
        )
        conns = c.get("/api/cloud/connections").json()
        row = next((x for x in after["cloud_connections"] if x["id"] == ids["aws_conn"]), {})
        say(
            any(x.get("id") == ids["aws_conn"] and x.get("name") == "Mock AWS" for x in conns)
            and row.get("provider") == "aws",
            "1.11: the AWS connection is listed as a cloud connection (provider aws)",
        )
        rep = c.get("/api/upgrade-report")
        say(rep.status_code in (200, 404), "1.11: upgrade report answers", rep.status_code)
        # 1.11-only data for the refusals: a raw flow record, and a template link made in 1.11
        procs.stop(new)
        asyncio.run(
            sql(
                a.db_url,
                [
                    (
                        "INSERT INTO flow_records (time, exporter_id, src_ip, dst_ip, "
                        "protocol, src_port, "
                        "dst_port, bytes, packets) "
                        "VALUES (now(), 1, '10.0.0.1', '10.0.0.2', 6, 1234, 443, 100, 1)",
                        {},
                    )
                ],
            )
        )
        r = netmon(a, NEW, ["migrate", "--to", "0049"])
        out = r.stdout + r.stderr
        say(
            r.returncode != 0 and "0055 downgrade refused" in out,
            "downgrade refused while a raw flow record exists",
            out[-300:],
        )
        rev = asyncio.run(sql(a.db_url, "SELECT version_num FROM alembic_version"))[0][0][
            "version_num"
        ]
        say(rev.startswith("0055"), "a refused downgrade leaves the database at 0055", rev)
        asyncio.run(sql(a.db_url, "DELETE FROM flow_records"))
        new, base = start_server(a, procs, NEW, "111b")
        c = client(base)
        r = c.post(f"/api/devices/{ids['d_v3']}/apply-template", json={"template_id": "printer"})
        say(r.status_code < 300, "1.11: a device template linked after the upgrade", r.text[:200])
        procs.stop(new)
        r = netmon(a, NEW, ["migrate", "--to", "0049"])
        out = r.stdout + r.stderr
        say(
            r.returncode != 0 and "downgrade refused" in out,
            "downgrade refused while a 1.11 template link exists",
            out[-300:],
        )
        r = netmon(a, NEW, ["migrate", "--to", "0049"], extra={"NETMON_FORCE_DOWNGRADE": "1"})
        say(r.returncode == 0, "forced downgrade to 0049", (r.stdout + r.stderr)[-400:])
        down = asyncio.run(snapshot(a.db_url))
        (a.work / "down.json").write_text(json.dumps(down, default=str))
        say(
            down["__revision"][0]["version_num"].startswith("0049"),
            "database back at 0049",
            down["__revision"],
        )
        say(
            not any(
                t in down
                for t in (
                    "cloud_connections",
                    "template_links",
                    "flow_records",
                    "cloud_devices",
                    "discovery_rules",
                    "protection_exceptions",
                )
            ),
            "no 1.11 table is left after the downgrade",
        )
        compare(before, down, direction="down")
        okk, detail = secrets_open(a, a.old)
        say(okk, "after the downgrade every secret opens with 1.10.0's code", detail)
        old, base = start_server(a, procs, a.old, "110b")
        c = client(base)
        for n in ("Uptime v2c", "Uptime v3", "Uptime profile"):
            st = wait_up(c, ids["sensors"][n])
            say(
                st.get("status") == "up",
                f"1.10 again: sensor {n} up after the downgrade",
                st.get("status_message"),
            )
        procs.stop(old)
    except Exception as e:  # noqa: BLE001
        import traceback

        traceback.print_exc()
        say(False, "run aborted", repr(e)[-1500:])
    finally:
        procs.stop_all()
        if not a.keep:
            try:
                asyncio.run(sql(a.pg, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
            except Exception as e:  # noqa: BLE001
                print("drop database:", e)
            shutil.rmtree(a.work, ignore_errors=True)
    print(f"\n{len(FAILS)} failure(s)")
    for f in FAILS:
        print("  " + f)
    return len(FAILS)


if __name__ == "__main__":
    sys.exit(main())
