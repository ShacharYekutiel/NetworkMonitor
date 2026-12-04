# Mellanox / NVIDIA switch templates: sources and certainty

Templates: `netmon/templates/library/mellanox/{mellanox_onyx,nvidia_cumulus,sonic}.yaml`.
Config backup drivers: `netmon/configbackup/drivers/{mellanox_onyx,sonic,nvidia_cumulus}.yaml` (1.8.1: SONiC and
Cumulus with the context-aware masking, see below).
Tests: `tests/test_mellanox_templates.py`.

**None of this was checked against a real switch.** There was no device and no SNMP walk. Every
SNMP walk in the tests is **synthetic**: built by hand from standard-MIB objects to exercise the
template mechanics. It is not a recording of a real switch.

Certainty classes:

- **(a) standard**: a standard MIB object whose definition is certain (IETF RFC / IEEE).
  Whether a given OS *implements* it is a separate question; the "support" column says that.
- **(b) cited**: vendor or project documentation fetched while writing this (2026-12-02), URL given.
- **(c) memory**: from recollection, not verified.

## OIDs read by the templates

| Object | OID | MIB class | Onyx support | Cumulus support | SONiC support |
|---|---|---|---|---|---|
| sysDescr / sysObjectID / sysUpTime (`snmp_system`) | 1.3.6.1.2.1.1 | (a) SNMPv2-MIB | (c) | (b) [C1], [C3] | (b) [S2] (RFC 1213) |
| hrProcessorLoad (`snmp_cpu`) | 1.3.6.1.2.1.25.3.3.1.2 | (a) HOST-RESOURCES-MIB | (c), probed | (b) [C1] listed; present in the walk [C3] | (c), probed |
| hrStorage RAM / '/' (`snmp_memory`, `snmp_disk`) | 1.3.6.1.2.1.25.2.3.1 | (a) HOST-RESOURCES-MIB | (c), probed | (b) [C1]; "Physical memory" and "/" in [C3] | (c), probed; no disk sensor (snmpd in a container) |
| entPhysicalName (labels) | 1.3.6.1.2.1.47.1.1.1.1.7 | (a) ENTITY-MIB | (b) [O2] (entity index scheme, sensor entities) | (b) [C1], [C2] (`entity_pp.py`) | (b) [S2] (RFC 2737) |
| entPhysicalClass (PSU 6 / fan 7 filter) | 1.3.6.1.2.1.47.1.1.1.1.5 | (a) ENTITY-MIB | as above | not used | not used |
| entPhySensorType / Scale / Precision / Value / OperStatus | 1.3.6.1.2.1.99.1.1.1.1-.5 | (a) ENTITY-SENSOR-MIB RFC 3433 | (c) inferred from [O2] (temperature/fan/power sensor entities in ENTITY-MIB) | (b) [C1], [C2] (`entity_sensor_pp.py`) | (b) [S2] |
| entStateOper | 1.3.6.1.2.1.131.1.1.1.3 | (a) ENTITY-STATE-MIB RFC 4268 (column number recalled, TC values unknown/disabled/enabled/testing) | (c) inferred: Onyx ships MELLANOX-ENTITY-STATE-MIB "extension to support state change traps" [O1] | not used | not used |
| IF-MIB ifTable / ifXTable (`snmp_interfaces`) | 1.3.6.1.2.1.2.2, 1.3.6.1.2.1.31.1.1 | (a) IF-MIB | (b) [O1] ("ifTables, ifXTable and mellanoxIfVPITable", enabled by default) | (b) [C1] (64-bit counters need `-y` removed, see [C1]) | (b) [S2] |
| LLDP-MIB (topology, read by the product for every device, not by the template) | 1.0.8802.1.1.2 | (a) | (c) | (b) [C1]: needs the lldpd SNMP subagent (`lldpd -x`) | (b) [S2] |

Thresholds: temperature warning 70 °C / down 85 °C (as `checkpoint_gaia`; switch ASICs and optics run
warmer than the 65 / 80 of `aruba_cx` / `cisco_ios`). (c) judgement, not a vendor value.

## Identification

