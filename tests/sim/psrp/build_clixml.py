#!/usr/bin/env python3
"""[infra-S6] S6-Q5 — writes the PSRP stub's canned CLIXML (tests/sim/psrp/README.md "Fixtures").

    python3 tests/sim/psrp/build_clixml.py            # (re)write fixtures/
    python3 tests/sim/psrp/build_clixml.py --check    # exit 1 when a committed file differs

`fixtures/<version>/<Cmdlet>.xml` (versions `se`, `2019`): one `<Objs>` document per allow-listed cmdlet holding
**every** object of the organisation (`org.py`); the stub filters them by the typed parameter (`-Server`,
`-Identity`) or by its own server name. `fixtures/get-command/<profile>.xml`: the `Get-Command` answers of the
RBAC profiles `exact`, `excess`, `partial` (the profile `missing` has no `Get-Command`).

Each top-level `<Obj>` is self-contained (its own `<TN>`, no `<TNRef>` / `<Ref>` to another object), because the
stub sends each one as its own PSRP `PipelineOutput` message. Type names are the live ones (the client adds
`Deserialized.`). **SYNTHETIC**, unverified per version; the only per-version difference is the shape of
`ByteQuantifiedSize` values (`DatabaseSize`, `AvailableNewMailboxSpace`): SE → an object with `<ToString>` only,
2019 → a plain `<S>` string, so a client must read both. Properties outside the contract's kept list are present on
purpose (the client must drop them) and carry `org.LEAK_MARKER` where a leak would matter (certificate key
material, queue `LastError`, file paths, command definitions).
"""

from __future__ import annotations

import argparse
import base64
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import org as O  # noqa: E402

FIXTURES = HERE / "fixtures"
VERSIONS = ("se", "2019")
NS_PS = "http://schemas.microsoft.com/powershell/2004/04"
GB = 1024**3

# The allow-list of the contract (architecture § IT.11.6), copied here on purpose: the stub must not import the
# product's catalog (a test compares the two).
ALLOWED = (
    "Get-MailboxDatabaseCopyStatus",
    "Get-MailboxDatabase",
    "Get-DatabaseAvailabilityGroup",
    "Get-ExchangeServer",
    "Get-ServerComponentState",
    "Get-Queue",
    "Get-ExchangeCertificate",
)
PROXY = ("Get-Command", "Get-FormatData", "Get-Help", "Select-Object", "Measure-Object", "Out-Default",
         "Exit-PSSession")  # fmt: skip
EXCESS = ("Set-Mailbox", "New-MailboxExportRequest", "Remove-MailboxDatabase", "Set-ExchangeServer",
          "Add-RoleGroupMember")  # fmt: skip
PROFILES = {
    "exact": (*ALLOWED, *PROXY),
    "excess": (*ALLOWED, *PROXY, *EXCESS),
    "partial": tuple(c for c in (*ALLOWED, *PROXY) if c != "Get-ExchangeCertificate"),
}


