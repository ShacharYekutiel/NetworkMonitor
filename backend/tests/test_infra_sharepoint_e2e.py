"""[infra-S7] S7-Q3 — SharePoint end to end against the simulators (both DB modes; plan S7-Q3;
architecture § IT.12; api.md § [infra-S7]).

The real API, collector, writer and database; the synthetic farm `QA-SPFARM-SE` of
tests/sim/winrm/sharepoint/farm.py served by:
- three WS-Man sims (`--sharepoint QA-SPSE-0n`), each listening on its server's own loopback
  address, the address the HTTP mock gives that server (one device = one address, as at a site);
- the HTTP mock (tests/sim/sharepoint_http.py): the load balancer (the farm device's host) and
  one listener per server; QA-SPSE-02 answers `intranet` with 503 (health score 10);
- the TDS stub with the farm's SQL instance (tests/sim/tds/fixtures/sharepoint_se.json).

The site trusts the mock's CA through `NETMON_EXTRA_CA_FILE` (the member checks carry no
credential, so their trust is the installation's); the farm device has an `http_api` credential
with that CA only (trust only, allowed beside a vhost check).

Flow:
1. the three servers: `winrm` credential → `sharepoint_server` bound (dry run: SE build,
   supported, every query ok; then for real) → collected: the `setup` row holds the farm id;
2. the farm device bound with a seed (dry run: the `sharepoint` block from the stored rows, no
   web-application request, nothing stored; then for real: the farm row);
3. members: preview from the stored rows (all three `link`), confirm (`member_of` source winrm);
4. one farm pass: the web applications through the load balancer and on each member — the
   503 member is the one failing, the wrong-name / self-signed certificates are reported (no
   GET over them), the farm card counts it all;
5. certificates: days left, chain, name (owner item 32 defaults);
6. the content databases as the foreign view over the linked `mssql_instance` binding (row
   filter, cell bounds), and the members' `servers` view;
7. member notices: a member reporting another farm id → `removed` (kept); a server of the farm
   that is not a member → `new`; each announced once with one `infra_sync` event.

At every step (NL-1…NL-4): no `Authorization` header ever reaches the HTTP mock (only GET, no
cookie, no redirect followed); the registry `dsn` value is never asked for (the WS-Man sims'
registry-read log; no violation); zero TDS connections and statements during the farm pass and
the farm's reads; no password, `dsn` text, response body or cookie in any API answer, event,
audit row, sensor message, collection state or log record.
"""

# ruff: noqa: E501  (flow steps read best one assertion per line)
from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Callable, Iterator
from typing import Any

import httpx
import pytest

from netmon.runtime import Runtime
from tests import h1_cards as h1
from tests.conftest import make_device, requires_db
from tests.conftest_sharepoint import SharePointHttp, sharepoint_farm_model, sharepoint_tds
from tests.conftest_tds import TdsStub, mssql_catalog
from tests.conftest_winrm import WinrmSim
from tests.test_infra_vmware_e2e import q
from tests.test_infra_windows_e2e import (  # noqa: F401  (guard: the log-capture fixture by name)
    SecretGuard,
    WinLab,
    assert_no_secret,
    assert_read_only,
    basic_cred,
    bind,
    guard,
    sensors,
    server_device,
)

pytestmark = [requires_db]
pytest.importorskip("pytds")

F = sharepoint_farm_model()
FARM = F.farm("QA-SPFARM-SE")
SERVERS = [s.name for s in FARM.servers]  # QA-SPSE-01 … 03
FAILING = "QA-SPSE-02"  # intranet answers 503 there (health score 10)
BUILD = F.VERSIONS["se"]["build"]
OS_FIXTURE = F.VERSIONS["se"]["os_fixture"]
OTHER_FARM_ID = F.farm("QA-SPFARM-SE2").farm_id
AUTH_PW = "Sp-E2E-HTTP-PW-MARKER-31"  # test marker of an http_api credential, never a real secret
# owner item 40 option b (≤ 200 characters): SharePoint's databases, and model / tempdb, which the
# stub's SharePoint instance refuses as any database outside master / msdb
SKIP_RULE = (
    r"^(SharePoint_|WSS_|SP_|Search_Service_|Managed Metadata|Secure_Store_|AppMng_|Bdc_|"
    r"StateService_|User Profile|model$|tempdb$)"
)
# what must never leave the product (NL-3): the sims' markers, the dsn text, bodies, cookies
# (the bodies: the mock's 302 / 401 / 503 texts; a 200 body holds the keyword, which is the
# admin's own param and shown as such)
NEVER = ("QA-LEAK-MARKER", "Initial Catalog", "Data Source=", "SPSessionQA", "Object moved",
         "401 UNAUTHORIZED", "Service Unavailable", "WWW-Authenticate", "Authenticate.aspx",
         "SPRequestGuid", "X-MS-InvokeApp")  # fmt: skip