| Rule | Class | Source |
|---|---|---|
| Onyx: sysObjectID under 1.3.6.1.4.1.33049.1.1.1 (switchXFamily: one arc per model, Ethernet SX1xxx / SN2xxx-SN4xxx and InfiniBand SX6xxx / SB7xxx / CS75xx / QM8700 ...) | (b) | [O3] MELLANOX-PRODUCTS-MIB, [L1] LibreNMS detects `.1.3.6.1.4.1.33049.1.1.1.` |
| Onyx: UFM (33049.1.1.2) and NEO (33049.1.1.3) are appliances, not switches: not matched | (b) | [O3] |
| Onyx: any 33049 sysObjectID + sysDescr `Onyx` / `MLNX-OS` / `,SWv<n>` | (b) for `,SWv` [L2]; the words (c) | [L2] LibreNMS `sysDescr_regex` `[, ](\S+),SWv(SX)?(.*)` |
| Cumulus: sysObjectID 1.3.6.1.4.1.40310 (default `snmpd.conf`) | (b) | [C2] |
| Cumulus: sysDescr `SMP Cumulus`, kernel `-cl-<n>-amd64`, `+cl<x.y>` | (b) sample [C3]; the 5.x form (c) | [C3] real walk: sysObjectID **8072.3.2.10**, sysDescr `Linux mlnx-sw-1 4.19.0-cl-1-amd64 #1 SMP Cumulus 4.19.94-1+cl4.2.1u1 (2020-08-28) x86_64` |
| SONiC: sysDescr `SONiC Software Version: SONiC.<build> - HwSku: ...` | (b) sample | [S3] `SONiC Software Version: SONiC.202012.29-08bf372b - HwSku: ACS-MSN2700 - Distribution: Debian 10.8 - Kernel: 4.19.0-12-2-amd64` |
| SONiC sysObjectID (probably Net-SNMP 8072.3.2.10) | (c), not used for matching | — |

InfiniBand switches with MLNX-OS: matched by the Onyx template on purpose (same OS, same agent,
same product arc; VPI models cannot be told apart by sysObjectID). Only standard MIBs are read, so
system, environment and IF-MIB ports work the same way; InfiniBand state (subnet manager, link
width / speed) is not monitored.

## Config backup drivers

| Item | Class | Source |
|---|---|---|
| Onyx prompt `host [standalone: master] #` / `>` | (b) | [X1] Oxidized `mlnxos` model prompt `^\r?\S* \[\S+: (master\|standby)\] [#>] $`; plain `switch >` / `switch #` in [O4] |
| Onyx `enable` (standard -> enable mode, no configuration) | (b) | [O4] CLI modes |
| Onyx `no cli session paging enable` ("Configures CLI options for this session only") | (b) | [O5], [X1], [X2] netmiko `disable_paging` |
| Onyx `show running-config` in enable mode | (b) | [X1] (Oxidized runs it after `enable`). The Onyx manual lists its mode as "config" [O6]; if a release refuses it in enable mode the backup fails with a command error, nothing else happens |
| Onyx `## Generated at <time>` header ignored | (b) | [O6] example output, [X1] |
| Onyx secrets: `snmp-server community`, `username <u> password <n> <hash>` | (b) | [X1] |
| Onyx secrets: `key`, SNMPv3 `auth`/`priv` keys; error lines starting with `%` | (c) | — |
| SONiC `show runningconfiguration all` | (b) | [S1] (`admin@sonic:~$ show runningconfiguration all`) |
| SONiC: SNMP community names are the keys of the `SNMP_COMMUNITY` table in the config_db JSON | (b) | [S4] `sonic-snmp.yang` (`SNMP_COMMUNITY_LIST` keyed by `name`), [S5] sample config_db (`"SNMP_COMMUNITY": {"public": {"TYPE": "RO"}, …}`) |
| Cumulus NVUE `nv config show` (now allowed as an exact command, owner decision) | (b) | [X1] |
| Cumulus NVUE: the community is the key under `readonly-community:` (NVUE YAML mirrors the CLI path `nv set system snmp-server readonly-community <community> access <ip>` [C2]) | (c) inferred | — |

