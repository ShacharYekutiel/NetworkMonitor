# NetworkMonitor 1.8.1 — release notes

Security changes of this release: [release-notes-1.8.1-security.md](release-notes-1.8.1-security.md).

## Fixes added before the release

### No event-log flood after a restart

After a restart that followed a few minutes of downtime, every sensor that was up wrote two status changes into
the event log (*up → unknown* at the start, *unknown → up* at its first check), a few hundred rows per restart on
a typical installation. A restart now writes no status change for a sensor whose state did not change. A sensor
that really changed while the server was down (for example, now down) is recorded as before. A sensor the poller
cannot reach for three of its intervals after the start still shows *unknown*.

### Deleting a device while it is being checked

Deleting a device or a group at the moment one of its sensors changed status could fail with a database deadlock
(the delete answered with an error, or the check result was lost). The check now takes its database locks in the
same order as the delete, so both complete. The same applies when the alert engine is sending or recording a
notification for the device, and when a problem is acknowledged at that moment (incident, sensor or chat button).

### Deleting a group on a restored database

Deleting a group that held devices with sensors failed with an internal error (nothing was deleted) on a database
that had been restored from a backup (`pg_restore`, the documented restore procedure): a restore recreates the
database's foreign keys in a different order, and the cascade then checked an event against a sensor it had just
deleted. This existed before 1.8.1. The group's devices are now deleted first, in a step of their own, so the delete
works whatever order the database has. Workaround on earlier versions: delete the group's devices, then the group.

### Outgoing HTTPS connections

Requests that go through the outbound address filter (webhooks, HTTP sensors, integrations) no longer reuse one
TLS connection for a different server name on the same address, keep a server name the caller set, and report a
certificate error on one address instead of hiding it behind a later address's refusal. The shared client TLS
context sets TLS 1.2 as an explicit minimum.

### Screens

*Start scan* in a new discovery scan waits until its target group is chosen; closing a context menu no longer pulls
the focus back into it; a preference changed just before leaving a screen is still saved.
An open device or group form keeps the changes you typed when the device's status or data updates in the
background (before, they were replaced by the saved values and *Save* did not send them). The SSO, Active Directory
and assistant settings, SIEM *Test*, connection profile *Test*, template apply, the home map, syslog cleanup,
topology suggestions and reports send exactly what the screen shows.

### Installation: a dependency upper bound

`opentelemetry-api` 1.46 changed a function that FastAPI 0.165 calls, so every request failed on a fresh install.
The package is limited to versions below 1.46 until FastAPI follows.

## Open screens during a large outage

When a device with many dependent sensors went down, every open screen could be disconnected for a few seconds at
that very moment (it showed *Offline*, reconnected and reloaded; the event log stayed out of date until the page
was reloaded). This happened when more than about 500 sensors changed state at once. In 1.8.1 a screen holds
through about 5 000 sensors changing at once. A later release replaces the fixed limit with a setting and keeps
the screen connected at any size.

## Known issue: Escape in the tree's context menu

After a right-click on an item in the tree, Escape may not close the context menu: in some browsers (seen on
Chrome 158 on Windows 10) the focus stays on the tree item instead of moving into the menu, and Escape reaches the
item. Workaround: click anywhere outside the menu, or move the mouse over the menu (the focus moves into it) and
then press Escape. This existed in 1.8.0 too. It is fixed in 1.9.0: while the menu is open it closes on Escape
wherever the focus is.

## Mellanox / NVIDIA Ethernet switches (device templates)

Three new device templates cover the operating systems that run on Mellanox / NVIDIA Spectrum switches. The
system picks the right one by itself when it identifies the switch, so you do not need to know which one you have:

| Template | Operating system | How it is recognised |
|---|---|---|
| **Mellanox / NVIDIA Onyx (MLNX-OS)** | Onyx and MLNX-OS, every model (SN2000-SN4000, SX1000 and others). InfiniBand switches with MLNX-OS are recognised too: their system, temperature, fan, power and port data is read the same way; InfiniBand-specific state (subnet manager, link width) is not monitored. | sysObjectID in the Mellanox switch-model range (a model the template does not know still matches), or a Mellanox sysObjectID whose sysDescr names Onyx / MLNX-OS |
| **NVIDIA Cumulus Linux switch** | Cumulus Linux, any release, any switch model | the Cumulus sysObjectID, or a Cumulus marker in the sysDescr (kernel name) |
| **SONiC switch** | SONiC, community and vendor builds, any platform | the sysDescr ("SONiC Software Version: …") |

What they monitor: ping, system (uptime), CPU, memory, disk (Onyx, Cumulus), temperatures (warning 70 °C, down
85 °C), fan and power sensor status, power supply and fan state (Onyx), and the switch ports through the same
interface sensors as the other switch templates. Only standard MIBs are read; anything a switch does not answer is
skipped when the template is applied, nothing fails.

These switches are classed as **switches** when they are identified (also Cumulus and SONiC switches that report a
generic Linux identity), so the port inventory, important ports and the important-port sensors work automatically.

Config backup: read-only drivers for all three. Nothing on the switch is changed.

- **Onyx**: `enable`, a session-only paging command, `show running-config`.
- **SONiC**: `show runningconfiguration all` (the configuration database as JSON).
- **Cumulus Linux**: `nv config show` (the NVUE configuration as YAML; this exact command only).

In the SONiC and Cumulus outputs, SNMP community names (and on Cumulus the SNMPv3 keys) are written as names of
entries rather than as values. The backup recognises these places and removes them like every other secret; where
the output has a shape it cannot follow, it removes more rather than less and the backup status says so.

**Not yet verified on real equipment.** The templates and drivers were written from vendor documentation without a
switch to test on, and they are marked *unverified* in the product. If you back up one of these switches, check a
stored version once (Configuration backups, admin) and tell us if anything secret is still visible. On Cumulus Linux, LLDP neighbours (topology)
need the switch's LLDP SNMP subagent to be enabled.

### Help us verify them

If you have one of these switches, an SNMP walk of it lets us check and complete the template. Run from any Linux
machine with the Net-SNMP tools (replace `COMMUNITY` and `SWITCH`):

```sh
for oid in 1.3.6.1.2.1.1 1.3.6.1.2.1.2 1.3.6.1.2.1.31 1.3.6.1.2.1.25 1.3.6.1.2.1.47 1.3.6.1.2.1.99 \
           1.3.6.1.2.1.131 1.0.8802.1.1.2 1.3.6.1.4.1.33049 1.3.6.1.4.1.40310 1.3.6.1.4.1.2021; do
  snmpwalk -v2c -c COMMUNITY -On -Cc SWITCH "$oid"
done > switch-walk.txt 2>&1
```

(SNMPv3: replace `-v2c -c COMMUNITY` with `-v3 -l authPriv -u USER -a SHA -A AUTHPASS -x AES -X PRIVPASS`.) Also
note the switch model, the OS version (`show version`) and what the product showed under **Re-identify**.

**Before sending:** check the file and remove anything secret — community strings, user names and passwords if any
appear, and host names or addresses you do not want to share. **Do not post the walk publicly** (forum, public
issue): send it privately to the maintainers.
