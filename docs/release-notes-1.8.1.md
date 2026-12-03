# NetworkMonitor 1.8.1 — release notes

Security changes of this release: [release-notes-1.8.1-security.md](release-notes-1.8.1-security.md).

## [next]

Changes on the network line after 1.8.1 (not released yet).

### No event-log flood after a restart

After a restart that followed a few minutes of downtime, every sensor that was up wrote two status changes into
the event log (*up → unknown* at the start, *unknown → up* at its first check), a few hundred rows per restart on
a typical installation. A restart now writes no status change for a sensor whose state did not change. A sensor
that really changed while the server was down (for example, now down) is recorded as before. A sensor the poller
cannot reach for three of its intervals after the start still shows *unknown*.

### Caches right after the host started

Four in-memory caches (OIDC discovery / signing keys, the last good Active Directory server, the flow
exporter direction flags, the AI correlation graph) marked "never filled" with a timestamp of 0 on a clock that
starts at boot. Each was also guarded by a second check, so no wrong behaviour was observed, but a cache could have
looked fresh on a host that had been up for less than the cache lifetime. They now use a marker that is always
older than any lifetime.

### Deleting a device while it is being checked

Deleting a device or a group at the moment one of its sensors changed status could fail with a database deadlock
(the delete answered with an error, or the check result was lost). The check now takes its database locks in the
same order as the delete, so both complete.

### Large devices: SNMP table limits are settings now

Three limits on how many rows of an SNMP table are read were fixed numbers. Past them, data of very large devices
(chassis or stacks with thousands of interfaces, or devices with very many neighbours) was left out without any
notice. They are now settings with the same values as before (settings API; the settings page field follows; keys
`snmp_template_table_max_rows` 1000, `snmp_topology_max_rows` 5000, `snmp_port_table_max_rows` 5000), and whenever a
device has more rows than a limit, the event log says so once (which device, which table, which setting to raise).
Applying a template also reports such tables in its result. Nothing changes for devices below the limits.

### Topology map: opening the map no longer saves its layout

Opening or viewing the topology map (also zooming, panning, a click and a reload) no longer saves the arrangement
(`PUT /api/topology/layout`). Devices that have no saved position are still placed automatically, but only on the
screen. The arrangement is saved only when an administrator changes it: dragging a device (which saves the picture it
was dragged in, including the positions placed automatically), *Save layout*, *Arrange automatically* or *Reset*.
Before, every administrator who opened a map with a new or unplaced device saved positions for everyone.

### The report button never covers a page's buttons

At the very bottom of a page the floating report button could sit on top of a button at the end of the last row,
for example *Save* on a Settings tab. Every page now ends with free space at least as tall as the button's corner
(also on phones, with the device's safe-area inset, in Hebrew and English), so the last buttons stay visible and
clickable when the page is scrolled to its end.

## Open screens during a large outage

When a device with many dependent sensors went down, every open screen could be disconnected for a few seconds at
that very moment (it showed *Offline*, reconnected and reloaded; the event log stayed out of date until the page
was reloaded). This happened when more than about 500 sensors changed state at once. In 1.8.1 a screen holds
through about 5 000 sensors changing at once. A later release replaces the fixed limit with a setting and keeps
the screen connected at any size.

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
