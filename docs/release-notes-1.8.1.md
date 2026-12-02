# NetworkMonitor 1.8.1 — release notes

Security changes of this release: [release-notes-1.8.1-security.md](release-notes-1.8.1-security.md).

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

**Known limitation:** device identification does not yet class these switches as switches (most report a Linux
identity, so the device type shows *server* or *unknown*; the suggested template is still the right one). For important ports, the port pages and the important-port sensors,
set **Port inventory** to **On** in the device settings of each such switch.

Config backup: read-only drivers for **Onyx** (`enable`, a session-only paging command, `show running-config`) and
**SONiC** (`show runningconfiguration all`). Nothing on the switch is changed. Cumulus Linux has no backup driver
yet. In SONiC backups, SNMP community names are not masked (they are keys of the JSON configuration).

**Not yet verified on real equipment.** The templates and drivers were written from vendor documentation without a
switch to test on, and they are marked *unverified* in the product. On Cumulus Linux, LLDP neighbours (topology)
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