# ------------------------------------------------------------------ the lab
class SpLab:
    def __init__(
        self, rt: Runtime, admin: httpx.AsyncClient, mock: SharePointHttp,
        sims: dict[str, WinrmSim], stub: TdsStub, col: WinLab,
    ) -> None:  # fmt: skip
        self.rt, self.admin, self.mock, self.sims, self.stub, self.col = (
            rt, admin, mock, sims, stub, col,
        )  # fmt: skip
        self.answers: list[str] = []  # every API answer of the flow (NL-3 at the end)
        self.servers: dict[str, dict[str, int]] = {}  # name → {"id", "binding"}
        self.sql: dict[str, int] = {}
        self.farm: dict[str, int] = {}

    @property
    def secrets(self) -> list[str]:
        return [*(s.password for s in self.sims.values()), self.stub.password, AUTH_PW]

    async def api(self, method: str, path: str, want: int = 200, **kw: Any) -> Any:
        r = await self.admin.request(method, path, **kw)
        assert r.status_code == want, (path, r.status_code, r.text)
        self.answers.append(r.text)
        return r.json() if r.content else None

    async def card(self, path: str | None = None) -> Any:
        """[1.11 stage D] owner H1 removed `GET /api/infra/sharepoint[/{binding_id}]`: the farm's
        card facts are read through the store function the route called (`h1_cards`), and the
        answer joins the NL-3 check like any other."""
        r = await h1.get(self.rt, path or f"/api/infra/sharepoint/{self.farm['binding']}")
        assert r.status_code == 200, (path, r.status_code, r.text)
        self.answers.append(r.text)
        return r.json()

    def web_apps(self) -> list[dict[str, Any]]:
        """The farm's web applications as the bind dialog sends them (the mock's ports)."""
        return [{"id": w.id, "host": w.host, "scheme": w.scheme, "keyword": w.keyword or "",
                 "port": self.mock.port if w.scheme == "https" else self.mock.http_port,
                 "cert": w.scheme == "https"} for w in FARM.web_apps]  # fmt: skip

    def tds_count(self) -> int:
        return len(self.stub.entries())

    def nl(self) -> None:
        """NL-1 / NL-3 / NL-4 after every step: the mock saw GETs only, never an Authorization
        header, a cookie or a followed redirect; no sim was asked for the `dsn`; the WS-Man
        servers saw read-only operations; the SQL instance only catalog statements in master /
        msdb."""
        reqs = self.mock.requests()
        assert not [e for e in reqs if e["authorization"]], (
            "an Authorization header reached a web application"
        )
        assert {e["method"] for e in reqs} <= {"GET"}, reqs
        assert self.mock.violations() == [], self.mock.violations()
        for name, sim in self.sims.items():
            reads = sim.registry_reads()
            assert all((v or "").lower() != "dsn" for _k, v in reads), (name, reads)
            assert all("\\secure" not in k.lower() or v in (None, "Id") for k, v in reads), (
                name,
                reads,
            )
            assert sim.violations() == [], (name, sim.violations())
        assert_read_only(*self.sims.values())
        assert self.stub.violations == [], self.stub.violations


@pytest.fixture
def site_trust(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[str], None]]:
    from netmon import tlsutil

    def trust(ca_file: str) -> None:
        monkeypatch.setenv(tlsutil.EXTRA_CA_ENV, ca_file)
        tlsutil.client_ssl_context.cache_clear()
        tlsutil.trust_bundle_pem.cache_clear()

    yield trust
    monkeypatch.delenv(tlsutil.EXTRA_CA_ENV, raising=False)
    tlsutil.client_ssl_context.cache_clear()
    tlsutil.trust_bundle_pem.cache_clear()


