# WS-Man (WinRM) simulator (`tests/sim/winrm/`)

[infra-S3] S3-Q0, architecture § IT.8.10. A Windows WinRM endpoint stand-in for the WS-Man client
(`backend/netmon/infra/winrm/`), the `winrm` credential, the privilege check and the `windows_server` /
`windows_app_generic` templates. It is built from the standard library, pyspnego (NTLM) and gssapi (Kerberos,
optional), plus the `openssl` CLI for the per-run test CA.

**The fixtures are synthetic.** They were written from Microsoft's WMI class documentation as the team remembers
it. Nothing was recorded from a real server, and every class and property is unverified per version. The names are
invented (`QA-WIN-01`, `qa-app-svc`), MAC addresses are locally administered (`02:00:…`), there are no IP addresses,
and GUIDs are uuid5 values of the names. `backend/tests/test_infra_winrm_sim.py` asserts this.

## Files

| File | What |
|---|---|
| `server.py` | the simulator (HTTPS + HTTP listeners, auth, the five operations, faults, request log, control API) |
| `wqlsim.py` | the WQL evaluator (the forms `netmon/infra/winrm/wql.py` emits, and a little more) |
| `build_fixtures.py` | writes `fixtures/<version>/{classes,registry}.json` (deterministic; `--check` compares with the committed files) |
| `fixtures/2012r2`, `2016`, `2019`, `2022`, `2025`, `win11` | WMI classes and `StdRegProv` keys per version |
| `profiles.py` | the account name per profile (no password) and the Kerberos principal map |
| `backend/tests/conftest_winrm.py` | pytest fixtures `winrm_sim_factory`, `winrm_sim` and `winrm_kdc` |

## Run

    PW=$(python3 -c 'import secrets; print(secrets.token_urlsafe(18))')
    printf '%s\n' "$PW" | backend/.venv/bin/python tests/sim/winrm/server.py --password-stdin --version 2022 \
        [--kdc-dir DIR] [--kerberos-user svc-read=nonadmin] [--host 127.0.0.1] [--state-dir DIR] [--capture FILE]

**No password is stored in the repository.** The caller generates one per run and pipes it in on stdin (one line,
at least 12 characters). Every Basic / NTLM account accepts it.
- The NTLM acceptor gets an smbpasswd-format store in the state directory (0600). It holds the NT hash only, never
  the password.
- The READY line, the request log and the logs never hold the password.
- The pytest fixture generates the password with `secrets.token_urlsafe` and hands it to the tests as
  `WinrmSim.password`.

`--capture FILE` serves a `netmon infra-capture` file of a `winrm` binding (S3-Q4,
`backend/netmon/infra/harness/capture.py`) instead of the fixtures: its `classes` and `registry` have the fixtures'
format, its `about` is the READY line's, and the version is `capture`. The profiles, faults and control API work as
with the fixtures.

`READY {"https_url", "http_url", "host", "https_port", "http_port", "server_name": "winrm.example.test", "ca_file",
"cert_sha256", "client_certs": {profile: {cert_file, key_file}}, "version", "about", "profiles", "domain",
"kerberos": {"enabled", "spn", "users"}, "login": "per_run", "control_url", "state_dir", "pid"}`. Start time is
under 2 s. The server certificate covers `127.0.0.1`, `localhost`, `winrm.example.test` and the listen host. HTTPS
has a TLS 1.2 floor.

## Authentication