**1.8.1: SONiC and Cumulus drivers ship (unverified)**, masked with the context-aware engine
(`netmon/configbackup/masking.py`; data-model § [3] Config backup drivers, keys `structure` and the "Masking
audit"): the keys directly below `SNMP_COMMUNITY` (SONiC) and below the NVUE identifier secrets
(`readonly-community`, `readonly-community-v6`, `community-password`, `auth-md5`, `auth-sha`, `encrypt-aes`,
`encrypt-des`: command shapes from [C4]) are masked; compact / inline forms fail closed (the rest of the line is
masked and the backup status says the output was only partially understood). Synthetic fixtures:
`tests/fixtures/configbackup/{sonic.json,nvidia_cumulus.yaml}`. Still to check on a real switch: the exact output
shape of both commands.

## Sources

- [O1] NVIDIA Onyx 3.10.4006, Network Management Interfaces (SNMP, private MIB list): https://networking-docs.nvidia.com/onyxum/3104006/network-management-interfaces
- [O2] NVIDIA Onyx 3.10.4006, Management Information Bases (entPhysicalIndex scheme, sensor types t/f/p/...): https://networking-docs.nvidia.com/onyxum/3104006/management-information-bases-mibs
- [O3] MELLANOX-PRODUCTS-MIB (Observium MIB browser): https://mibs.observium.org/mib/MELLANOX-PRODUCTS-MIB/
- [O4] NVIDIA Onyx 3.10.4006, Command-Line Interface: https://networking-docs.nvidia.com/onyxum/3104006/command-line-interface-cli
- [O5] NVIDIA Onyx 3.10.4006, UI Commands (`cli session`): https://networking-docs.nvidia.com/onyxum/3104006/ui-commands
- [O6] NVIDIA Onyx 3.10.4006, Configuration Management Commands (`show running-config`): https://networking-docs.nvidia.com/onyxum/3104006/configuration-management-commands
- [C1] Cumulus Linux 5.18, Supported MIBs: https://docs.nvidia.com/networking-ethernet-software/cumulus-linux-518/Monitoring-and-Troubleshooting/Simple-Network-Management-Protocol-SNMP/Supported-MIBs/
- [C2] Cumulus Linux, Configure SNMP (default `snmpd.conf`: `sysObjectID 1.3.6.1.4.1.40310`, `pass_persist` for 1.3.6.1.2.1.47 / .99): https://docs.nvidia.com/networking-ethernet-software/cumulus-linux/Monitoring-and-Troubleshooting/Simple-Network-Management-Protocol-SNMP/Configure-SNMP/
- [C3] LibreNMS test data `cumulus_mellanox` (a real Cumulus 4.2.1 walk, private fields removed): https://raw.githubusercontent.com/librenms/librenms/master/tests/snmpsim/cumulus_mellanox.snmprec and tests/data/cumulus_mellanox.json
- [L1] LibreNMS OS detection `mellanox`: https://raw.githubusercontent.com/librenms/librenms/master/resources/definitions/os_detection/mellanox.yaml
- [L2] LibreNMS OS discovery `mellanox`: https://raw.githubusercontent.com/librenms/librenms/master/resources/definitions/os_discovery/mellanox.yaml
- [S1] SONiC Command Reference: https://raw.githubusercontent.com/sonic-net/sonic-utilities/master/doc/Command-Reference.md
- [S2] sonic-snmpagent README (MIB-II, RFC 2737, IF-MIB, RFC 3433, LLDP-MIB ...): https://raw.githubusercontent.com/sonic-net/sonic-snmpagent/master/README.md
- [S4] sonic-buildimage YANG models (`sonic-snmp.yang`, `sonic-ntp.yang`, `sonic-system-tacacs.yang`, `sonic-system-radius.yang`, `sonic-bgp-common.yang`, `sonic-macsec.yang`): https://github.com/sonic-net/sonic-buildimage/tree/master/src/sonic-yang-models/yang-models
- [S5] sonic-buildimage sample config_db: https://github.com/sonic-net/sonic-buildimage/blob/master/src/sonic-yang-models/tests/files/sample_config_db.json
- [C4] NVUE reference, SNMP server set commands: https://docs.nvidia.com/networking-ethernet-software/nvue-reference/Set-and-Unset-Commands/SNMP-Server
- [S3] SONiC sysDescr sample (IXP Manager mailing list): https://inex.ie/pipermail/ixpmanager/2022-February/003386.html
- [X1] Oxidized models `mlnxos` and `cumulus`: https://raw.githubusercontent.com/ytti/oxidized/master/lib/oxidized/model/mlnxos.rb , .../cumulus.rb
- [X2] netmiko `MellanoxMlnxosSSH`: https://raw.githubusercontent.com/ktbyers/netmiko/develop/netmiko/mellanox/mellanox_mlnxos_ssh.py

## To add after a real walk

- Onyx: MELLANOX-* tables (none cited with column layout here): per-module CPU / memory, the
  power-supply / fan tables, `mellanoxIfVPITable`. Whether HOST-RESOURCES, ENTITY-SENSOR and
  ENTITY-STATE answer at all.
- Config backup for SONiC and Cumulus NVUE: check the masking on a real `show runningconfiguration all` /
  `nv config show` output.
- Cumulus: CUMULUS-RESOURCE-QUERY-MIB (40310.1), CUMULUS-COUNTERS-MIB (40310.2) discard counters,
  PoE (40310.3). UCD-SNMP CPU / memory (1.3.6.1.4.1.2021.11 / .4) need a view change on the switch.
- SONiC: the real sysObjectID; whether HOST-RESOURCES reflects the host or the container; the
  order of board vs transceiver sensors in entPhySensorTable.
- All: which sensor rows exist, their names, scales and normal values (to tune the thresholds).
