# Config backup masking fixtures (1.8.1): SYNTHETIC

Every file here except `rules_180.json` is **synthetic**: written by hand for the masking tests
(`tests/test_181_masking.py`), in the syntax the vendor documentation or the existing driver rules
describe. None of them is a recording of a real device. Every secret value contains the marker
`XSECRETX`; the tests fail when the marker survives masking (or when a fixture loses it).

`rules_180.json`: the per-line `secrets` rules of the drivers as shipped in 1.8.0 (from git), used
to show that re-masking a version stored by 1.8.0 gives the same text (and hash) as masking the raw
output with the 1.8.1 rules.

Shapes and certainty (see the per-driver audit in `docs/data-model.md` § "Masking audit"):

| File | Shape source |
|---|---|
| `fortigate.txt` | `config system snmp community` / `set name {string}` ("Community name"): FortiOS CLI reference, https://docs.fortinet.com/document/fortigate/7.4.0/cli-reference/54620/config-system-snmp-community ; `set private-key {user}` "PEM format key encrypted with a password": https://docs.fortinet.com/document/fortigate/7.4.0/cli-reference/339620/config-certificate-local and https://docs.fortinet.com/document/fortigate/7.4.0/cli-reference/274620/config-firewall-ssh-local-key . That `show full-configuration` prints the PEM value quoted over several lines: from memory, **unverified**. |
| `sonic.json` | Table and field names from sonic-buildimage `src/sonic-yang-models/tests/files/sample_config_db.json` and the YANG models `sonic-snmp.yang` (SNMP_COMMUNITY keyed by name), `sonic-ntp.yang` (NTP_KEY `value`), `sonic-system-tacacs.yang` / `sonic-system-radius.yang` (`passkey`), `sonic-bgp-common.yang` (`auth_password`), `sonic-macsec.yang` (`primary_cak` / `fallback_cak`), https://github.com/sonic-net/sonic-buildimage . The indentation of `show runningconfiguration all`: **unverified**. |
| `nvidia_cumulus.yaml` | Command shapes from the NVUE reference (`readonly-community <id>`, `readonly-community-v6 <id>`, `community-password <id>`, `username <u> auth-md5\|auth-sha <id> encrypt-aes\|encrypt-des <id>`): https://docs.nvidia.com/networking-ethernet-software/nvue-reference/Set-and-Unset-Commands/SNMP-Server . That `nv config show` nests them as YAML keys like this, and the AAA / BGP keys: inferred, **unverified**. |
| `lenovo_enos.txt` | **[1.10]** Command shapes from the Lenovo ENOS 8.4 command reference ("Lenovo ThinkSystem NE2552E Flex Switch ISCLI—Industry Standard CLI Command Reference For Lenovo Enterprise Network Operating System 8.4", Third Edition, August 2018): `access user administrator-password` / `operator-password` / `user-password` (Tables 163, 167), `access user <n> password` (Table 168), `snmp-server read-community` / `write-community` (`-additional`), `snmp-server host <ip> <community>` (Table 153), `snmp-server user <n> … authentication-password` / `privacy-password` (Table 155), `snmp-server community <n> name` / `user-name` (Table 159), `radius-server primary-host … key` (Table 148), `tacacs-server primary-host … key` (Table 149), `ntp message-digest-key <n> md5-key` (Table 152), OSPF `md5-key`, BGP `neighbor <n> password`, VRRP `interface <n> password`: https://serveroption-pdf.s3.amazonaws.com/flex_system/NE2552E_CR_8-4_rev2.pdf . The print form of `show running-config` (quoting, tab indentation), `radius-server key` / `secondary-key`, `ntp authentication-key … md5`, and the `encrypted` / `md5-ekey` forms: from memory, **unverified**. The masked result of a stubbed session is `../lenovo_enos/expected_masked.txt` (`tests/test_lenovo_enos_driver.py`). |
| the others | The syntax the existing driver rules were written for, plus 1.8.1 additions from memory (**unverified**). |
