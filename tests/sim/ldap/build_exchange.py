#!/usr/bin/env python3
"""[infra-S6] S6-Q0 — writes tests/sim/ldap/exchange.yaml: the fake AD with the configuration-NC objects of the
synthetic Exchange organisation (tests/sim/psrp/org.py; architecture § IT.11.8 / IT.11.15).

    python3 tests/sim/ldap/build_exchange.py            # (re)write exchange.yaml
    python3 tests/sim/ldap/build_exchange.py --check    # exit 1 when the committed file differs

SYNTHETIC: every class and attribute below is the team's recollection of the Exchange schema, **unverified** per
version (the DAG class `msExchMDBAvailabilityGroup` is the one verified name). No password is written: the test
passes one per run (`load_directory` dict `default_password`, or `fake_ad.py --password-stdin`).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "psrp"))
import org as O  # noqa: E402

OUT = HERE / "exchange.yaml"
CONFIG = "CN=Configuration"
ORG_REL = f"CN={O.ORG},CN=Microsoft Exchange,CN=Services,{CONFIG}"
AG_REL = f"CN=Exchange Administrative Group (FYDIBOHF23SPDLT),CN=Administrative Groups,{ORG_REL}"
SERVERS_REL = f"CN=Servers,{AG_REL}"
DBS_REL = f"CN=Databases,{AG_REL}"
DAGS_REL = f"CN=Database Availability Groups,{ORG_REL}"
# the Windows Server each version's servers run on (synthetic choice within the supported pairs)
OS = {"se": ("Windows Server 2025 Standard", "10.0 (26100)"), "2019": ("Windows Server 2022 Standard", "10.0 (20348)"),
      "2016": ("Windows Server 2016 Standard", "10.0 (14393)")}  # fmt: skip


def dn(rel: str) -> str:
    return f"{rel},{O.BASE_DN}"


def server_rel(name: str) -> str:
    return f"CN={name},{SERVERS_REL}"


def dag_rel(name: str) -> str:
    return f"CN={name},{DAGS_REL}"


def master_rel(name: str) -> str:
    return dag_rel(name) if any(d.name == name for d in O.ORGANISATION.dags) else server_rel(name)


def objects() -> list[dict]:
    out: list[dict] = [
        {"dn": f"CN=Microsoft Exchange,CN=Services,{CONFIG}",
         "attrs": {"objectClass": ["top", "container", "msExchConfigurationContainer"], "name": "Microsoft Exchange"}},
        {"dn": ORG_REL, "attrs": {"objectClass": ["top", "container", "msExchOrganizationContainer"], "name": O.ORG,
                                  "objectGUID": {"guid": O.guid(O.ORG)}}},
        {"dn": f"CN=Administrative Groups,{ORG_REL}",
         "attrs": {"objectClass": ["top", "msExchAdminGroupContainer"], "name": "Administrative Groups"}},
        {"dn": AG_REL, "attrs": {"objectClass": ["top", "msExchAdminGroup"],
                                 "name": "Exchange Administrative Group (FYDIBOHF23SPDLT)"}},
        {"dn": SERVERS_REL, "attrs": {"objectClass": ["top", "msExchServersContainer"], "name": "Servers"}},
        {"dn": DBS_REL, "attrs": {"objectClass": ["top", "msExchMDBContainer"], "name": "Databases"}},
        {"dn": DAGS_REL, "attrs": {"objectClass": ["top", "msExchMDBAvailabilityGroupContainer"],
                                   "name": "Database Availability Groups"}},
    ]  # fmt: skip
    for s in O.ORGANISATION.servers:
        attrs: dict = {
            "objectClass": ["top", "server", "msExchExchangeServer"],
            "cn": s.name,
            "name": s.name,
            "networkAddress": [f"ncacn_vns_spp:{s.name}", f"netbios:{s.name}", f"ncacn_np:{s.name}",
                               f"ncacn_spx:{s.name}", f"ncacn_ip_tcp:{s.fqdn}", f"ncalrpc:{s.name}"],
            "serialNumber": O.serial_number(s.version),
            "msExchCurrentServerRoles": s.role_bits,
            "objectGUID": {"guid": O.guid(s.name)},
            "msExchProductID": f"{O.LEAK_MARKER}-00000",
        }  # fmt: skip
        if s.dag:
            attrs["msExchMDBAvailabilityGroupLink"] = dn(dag_rel(s.dag))
        out.append({"dn": server_rel(s.name), "attrs": attrs})
    for g in O.ORGANISATION.dags:
        attrs = {
            "objectClass": ["top", "msExchMDBAvailabilityGroup"],
            "cn": g.name,
            "name": g.name,
            "objectGUID": {"guid": O.guid(g.name)},
            "msExchFileShareWitness": f"\\\\{g.witness}\\{g.name}.{O.DOMAIN}",
        }
        if g.ipv4:
            attrs["msExchMDBAvailabilityGroupIPv4Addresses"] = list(g.ipv4)
        out.append({"dn": dag_rel(g.name), "attrs": attrs})
    for d in O.ORGANISATION.databases:
        db_rel = f"CN={d.name},{DBS_REL}"
        out.append({"dn": db_rel, "attrs": {
            "objectClass": ["top", "msExchMDB", "msExchPrivateMDB"],
            "cn": d.name,
            "name": d.name,
            "msExchOwningServer": dn(server_rel(d.preferred)),
            "msExchMasterServerOrAvailabilityGroup": dn(master_rel(d.master)),
            "objectGUID": {"guid": O.guid(d.name)},
            "msExchEDBFile": f"D:\\{O.LEAK_MARKER}\\{d.name}\\{d.name}.edb",
        }})  # fmt: skip
        for c in d.copies:
            out.append({"dn": f"CN={c.server},{db_rel}", "attrs": {
                "objectClass": ["top", "msExchMDBCopy"],
                "cn": c.server,
                "name": c.server,
                "msExchHostServerLink": dn(server_rel(c.server)),
                "msExchActivationPreference": c.preference,
                "objectGUID": {"guid": O.guid(f"{d.name}\\{c.server}")},
            }})  # fmt: skip
    return out


def document() -> dict:
    return {
        "domain": O.DOMAIN,
        "netbios_domain": O.NETBIOS,
        "base_dn": O.BASE_DN,
        "users_ou": "OU=Users,OU=Example",
        "groups_ou": "OU=Groups",
        "groups": [{"name": "Domain Users"}],
        "users": [{"sam": "svc-exread", "cn": "svc-exread", "ou": "OU=Service Accounts,OU=Example",
                   "upn": f"svc-exread@{O.DOMAIN}", "display_name": "NetworkMonitor read-only (Exchange LDAP)",
                   "groups": ["Domain Users"]}],  # fmt: skip
        "computers": [{"name": s.name.lower(), "ou": "OU=Exchange Servers,OU=Servers,OU=Example",
                       "os": OS[s.version][0], "os_version": OS[s.version][1]}
                      for s in O.ORGANISATION.servers],  # fmt: skip
        "objects": objects(),
    }


HEADER = """\
# [infra-S6] S6-Q0 fake AD with the configuration-NC objects of the synthetic Exchange organisation
# (architecture § IT.11.8 / IT.11.15). GENERATED by tests/sim/ldap/build_exchange.py from tests/sim/psrp/org.py
# (the same organisation as the PSRP stub's CLIXML and the WS-Man sim's Exchange overlay) -- do not edit by hand.
# SYNTHETIC: invented names, example.test only, one TEST-NET-1 address; every class / attribute is unverified per
# version except msExchMDBAvailabilityGroup. No password here: the test passes one per run.
#
# Organisation QA-ExOrg: QA-EXSE-01/02 (SE, DAG QA-DAG-SE with an administrative access point), QA-EX19-01/02
# (2019, DAG QA-DAG-19, IP-less), QA-EX16-01 (2016, no DAG); databases DB-SE-01/02, DB19-01/02, DB16-01 with their
# msExchMDBCopy children (activation preference). DB-SE-02 prefers QA-EXSE-02 (in maintenance).
"""


def render() -> str:
    return HEADER + yaml.safe_dump(document(), sort_keys=False, allow_unicode=True, width=200)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    text = render()
    if a.check:
        if not OUT.is_file() or OUT.read_text(encoding="utf-8") != text:
            print("stale: tests/sim/ldap/exchange.yaml", file=sys.stderr)
            return 1
        return 0
    OUT.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