| Path | How | Listener |
|---|---|---|
| Basic | `Authorization: Basic`; `<account>` and the run's password | HTTPS only (HTTP → 401, logged `basic over http`) |
| NTLM | `NTLM` or `Negotiate` (SPNEGO with NTLM), pyspnego acceptor; user `EXAMPLE\<account>` | both; the connection is authenticated, as HTTP.sys does it |
| Kerberos | `Kerberos` or `Negotiate` carrying a krb5 token; **raw gssapi** acceptor with `--kdc-dir`'s `winrm.keytab`. pyspnego's gssapi proxy needs the `krb5` package, so it is not used (lead ruling: the product's Kerberos path is raw gssapi too) | both |
| Client certificate | `Authorization: http://schemas.dmtf.org/wbem/wsman/1/wsman/secprofile/https/mutual` and a TLS client certificate from `client_certs` (CN `qa-cert-<profile>`, issued by the test CA) | HTTPS only |

**HTTP message encryption** (MS-WSMV, `multipart/encrypted; protocol="application/HTTP-SPNEGO-session-encrypted"`):
- NTLM uses pyspnego's WinRM wrap / unwrap; Kerberos uses `gss_wrap_iov` / `gss_unwrap_iov` with HEADER, DATA and
  PADDING buffers.
- On HTTP an unencrypted body gets 401 (logged `unencrypted body over http`). On HTTPS encryption is optional.
- An empty request finishes the authentication of an encrypted session (200).

Kerberos needs the KDC sim: `tests/sim/kdc/setup_kdc.sh start DIR`, then `setup_kdc.sh winrm DIR < password`. That
gives the service principal `HTTP/winrm.example.test` and the user `svc-read` (profile `nonadmin`). A client uses
`KRB5_CONFIG=DIR/krb5.conf` and the SPN host `winrm.example.test` while connecting to `127.0.0.1`.

## Profiles

| Profile | Account | Answers |
|---|---|---|
| `nonadmin` | `qa-nonadmin` (also Kerberos `svc-read`) | every read; `CheckAccess` → `bGranted false`; not in a privileged group |
| `local_admin` | `qa-local-admin` | direct member of Administrators in `Win32_GroupUser`; `CheckAccess` → false (UAC-filtered token) |
| `domain_admin` | `qa-domain-admin` | `CheckAccess` → `bGranted true` (Domain Admins, nested in Administrators; not a direct member) |
| `no_wmi_acl` | `qa-no-wmi-acl` | `Identify` works; every `root/cimv2` enumerate and every `root/default` invoke → WMI `0x80041003` |
| `no_rmu` | `qa-no-rmu` | every request → `w:AccessDenied` (not in Remote Management Users) |
| `no_scm` | `qa-no-scm` | as `nonadmin`, but `Win32_Service` → WS-Man `0x80338104` ("The WMI service returned an 'access denied' error", the text in Reason and Message): the Service Control Manager refuses a remote non-admin |
| `no_svc_config` | `qa-no-svc-config` | as `nonadmin`, the third-party services (`qa-*`) listed without `StartMode` (expected for services with a default descriptor; not verified on Windows) |

## Operations (`POST /wsman`)

- **Identify**: `IdentifyResponse`, vendor "Microsoft Corporation", `ProductVersion` "OS: <version> SP: 0.0
  Stack: 3.0".
- **Enumerate** (`…/wmi/<namespace>/*`, a WQL filter, `OptimizeEnumeration`, `MaxElements`), **Pull** and
  **Release**: rows from the fixtures. Selected properties come back as `w:XmlFragment` items and `*` as class
  elements. A datetime is sent as `<cim:Datetime>`, a null as `xsi:nil`.
- WMI faults:
  - an unknown class → `0x80041010`;
  - an unknown property, or a WQL the evaluator cannot read → `0x80041017` (inside the WS-Man provider fault
    `0x80338000`, as Windows sends it);
  - `Win32_GroupUser` is built per profile.
- **Invoke** of `root/default:StdRegProv`: `EnumKey`, `GetDWORDValue`, `GetStringValue`, `GetMultiStringValue`,
  `CheckAccess`.
- **Any other action** gets a SOAP fault (`a:ActionNotSupported`) and a log line with `op: "refused"`. That covers
  Create, Put, Delete, Subscribe, the shell `Command` URIs, `Win32_Process.Create` and so on.
- An answer larger than the request's `MaxEnvelopeSize` gets a `w:EncodingLimit` fault. A request with a DOCTYPE is
  refused.

**Per-version fixture differences** (synthetic choices for the tests, **not** facts about Windows):
- **OS** (`Win32_OperatingSystem` Caption / Version / ProductType): 2012 R2 `6.3.9600`; 2016 `10.0.14393`; 2019
  `10.0.17763`; 2022 `10.0.20348`; 2025 `10.0.26100`, ProductType 3; Windows 11 `10.0.26100`, ProductType 1.
- **2012 R2** has no `Win32_Service.DelayedAutoStart`, so asking for it is an invalid query.
- **Pending reboot** markers:
  - 2019: `Component Based Servicing\RebootPending`;
  - 2022: `Session Manager\PendingFileRenameOperations`;
  - 2025: `WindowsUpdate\Auto Update\RebootRequired`;
  - 2012 R2, 2016 and Windows 11: none.
- **The same in every version:**
  - volumes C:, D: (95 % used), a mount point `E:\Mount\Logs\` and a CD-ROM;
  - services, including a stopped automatic `qa-app-svc`, a delayed-start one and design-excluded ones;
  - two NICs; seven event-log records (System and Application);
  - processes (`qa-app.exe` has a `CommandLine` that the product must never read);
  - the local groups by well-known SID.

## Control API (`/__sim/...` on the HTTPS listener; no login; never in the request log)

| Call | Effect |
|---|---|
| `GET health` | `{"ok", "version"}` |
| `GET log` / `DELETE log` | the request log. Each entry has `seq`, `ts`, `listener`, `auth`, `user`, `profile`, `encrypted`, `op` (auth, identify, enumerate, pull, release, invoke, refused), `action`, `resource_uri`, `wql`, `class`, `rows`, `wmi_method`, `fault`, `status`, `reason`. It never holds a header or a password |
| `PUT faults` `{"faults": [{"fault", "times"?, "class"?, …}]}` / `DELETE faults` | `slow` (`seconds`), `envelope_too_large`, `invalid_class` (`class`), `oversized` (`bytes`), `doctype` (a DOCTYPE in the reply) |
| `POST instances` | `{"class", "match", "set"}`, `{"class", "match", "delete": true}` or `{"class", "add"}`. Use it to stop a service, change a volume, and so on |
| `POST eventlog` | `{"log", "add": [{type, code, source, message, time?}]}` appends records with the next RecordNumber; `{"log", "clear": true}` empties the log, and numbering restarts at 1 |
| `POST registry` | `{"key", "value": {"subkeys", "values"}}` replaces a `StdRegProv` key |

## Exchange servers ([infra-S6] S6-Q0)

`--exchange SERVER` (pytest: `winrm_sim_factory(version=..., exchange="QA-EXSE-01")`) merges the overlay
`exchange/<SERVER>.json` into the OS fixtures. One overlay per server of the synthetic organisation
(`tests/sim/psrp/org.py`, shared with the LDAP sim's `exchange.yaml` and the PSRP stub). `exchange/build_exchange.py`
generates the overlays (`--check`). Use the overlay's `os_fixture` as `--version`: SE → 2025, 2019 → 2022,
2016 → 2016. READY gains `"exchange": {server, fqdn, version, build}`, or `null` without the option.

| Part | Content (SYNTHETIC; unverified per version) |
|---|---|
| `Win32_Service` | `MSExchange*` services appended. IMAP4 / POP3 are Manual and stopped. QA-EX19-02's `MSExchangeFastSearch` is automatic and stopped. 2016 has `MSExchangeUM` / `MSExchangeUMCR`; 2019 / SE have `MSExchangeNotificationsBroker`, `MSComplianceAudit`, `MSExchangeHMRecovery` |
| `…_MSExchangeTransportQueues_MSExchangeTransportQueues` | one `_total` row: `AggregateDeliveryQueueLengthAllQueues`, `SubmissionQueueLength`, `UnreachableQueueLength`, `RetryMailboxDeliveryQueueLength`, `PoisonQueueLength` (2 on QA-EX19-01), `LargestDeliveryQueueLength` |
| `…_MSExchangeReplication_MSExchangeReplication` | one row per passive copy on the server (`Name` = lower-case database): `CopyQueueLength`, `ReplayQueueLength` (db19-02 on QA-EX19-01: 12 / 140) |
| `…_MSExchangeActiveManager_MSExchangeActiveManager` | per database with a copy here: `DatabaseMounted`, `DatabaseCopyRoleActive`. **Absent on 2016** (→ `0x80041010`), so the `MSExchangeIS Store` fallback is exercised |
| `…_MSExchangeIS_MSExchangeISStore` | `_total` + one instance per mounted database |
| Application log | Exchange errors / warnings with the server as `ComputerName`, an informational `MSExchange ADAccess` record and a non-Exchange `Application Error` record, appended with the next RecordNumber |
| Registry | `SOFTWARE\Microsoft\ExchangeServer\v15\Setup`: `MsiProductMajor`, `MsiProductMinor`, `MsiBuildMajor`, `MsiBuildMinor` (dword), `MsiInstallPath` |

The OS fixture's own data (computer name `QA-WIN-01`, volumes, …) is unchanged.

## SharePoint servers ([infra-S7] S7-Q0)

`--sharepoint SERVER [--sharepoint-acl secure_denied]` (pytest: `winrm_sim_factory(version=..., sharepoint="QA-SPSE-01",
sharepoint_acl=None)`) merges the overlay `sharepoint/<version>/<SERVER>.json` into the OS fixtures, the way
`--exchange` does (exclusive with it). One overlay per server of the synthetic farms in `sharepoint/farm.py`, which
also feeds the HTTP mock (`tests/sim/sharepoint_http.py`, sites in `sharepoint/http_sites.json`) and the TDS stub's
`tests/sim/tds/fixtures/sharepoint_*.json`. Generators with `--check`: `sharepoint/build_overlays.py`,
`sharepoint/build_http.py`, `tests/sim/tds/build_sharepoint.py`. Use the overlay's `os_fixture` as `--version`:
SE → 2025, 2019 → 2019, 2016 → 2016. READY gains `"sharepoint": {server, fqdn, version, build, role, farm, farm_id,
acl}`, or `null`.

| Farm | Servers | Notes |
|---|---|---|
| `QA-SPFARM-SE` (SE 16.0.20326.20278) | QA-SPSE-01, -02 (WFE + Distributed Cache), -03 (application + search, Central Administration) | QA-SPSE-02 fails: `SPTimerV4` automatic and stopped, pool `SP-intranet` state 6 with 4 worker failures, ASP.NET 3 rejected |
| `QA-SPFARM-SE2` (SE) | QA-SPSE-11 (`SingleServerFarm`) | the server of another farm: same version, another `farm_id` |
| `QA-SPFARM-19` (2019 16.0.10417.20027) | QA-SP19-01 (WFE), -02 (application + search) | `ConfigDb\Id` stored as `{UPPER-CASE}` (normalisation) |
| `QA-SPFARM-16` (2016 16.0.5565.1001) | QA-SP16-01 (`SingleServerFarm`) | `dsn` with Windows authentication (no password) |

| Part | Content (SYNTHETIC; unverified per version, IT.12.15) |
|---|---|
| Registry | `SOFTWARE\Microsoft\Shared Tools\Web Server Extensions\16.0` `Version`, `…\16.0\WSS` `ServerRole`, `…\16.0\Secure\ConfigDb` `Id` and **`dsn`** (a connection string; its password is `QA-LEAK-MARKER-dsn-<random>`, generated per run from the `{dsn_password}` placeholder) |
| `Win32_Service` | `SPAdminV4`, `SPTimerV4`, `SPTraceV4`, `SPWriterV4` (Manual), `SPSearchHostController` / `OSearch16` (Auto only on search servers), `W3SVC`, `WAS`, `IISADMIN`, `c2wts` (Manual); SE `SPCache` (guess); 2016 / 2019 `AppFabricCachingService`, `SPUserCodeV4`. Distributed Cache is Disabled where MinRole does not host it |
| `Win32_Perf{Raw,Formatted}Data_APPPOOLCountersProvider_APPPOOLWAS` | per pool (+ `_Total`, state 0): `CurrentApplicationPoolState` (3 running; `SharePoint Web Services Root` 5; QA-SPSE-01 `QA-Retired-Pool` 4), `CurrentApplicationPoolUptime` (seconds, also in the raw class), `TotalWorkerProcessFailures`, `TotalApplicationPoolRecycles`, `CurrentWorkerProcesses` |
| `Win32_PerfFormattedData_W3SVC_WebService` | `_Total`, `SharePoint Web Services`, `SharePoint - <host><port>` per web application, Central Administration, `Default Web Site` (stopped: `ServiceUptime` 0) |
| `Win32_PerfFormattedData_ASPNET_ASPNET` | one row: `RequestsQueued`, `RequestsRejected`, `RequestWaitTime`, `ApplicationRestarts`, `WorkerProcessRestarts` |
| `Win32_PerfFormattedData_SharePointFoundation_SharePointFoundation` | **guessed name** (`synthetic_guess: true` in the overlay): `ExecutingTimePageRequest`, `ExecutingSqlQueries`, `ActiveThreads` |
| `CIM_DataFile` | `…\Web Server Extensions\16\ISAPI\Microsoft.SharePoint.dll` with `Version` = the build |
| Application log | SharePoint errors / warnings per server (sources `SharePoint Foundation`, `SharePoint Server`, `SharePoint Server Search`, `SharePoint Foundation Search`, `Office Server Search`), an informational `SharePoint Foundation` record and a non-SharePoint `ASP.NET 4.0.30319.0` warning |

**Registry-read log and violations** (additive, also without `--sharepoint`): every `StdRegProv` invoke's log entry
has `reg_key` and `reg_value` (null for `EnumKey`); `WinrmSim.registry_reads()` lists them. A `Get*Value` of an
overlay's `forbidden_values` (the `dsn`) is answered as Windows would **and** recorded: the log entry gets
`violation: "forbidden_value_read"` and `GET /__sim/violations` lists `{ts, kind, key, value, method, profile}`
(`DELETE` clears; `WinrmSim.violations()`). Never the value.

**`--sharepoint-acl secure_denied`**: `…\16.0\Secure` and everything under it answer `ReturnValue 5` (access
denied; `CheckAccess` → `bGranted false`) to every profile but `domain_admin` (the key's ACL: administrators /
`WSS_ADMIN_WPG`, IT.12.15-1). Without an overlay the `16.0` key is missing (`ReturnValue 2`: SharePoint 2013 or not
SharePoint). Tests: `backend/tests/test_infra_sharepoint_sims.py`.

## Tests

`backend/tests/test_infra_winrm_sim.py` (no database) covers:
- **Start-up and transport:** start / stop under 2 s; the TLS 1.2 floor.
- **Auth paths:** Basic with the product's `WsmanClient`; Basic refused on HTTP; NTLM over HTTPS and HTTP with
  encryption; Kerberos (password and keytab) over HTTP with encryption against the KDC sim; client certificate.
- **Profiles:** `CheckAccess` and Administrators membership; `no_wmi_acl` / `no_rmu`.
- **Operations:** Enumerate / Pull / Release; every refused action logged; the builder's WQL forms.
- **Faults:** every fault, and the request's own `MaxEnvelopeSize`.
- **Data:** per-version fixtures, pending-reboot keys, event-log add and clear, instance changes.
- **Fixture hygiene.**

`backend/tests/test_infra_kdc_winrm.py` covers the KDC additions.