def esc(v: object) -> str:
    return (
        str(v)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


class Obj:
    """One self-contained top-level CLIXML object (RefIds count from 0 inside it)."""

    def __init__(self) -> None:
        self.ref = 0
        self.tn = 0

    def _n(self, name: str | None) -> str:
        return f' N="{esc(name)}"' if name is not None else ""

    def obj(self, types: tuple[str, ...], to_string: str | None, props: list[str] | None = None,
            name: str | None = None, inner: str = "") -> str:  # fmt: skip
        ref, tn = self.ref, self.tn
        self.ref += 1
        self.tn += 1
        t = "".join(f"<T>{esc(x)}</T>" for x in types)
        ts = f"<ToString>{esc(to_string)}</ToString>" if to_string is not None else ""
        p = f"<Props>{''.join(props)}</Props>" if props else ""
        return f'<Obj{self._n(name)} RefId="{ref}"><TN RefId="{tn}">{t}</TN>{ts}{inner}{p}</Obj>'

    # primitives
    def s(self, n: str | None, v: str | None) -> str:
        return self.nil(n) if v is None else f"<S{self._n(n)}>{esc(v)}</S>"

    def b(self, n: str, v: bool) -> str:
        return f"<B{self._n(n)}>{'true' if v else 'false'}</B>"

    def i32(self, n: str | None, v: int) -> str:
        return f"<I32{self._n(n)}>{int(v)}</I32>"

    def i64(self, n: str | None, v: int) -> str:
        return f"<I64{self._n(n)}>{int(v)}</I64>"

    def dt(self, n: str, v: str | None) -> str:
        return self.nil(n) if v is None else f"<DT{self._n(n)}>{esc(v)}</DT>"

    def nil(self, n: str | None) -> str:
        return f"<Nil{self._n(n)} />"

    def ba(self, n: str, v: bytes) -> str:
        return f"<BA{self._n(n)}>{base64.b64encode(v).decode()}</BA>"

    # composites
    def enum(self, n: str, type_name: str, text: str, value: int) -> str:
        return self.obj((type_name, "System.Enum", "System.ValueType", "System.Object"), text,
                        name=n, inner=f"<I32>{int(value)}</I32>")  # fmt: skip

    def adid(self, n: str | None, name: str) -> str:
        return self.obj(
            ("Microsoft.Exchange.Data.Directory.ADObjectId", "System.Object"), name, name=n
        )

    def lst(self, n: str, type_name: str, items: list[str]) -> str:
        return self.obj(
            (type_name, "System.Object"), None, name=n, inner=f"<LST>{''.join(items)}</LST>"
        )

    def bqs(self, n: str, size: int, version: str) -> str:
        text = f"{size / GB:.1f} GB ({size:,} bytes)"
        if version == "2019":
            return self.s(n, text)
        return self.obj(("Microsoft.Exchange.Data.ByteQuantifiedSize", "System.ValueType", "System.Object"),
                        text, name=n)  # fmt: skip


MVP = (
    "Microsoft.Exchange.Data.MultiValuedProperty`1[[Microsoft.Exchange.Data.Directory.ADObjectId]]"
)
MVP_S = "Microsoft.Exchange.Data.MultiValuedProperty`1[[System.String]]"
CONF = "Microsoft.Exchange.Data.Directory.SystemConfiguration"
STATUS = {"Mounted": 1, "Healthy": 2, "Failed": 3, "Suspended": 4, "Ready": 0, "Retry": 2, "Active": 0,
          "Inactive": 1, "Valid": 0, "DateInvalid": 3}  # fmt: skip


def exchange_servers(version: str) -> list[str]:
    out = []
    for s in O.ORGANISATION.servers:
        o = Obj()
        out.append(o.obj((f"{CONF}.ExchangeServer", "Microsoft.Exchange.Data.Directory.ADObject", "System.Object"),
                         s.name, [
            o.s("Name", s.name), o.s("Fqdn", s.fqdn),
            o.obj(("Microsoft.Exchange.Data.ServerVersion", "System.Object"), O.admin_display_version(s.version),
                  name="AdminDisplayVersion"),
            o.enum("Edition", "Microsoft.Exchange.Data.ServerEditionType", s.edition, 2 if s.edition == "Standard" else 4),
            o.enum("ServerRole", "Microsoft.Exchange.Data.Directory.SystemConfiguration.ServerRole", s.roles, 2),
            o.adid("Site", O.SITE_ID),
            o.s("DistinguishedName", s.dn), o.s("ExchangeLegacyDN", f"/o={O.ORG}/ou=Exchange Administrative Group/cn={s.name}"),
            o.s("ProductID", f"{O.LEAK_MARKER}-00000-00000"), o.s("Guid", O.guid(s.name)),
        ]))  # fmt: skip
    return out


def mailbox_databases(version: str) -> list[str]:
    out = []
    for d in O.ORGANISATION.databases:
        o = Obj()
        mounted = O.ORGANISATION.server(d.mounted_on).fqdn if d.mounted_on else None
        prefs = [o.obj(("System.Collections.Generic.KeyValuePair`2[[ADObjectId],[System.Int32]]", "System.ValueType",
                        "System.Object"), f"[{c.server}, {c.preference}]",
                       [o.adid("Key", c.server), o.i32("Value", c.preference)])
                 for c in sorted(d.copies, key=lambda c: c.preference)]  # fmt: skip
        out.append(o.obj((f"{CONF}.MailboxDatabase", f"{CONF}.Database", "System.Object"), d.name, [
            o.s("Name", d.name), o.adid("Server", d.mounted_on or d.preferred),
            o.s("MountedOnServer", mounted), o.b("Mounted", d.mounted_on is not None),
            o.bqs("DatabaseSize", d.size_bytes, version), o.bqs("AvailableNewMailboxSpace", d.free_bytes, version),
            o.dt("LastFullBackup", d.last_full), o.dt("LastIncrementalBackup", d.last_incremental),
            o.adid("MasterServerOrAvailabilityGroup", d.master),
            o.lst("ActivationPreference", "Microsoft.Exchange.Data.MultiValuedProperty`1[[KeyValuePair]]", prefs),
            o.s("EdbFilePath", f"D:\\{O.LEAK_MARKER}\\{d.name}\\{d.name}.edb"),
            o.s("LogFolderPath", f"L:\\{O.LEAK_MARKER}\\{d.name}"), o.s("Guid", O.guid(d.name)),
        ]))  # fmt: skip
    return out


def dags(version: str) -> list[str]:
    out = []
    for g in O.ORGANISATION.dags:
        o = Obj()
        out.append(o.obj((f"{CONF}.DatabaseAvailabilityGroup", "System.Object"), g.name, [
            o.s("Name", g.name),
            o.lst("Servers", MVP, [o.adid(None, m) for m in g.members]),
            o.lst("OperationalServers", MVP, [o.adid(None, m) for m in g.members
                                              if not O.ORGANISATION.server(m).maintenance]),
            o.adid("PrimaryActiveManager", g.members[0]),
            o.s("WitnessServer", g.witness),
            o.enum("WitnessShareInUse", "Microsoft.Exchange.Data.WitnessShareUsage", "Primary", 1),
            o.lst("DatabaseAvailabilityGroupIpv4Addresses", MVP_S, [o.s(None, a) for a in g.ipv4]),
            o.s("WitnessDirectory", f"C:\\{O.LEAK_MARKER}\\{g.name}.witness"),
        ]))  # fmt: skip
    return out


def copy_status(version: str) -> list[str]:
    out = []
    for d in O.ORGANISATION.databases:
        for c in d.copies:
            o = Obj()
            out.append(o.obj(("Microsoft.Exchange.Management.SystemConfigurationTasks.DatabaseCopyStatusEntry",
                              "System.Object"), f"{d.name}\\{c.server}", [
                o.s("Name", f"{d.name}\\{c.server}"), o.s("DatabaseName", d.name), o.s("MailboxServer", c.server),
                o.enum("Status", "Microsoft.Exchange.Management.SystemConfigurationTasks.CopyStatus", c.status,
                       STATUS.get(c.status, 9)),
                o.enum("ContentIndexState", "Microsoft.Exchange.Management.SystemConfigurationTasks.ContentIndexStatusType",
                       c.content_index, 1),
                o.i64("CopyQueueLength", c.copy_queue), o.i64("ReplayQueueLength", c.replay_queue),
                o.dt("LastInspectedLogTime", "2026-12-03T14:00:00Z" if c.status != "Mounted" else None),
                o.i32("ActivationPreference", c.preference),
                o.s("ActiveDatabaseCopy", (d.mounted_on or "").lower()),
                o.s("ErrorMessage", None if c.copy_queue == 0 else f"{O.LEAK_MARKER} log copier lagging"),
                o.s("IncomingLogCopyingNetwork", f"QA-DAG-NET\\{O.LEAK_MARKER}"),
            ]))  # fmt: skip
    return out


def component_states(version: str) -> list[str]:
    out = []
    for s in O.ORGANISATION.servers:
        for comp, state in O.ORGANISATION.components[s.name]:
            o = Obj()
            out.append(o.obj(("Microsoft.Exchange.Data.Directory.Management.ServerComponentStatePresentationObject",
                              "System.Object"), f"{s.fqdn}\\{comp}", [
                o.s("Identity", s.fqdn), o.s("ServerFqdn", s.fqdn), o.s("Component", comp),
                o.enum("State", "Microsoft.Exchange.Data.ServiceState", state, STATUS[state]),
                o.lst("LocalStates", MVP_S, [o.s(None, f"Maintenance {O.LEAK_MARKER}")] if state == "Inactive" else []),
            ]))  # fmt: skip
    return out


def queues(version: str) -> list[str]:
    out = []
    for q in O.ORGANISATION.queues:
        o = Obj()
        qid = f"{q.server}\\{q.name}"
        out.append(o.obj(("Microsoft.Exchange.Data.QueueViewer.ExtensibleQueueInfo", "System.Object"), qid, [
            o.obj(("Microsoft.Exchange.Data.QueueViewer.QueueIdentity", "System.Object"), qid, name="Identity"),
            o.enum("DeliveryType", "Microsoft.Exchange.Data.DeliveryType", q.delivery_type, 0),
            o.enum("Status", "Microsoft.Exchange.Data.QueueViewer.QueueStatus", q.status, STATUS.get(q.status, 0)),
            o.i32("MessageCount", q.count), o.s("NextHopDomain", q.next_hop),
            o.s("LastError", q.last_error), o.s("NextHopConnector", O.guid(qid)),
        ]))  # fmt: skip
    return out


def certificates(version: str) -> list[str]:
    out = []
    for c in O.ORGANISATION.certs:
        o = Obj()
        out.append(o.obj(("Microsoft.Exchange.Management.SystemConfigurationTasks.ExchangeCertificate",
                          "System.Security.Cryptography.X509Certificates.X509Certificate2", "System.Object"),
                         f"[Subject]\n  {c.subject}", [
            o.s("Identity", f"{c.server}\\{c.thumbprint}"),
            o.s("Thumbprint", c.thumbprint), o.s("Subject", c.subject), o.s("Issuer", c.issuer),
            o.dt("NotBefore", c.not_before), o.dt("NotAfter", c.not_after),
            o.enum("Services", "Microsoft.Exchange.Management.Metabase.AllowedServices", c.services, 15),
            o.enum("Status", "Microsoft.Exchange.Security.Cryptography.X509Certificates.CertificateStatus", c.status,
                   STATUS.get(c.status, 0)),
            o.b("IsSelfSigned", c.self_signed),
            o.lst("CertificateDomains", MVP_S, [o.s(None, d) for d in c.domains]),
            o.b("HasPrivateKey", True), o.b("PrivateKeyExportable", True),
            o.s("PrivateKey", f"{O.LEAK_MARKER} RSA private key"),
            o.ba("RawData", f"{O.LEAK_MARKER} certificate DER".encode()),
            o.s("SerialNumber", O.thumbprint(c.subject)[:16]),
        ]))  # fmt: skip
    return out


def get_command(profile: str) -> list[str]:
    out = []
    for name in PROFILES[profile]:
        o = Obj()
        kind, value = ("Function", 2) if name in PROXY else ("Cmdlet", 8)
        out.append(o.obj((f"System.Management.Automation.{kind}Info", "System.Management.Automation.CommandInfo",
                          "System.Object"), name, [
            o.s("Name", name), o.enum("CommandType", "System.Management.Automation.CommandTypes", kind, value),
            o.s("Definition", f"{O.LEAK_MARKER} {name} [[-Identity] <string>]"),
            o.s("ModuleName", "tmp_qa_exorg"),
        ]))  # fmt: skip
    return out


BUILDERS = {
    "Get-ExchangeServer": exchange_servers,
    "Get-MailboxDatabase": mailbox_databases,
    "Get-DatabaseAvailabilityGroup": dags,
    "Get-MailboxDatabaseCopyStatus": copy_status,
    "Get-ServerComponentState": component_states,
    "Get-Queue": queues,
    "Get-ExchangeCertificate": certificates,
}


def document(objs: list[str], what: str) -> str:
    head = (f"<!-- SYNTHETIC CLIXML ({what}): tests/sim/psrp/build_clixml.py; not recorded from a server, "
            "unverified per version -->\n")  # fmt: skip
    return head + f'<Objs Version="1.1.0.1" xmlns="{NS_PS}">\n' + "\n".join(objs) + "\n</Objs>\n"


def render() -> dict[str, str]:
    files: dict[str, str] = {}
    for v in VERSIONS:
        for cmdlet, fn in BUILDERS.items():
            files[f"{v}/{cmdlet}.xml"] = document(fn(v), f"{cmdlet}, {v}")
    for p in PROFILES:
        files[f"get-command/{p}.xml"] = document(get_command(p), f"Get-Command, profile {p}")
    return files


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument(
        "--check",
        action="store_true",
        help="compare with the committed files; exit 1 on a difference",
    )
    a = ap.parse_args()
    files = render()
    bad = []
    for rel, text in files.items():
        p = FIXTURES / rel
        if a.check:
            if not p.is_file() or p.read_text(encoding="utf-8") != text:
                bad.append(rel)
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
    if bad:
        print("stale fixtures: " + ", ".join(bad), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