@pytest.fixture
async def sp(
    rt: Runtime,
    admin: httpx.AsyncClient,
    sharepoint_http_factory: Callable[..., SharePointHttp],
    winrm_sim_factory: Callable[..., WinrmSim],
    tds_sim_factory: Callable[..., TdsStub],
    site_trust: Callable[[str], None],
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[SpLab]:
    r = await admin.put("/api/settings", json={
        "feature_audit_enabled": True, "alert_grouping_enabled": False,
        "feature_infra_applications_enabled": True, "feature_infra_servers_enabled": True,
        # owner item 40 option b, as an admin of a SharePoint instance sets it: the S5 rights check
        # enters no SharePoint database, so the stub's violation log (only master / msdb) stays a
        # check of every SQL statement of the flow
        "infra_sql_privilege_skip_dbs": SKIP_RULE})  # fmt: skip
    assert r.status_code == 200, r.text
    rt.features.values["infra_applications"] = True
    rt.features.values["infra_servers"] = True
    mock = sharepoint_http_factory()
    site_trust(mock.ca_file)
    sims = {
        n: winrm_sim_factory(version=OS_FIXTURE, sharepoint=n, host=mock.address(n))
        for n in SERVERS
    }
    stub = tds_sim_factory(capture=sharepoint_tds("se"))
    mssql_catalog(stub)
    col = WinLab(rt, monkeypatch)
    await col.start()
    try:
        yield SpLab(rt, admin, mock, sims, stub, col)
    finally:
        await col.end()
        rt.features.values.pop("infra_applications", None)
        rt.features.values.pop("infra_servers", None)
        await admin.put("/api/settings", json={"feature_infra_applications_enabled": False,
                                               "feature_infra_servers_enabled": False,
                                               "infra_sql_privilege_skip_dbs": ""})  # fmt: skip


async def _set_rows(rt: Runtime, binding: int, key: str) -> dict[str, dict[str, Any]]:
    rows = await q(rt, "SELECT i.key, i.attributes FROM infra_instances i JOIN infra_instance_sets t ON t.id = i.set_id "
                       "WHERE t.binding_id = :b AND t.set_key = :k", b=binding, k=key)  # fmt: skip
    return {str(r.key): dict(r.attributes or {}) for r in rows}


async def _farm_pass(lab: SpLab) -> int:
    """One collection of the farm device only (its `http` group, the `each_member` requests
    included), through the collector's own planning; the other due groups wait a round."""
    c = lab.col
    await c.c.idle()
    c.now[0] += 4000
    await c.c.reload()
    groups = [g for g in c.c.due_groups() if g[0][0] == lab.farm["id"]]
    assert groups and all(gk[1] == "http" for gk, _u, _d in groups), groups
    await asyncio.gather(*(c.c._run_group(gk, units, due) for gk, units, due in groups))  # noqa: SLF001
    await c.c.idle()
    await c.c.writer.flush()
    await lab.rt.drain()
    return len(groups)


async def _infra_sync_events(rt: Runtime) -> list[str]:
    rows = await q(rt, "SELECT message FROM events WHERE kind = 'infra_sync' ORDER BY id")
    return [str(r.message) for r in rows]


# ------------------------------------------------------------------ the flow
async def _step1_servers(lab: SpLab) -> None:
    for name in SERVERS:
        sim = lab.sims[name]
        dev = await server_device(lab.admin, sim, name, basic_cred(sim))
        p = await bind(lab.admin, dev, "sharepoint_server", dry_run=True)
        lab.answers.append(json.dumps(p))
        assert (p["detected_version"], p["version_status"]) == (BUILD, "supported"), p
        assert {qq["id"]: qq["status"] for qq in p["queries"]} == {
            qq["id"]: "ok" for qq in p["queries"]
        }, p["queries"]
        assert await q(lab.rt, "SELECT 1 FROM template_bindings WHERE device_id = :d", d=dev) == []
        b = await bind(lab.admin, dev, "sharepoint_server")
        lab.servers[name] = {"id": dev, "binding": int(b["id"])}
    # the SQL instance of the farm (S5, unchanged): its databases set is what the farm shows
    sql = await make_device(
        lab.admin, name=FARM.sql_instance, host=lab.stub.addresses[0], infra_kind="server"
    )
    r = await lab.admin.put(f"/api/devices/{sql['id']}/node-credentials/db", json={"credentials": {
        "auth": "sql", "username": lab.stub.username, "password": lab.stub.password, "port": lab.stub.port,
        "encrypt": "mandatory", "verify_tls": False, "pinned_sha256": lab.stub.cert_sha256}})  # fmt: skip
    assert r.status_code == 200, r.text
    sb = await bind(lab.admin, int(sql["id"]), "mssql_instance")
    lab.sql = {"id": int(sql["id"]), "binding": int(sb["id"])}
    await lab.col.cycle(2)
    for name, s in lab.servers.items():
        sens = await sensors(lab.rt, s["id"])
        assert sens["WinRM collection"].status == "up", (
            name,
            {k: (v.status, v.status_message) for k, v in sens.items()},
        )
        setup = await _set_rows(lab.rt, s["binding"], "setup")
        (row,) = setup.values()
        assert (row["farm_id"], row["version"], row["server_role"]) == (
            FARM.farm_id,
            BUILD,
            F.server(name).role,
        ), row
    rows = await q(lab.rt, "SELECT i.label FROM infra_instances i JOIN infra_instance_sets t ON t.id = i.set_id "
                           "WHERE t.binding_id = :b AND t.set_key = 'databases'", b=lab.sql["binding"])  # fmt: skip
    labels = {str(r.label) for r in rows}
    assert set(sharepoint_tds("se")["content_dbs"]) <= labels, sorted(labels)
    lab.nl()


async def _step2_farm(lab: SpLab) -> None:
    farm = await make_device(
        lab.admin, name=FARM.name, host=lab.mock.address("lb"), infra_kind="service"
    )
    fid = int(farm["id"])
    # trust only (the mock's CA): allowed beside a vhost check, never sent as a credential
    r = await lab.admin.put(f"/api/devices/{fid}/node-credentials/http_api", json={
        "credentials": {"auth": "none", "verify_tls": True, "ca_pem": lab.mock.ca_pem}})  # fmt: skip
    assert r.status_code == 200, r.text
    seed = lab.servers[SERVERS[0]]
    body = {"params": {"web_apps": lab.web_apps(), "sql_instances": [lab.sql["binding"]]},
            "sharepoint": {"seed_device_id": seed["id"]}}  # fmt: skip
    lab.mock.clear_log()
    p = await bind(lab.admin, fid, "sharepoint_farm", dry_run=True, **body)
    lab.answers.append(json.dumps(p))
    s = p["sharepoint"]
    assert s["farm_id"] == FARM.farm_id and s["farm_id_note"] is None and s["seed_error"] is None
    assert s["seed"] == {"device_id": seed["id"], "name": SERVERS[0]}
    assert {x["name"]: (x["action"], x["device_id"], x["source"]) for x in s["servers"]} == {
        n: ("link", lab.servers[n]["id"], "farm_id") for n in SERVERS}  # fmt: skip
    assert (s["version"]["build"], s["version"]["product"], s["version"]["version_status"]) == (
        BUILD,
        "se",
        "supported",
    )
    content = sharepoint_tds("se")["content_dbs"]
    assert s["sql_instances"] == [
        {"binding_id": lab.sql["binding"], "label": FARM.sql_instance, "content_dbs": len(content)}
    ]
    n = len(SERVERS)
    assert {w["id"]: (w["checks"], w["member_checks"]) for w in s["web_apps"]} == {
        w.id: (1 + n + (1 if w.scheme == "https" else 0), n) for w in FARM.web_apps}  # fmt: skip
    web = [qq for qq in p["queries"] if qq["id"].startswith("web_app")]
    assert web and all(
        qq["message"] == "not run by a dry run (ask for a probe to send it)" for qq in web
    )
    assert lab.mock.requests() == []  # a dry run sends no web-application request
    assert await q(lab.rt, "SELECT 1 FROM infra_sharepoint_farms") == []
    b = await bind(lab.admin, fid, "sharepoint_farm", **body)
    lab.answers.append(json.dumps(b))
    lab.farm = {"id": fid, "binding": int(b["id"])}
    rows = await q(
        lab.rt,
        "SELECT CAST(farm_id AS text) AS f, seed_device_id FROM infra_sharepoint_farms WHERE binding_id = :b",
        b=lab.farm["binding"],
    )
    assert [(r.f, r.seed_device_id) for r in rows] == [(FARM.farm_id, seed["id"])]
    lab.nl()


async def _step3_members(lab: SpLab) -> None:
    url = f"/api/infra/sharepoint/{lab.farm['binding']}"
    prev = await lab.api("GET", f"{url}/members/preview")
    assert {i["name"]: (i["action"], i["device_id"]) for i in prev["items"]} == {
        n: ("link", lab.servers[n]["id"]) for n in SERVERS}  # fmt: skip
    res = await lab.api("POST", f"{url}/members", json={"items": [
        {"server": n, "action": "link", "device_id": lab.servers[n]["id"]} for n in SERVERS]})  # fmt: skip
    assert res["linked"] == len(SERVERS) and res["created"] == 0, res
    rel = await q(
        lab.rt,
        "SELECT from_device_id, source FROM infra_relations WHERE kind = 'member_of' AND binding_id = :b",
        b=lab.farm["binding"],
    )
    assert sorted((r.from_device_id, r.source) for r in rel) == sorted(
        (lab.servers[n]["id"], "winrm") for n in SERVERS
    )
    # [1.11 stage D] the card route is gone (H1); the confirmed members are listed by the farm
    # link set-up (`members` of the members preview, stored rows only), the version by the card
    # facts
    await lab.api("GET", url, want=404)
    await lab.api("GET", "/api/infra/sharepoint", want=404)
    setup = await lab.api("GET", f"{url}/members/preview")
    assert sorted(m["name"] for m in setup["members"]) == SERVERS, setup
    assert {m["version"] for m in setup["members"]} == {BUILD}, setup
    assert setup["items"] == [], setup  # every server of the farm is a member now
    card = await lab.card()
    assert sorted(m["name"] for m in card["members"]) == SERVERS
    assert card["version"]["build"] == BUILD and card["mixed_builds"] is False
    lab.nl()


async def _authenticating_credential_reaches_the_farm(lab: SpLab) -> None:
    """NL-1 with a credential that would authenticate: it cannot be saved beside a vhost check,
    but a group move can make one reach the farm (never refused: the move answers
    `vhost_credential_not_sent`, network lead option b). The farm then inherits it."""
    fid = lab.farm["id"]
    r = await lab.admin.put(
        f"/api/devices/{fid}/node-credentials/http_api", json={"credentials": None}
    )
    assert r.status_code == 200, r.text  # inherit (the site's trust of the mock's CA stays)
    g = await lab.api(
        "POST", "/api/groups", want=201, json={"name": "SharePoint farms (API account)"}
    )
    await lab.api("PUT", f"/api/groups/{g['id']}/node-credentials/http_api", json={"credentials": {
        "auth": "basic", "username": "mon", "password": AUTH_PW, "ca_pem": lab.mock.ca_pem}})  # fmt: skip
    moved = await lab.api("PATCH", f"/api/devices/{fid}", json={"group_id": g["id"]})
    assert moved["warnings"] == [
        {"code": "vhost_credential_not_sent", "device_id": fid, "device": FARM.name}
    ], moved


async def _step4_web_apps(lab: SpLab) -> dict[str, Any]:
    from netmon.infra.kinds import http_get

    await _authenticating_credential_reaches_the_farm(lab)
    lab.mock.clear_log()
    before = lab.tds_count()
    # three passes: the first adds the per-member sensors (auto_add), the second gives them
    # values, the third confirms a new instance's problem (the S3 rule)
    for _ in range(3):
        assert await _farm_pass(lab) == 1
    # the farm's own reads (card, list, views) send no SQL either
    card = await lab.card()
    await lab.card("/api/infra/sharepoint")
    for v in ("content_dbs", "servers", "web_app_servers", "app_pools", "services"):
        await lab.api("GET", f"/api/bindings/{lab.farm['binding']}/views/{v}")
    assert lab.tds_count() == before, "the farm pass or the farm's reads reached the SQL instance"
    # the inherited credential was opened for the farm's job and never sent (NL-1 at send time)
    qs = json.dumps(lab.col.c.query_status(lab.farm["binding"]), default=str)
    assert http_get.CREDENTIAL_NOT_SENT in qs and AUTH_PW not in qs, qs
    # the requests: each web application through the load balancer and on each member, with the
    # vhost as SNI and Host, at the device's own address
    reqs = lab.mock.requests()
    addr = {lab.mock.address(n): n for n in ["lb", *SERVERS]}
    seen = {(addr[e["address"]], e["host"]) for e in reqs}
    for w in FARM.web_apps:
        if w.scheme == "https" and w.cert in ("wrong_name", "self_signed"):
            assert not [e for e in reqs if e["host"] == w.host], (
                w.id
            )  # never a GET over a refused certificate
            continue
        assert {(x, w.host) for x in ["lb", *SERVERS]} <= seen, (w.id, seen)
    assert all(e["sni"] == e["host"] for e in reqs if e["scheme"] == "https")
    sens = await sensors(lab.rt, lab.farm["id"])
    st = {k: (v.status, dict(v.ch or {})) for k, v in sens.items()}
    for w in FARM.web_apps:
        status, ch = st[f"Web application {w.host}"]
        if w.cert in ("wrong_name", "self_signed"):
            assert status == "down" and ch["tls_ok"] == 0 and ch["alive"] == 0, (w.id, status, ch)
        else:
            assert status == "up" and ch["alive"] == 1, (w.id, status, ch)
    # on each member: the set rows (item / member) and their sensors
    rows = await _set_rows(lab.rt, lab.farm["binding"], "web_app_servers")
    assert len(rows) == len(FARM.web_apps) * len(SERVERS), sorted(rows)
    bad = sorted(k for k, a in rows.items() if a.get("alive") == 0)
    want_bad = sorted(
        [f"intranet/{FAILING}", *(f"{w}/{n}" for w in ("portal", "legacy") for n in SERVERS)]
    )
    assert bad == want_bad, bad
    r503 = rows[f"intranet/{FAILING}"]
    # an allow-listed header's value is text in the row; its channel reads it as a number
    assert (r503["status_code"], str(r503["health_score"]), r503["tls_ok"]) == (503, "10", 1), r503
    assert sens[f"Web application intranet / {FAILING}"].ch["health_score"] == 10
    assert (
        rows["portal/QA-SPSE-01"]["tls_error"] == "name"
        and rows["legacy/QA-SPSE-01"]["tls_error"] == "chain"
    )
    assert st[f"Web application intranet / {FAILING}"][0] == "down"
    assert st["Web application intranet / QA-SPSE-01"][0] == "up"
    roll_status, roll = st["Web applications failing on a server"]
    assert roll["count"] == len(want_bad) and roll_status == "warning", (roll_status, roll)
    # the card
    card = await lab.card()
    wa = {w["id"]: w for w in card["web_apps"]}
    assert wa["intranet"]["status"] == "up" and wa["intranet"]["members_failing"] == [FAILING]
    assert wa["intranet"]["tls_ok"] is True and wa["intranet"]["health_score"] == 0
    assert wa["portal"]["status"] == "down" and wa["portal"]["tls_ok"] is False
    assert sorted(wa["legacy"]["members_failing"]) == SERVERS
    assert card["problems"]["web_apps_down"] == 2 and card["problems"][
        "member_checks_failing"
    ] == len(want_bad)
    assert card["member_checks_capped"] is None
    lab.nl()
    return card


async def _step5_certificates(lab: SpLab) -> None:
    sens = await sensors(lab.rt, lab.farm["id"])
    ch = {w.id: (sens[f"Certificate {w.host}"].status, dict(sens[f"Certificate {w.host}"].ch or {}))
          for w in FARM.web_apps if w.scheme == "https"}  # fmt: skip
    assert "Certificate teams.example.test" not in sens  # an http item: no certificate check
    assert (
        ch["intranet"][0] == "up"
        and ch["intranet"][1]["days_left"] > 300
        and ch["intranet"][1]["chain_ok"] == 1
    )
    assert ch["my"][0] == "down" and ch["my"][1]["days_left"] <= 10  # below 14 days: red (item 32)
    assert (
        ch["portal"][0] == "down"
        and ch["portal"][1]["name_ok"] == 0
        and ch["portal"][1]["chain_ok"] == 1
    )
    assert ch["legacy"][0] == "down" and ch["legacy"][1]["chain_ok"] == 0
    card = await lab.card()
    wa = {w["id"]: w for w in card["web_apps"]}
    assert wa["my"]["cert_days_left"] <= 10 and wa["intranet"]["cert_days_left"] > 300
    # expiring: `my` only (days left within the setting); portal / legacy (wrong name /
    # untrusted, a year left) are invalid, not expiring (DEFECT_S7_CERTS_EXPIRING fixed)
    assert card["problems"]["certs_expiring"] == 1
    assert card["problems"]["certs_invalid"] == 2
    lab.nl()


async def _step6_content_dbs(lab: SpLab, viewer: httpx.AsyncClient) -> None:
    before = lab.tds_count()
    doc = sharepoint_tds("se")
    url = f"/api/bindings/{lab.farm['binding']}/views/content_dbs"
    for client in (lab.admin, viewer):
        r = await client.get(url, params={"limit": 100})
        assert r.status_code == 200, r.text
        lab.answers.append(r.text)
        p = r.json()
        assert p["hidden_rows"] == 0 and p["feature_off"] is None, p
        labels = [row["cells"]["label"] for row in p["rows"]]
        assert sorted(labels) == sorted(doc["content_dbs"]), labels
        assert {row["cells"]["device"] for row in p["rows"]} == {FARM.sql_instance}
        sizes = [row["cells"]["attr.size_mb"] for row in p["rows"]]
        assert sizes == sorted(sizes, reverse=True)  # largest first
        status = {row["cells"]["label"]: row["cell_status"]["attr.size_mb"] for row in p["rows"]}
        assert status["WSS_Content_Legacy"] == "warning"  # 230 GB > 200 GB (owner item 34)
        assert {k for k, v in status.items() if v != "up"} == {"WSS_Content_Legacy"}, status
    servers = await lab.api("GET", f"/api/bindings/{lab.farm['binding']}/views/servers")
    assert sorted(row["cells"]["device"] for row in servers["rows"]) == SERVERS
    assert {row["cells"]["attr.version"] for row in servers["rows"]} == {BUILD}
    card = await lab.card()
    assert card["sql_instances"] == [
        {"binding_id": lab.sql["binding"], "label": FARM.sql_instance, "missing": False}
    ]
    cd = card["content_dbs"]
    assert (cd["count"], cd["hidden"], cd["over_warning"], cd["over_down"]) == (
        len(doc["content_dbs"]),
        0,
        1,
        0,
    ), cd
    assert cd["largest"]["name"] == "WSS_Content_Legacy"
    assert lab.tds_count() == before  # read from the stored rows: no SQL
    lab.nl()


async def _step7_notices(lab: SpLab) -> None:
    url = f"/api/infra/sharepoint/{lab.farm['binding']}"
    base_events = await _infra_sync_events(lab.rt)
    # (a) QA-SPSE-03 now reports another farm id → `removed`, the membership kept
    moved = SERVERS[2]
    key = F.CONFIGDB_KEY
    lab.sims[moved].set_registry(
        key,
        {
            "subkeys": [],
            "values": {"Id": {"type": "string", "value": "{" + OTHER_FARM_ID.upper() + "}"}},
        },
    )
    # (b) QA-SPSE-01 is removed from the members by hand: it still reports this farm → `new`
    gone = SERVERS[0]
    r = await lab.admin.delete(f"{url}/members/{lab.servers[gone]['id']}")
    assert r.status_code == 204, r.text
    await lab.col.cycle(1)
    card = await lab.card()
    notes = {(n["server"], n["change"]) for n in card["member_notices"]}
    assert notes == {(moved, "removed"), (gone, "new")}, card["member_notices"]
    mem = {m["name"]: m for m in card["members"]}
    assert (
        set(mem) == set(SERVERS[1:])
        and mem[moved]["removed"] is True
        and mem[SERVERS[1]]["removed"] is False
    )
    events = (await _infra_sync_events(lab.rt))[len(base_events) :]
    assert len(events) == 2, events
    assert any(moved in e and "no longer in farm" in e for e in events), events
    assert any(gone in e and "New SharePoint server" in e for e in events), events
    # announced once: the next collections add no event and keep the notices
    await lab.col.cycle(1)
    assert (await _infra_sync_events(lab.rt))[len(base_events) :] == events
    card = await lab.card()
    assert {(n["server"], n["change"]) for n in card["member_notices"]} == notes
    # the preview offers the server again (stored rows only), a confirm links it, its notice ends
    prev = await lab.api("GET", f"{url}/members/preview")
    assert {i["name"]: i["action"] for i in prev["items"]}.get(gone) == "link", prev
    await lab.api(
        "POST",
        f"{url}/members",
        json={"items": [{"server": gone, "action": "link", "device_id": lab.servers[gone]["id"]}]},
    )
    await lab.col.cycle(1)
    card = await lab.card()
    assert {(n["server"], n["change"]) for n in card["member_notices"]} == {(moved, "removed")}
    lab.nl()


@requires_db
async def test_sharepoint_farm_end_to_end(
    sp: SpLab,
    viewer: httpx.AsyncClient,
    guard: SecretGuard,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    await _step1_servers(sp)
    await _step2_farm(sp)
    await _step3_members(sp)
    await _step4_web_apps(sp)
    await _step5_certificates(sp)
    await _step6_content_dbs(sp, viewer)
    await _step7_notices(sp)
    # NL-3 over the whole flow: answers, events, audit, sensors, collection states, log records
    await assert_no_secret(sp.rt, guard, *sp.secrets)
    stored = await q(sp.rt, "SELECT message AS t FROM events UNION ALL SELECT CAST(changes AS text) FROM audit_log "
                            "UNION ALL SELECT coalesce(status_message, '') FROM sensors "
                            "UNION ALL SELECT coalesce(error, '') FROM infra_collection_state "
                            "UNION ALL SELECT CAST(attributes AS text) FROM infra_instances")  # fmt: skip
    blob = "\n".join([*sp.answers, *guard.lines, *(str(r.t) for r in stored), caplog.text])
    for s in (*sp.secrets, *NEVER):
        assert s not in blob, s
    audit = await sp.api("GET", "/api/audit", params={"page_size": 100})
    acts = {a["action"] for a in audit["items"]}
    assert {"infra_sharepoint.members", "infra_sharepoint.member_remove"} <= acts, acts


# ------------------------------------------------------------------ defects found by the flow
@requires_db
async def test_certs_expiring_counts_expiring_certificates_only(
    rt: Runtime, admin: httpx.AsyncClient
) -> None:
    """Seen in step 5 of the flow (3 counted: my, portal, legacy; documented 1: my). Reproduced
    on stored sensors: a farm with two certificate sensors, one red for its name only (364 days
    left), one yellow for 20 days left → one certificate is expiring."""
    from tests.test_infra_sharepoint_api import _sensor
    from tests.test_infra_sharepoint_farm import F1, _bound_farm

    rt.features.values["infra_applications"] = True
    try:
        farm, bid = await _bound_farm(rt, admin, "cx1", F1)
        await _sensor(rt, farm["id"], bid, "cert__portal", "down",
                      {"days_left": 364, "chain_ok": 1, "name_ok": 0})  # fmt: skip
        await _sensor(rt, farm["id"], bid, "cert__my", "warning",
                      {"days_left": 20, "chain_ok": 1, "name_ok": 1})  # fmt: skip
        r = await h1.get(rt, f"/api/infra/sharepoint/{bid}")
        assert r.status_code == 200, r.text
        assert r.json()["problems"]["certs_expiring"] == 1
        assert r.json()["problems"]["certs_invalid"] == 1  # the wrong name: never dropped
    finally:
        rt.features.values.pop("infra_applications", None)
