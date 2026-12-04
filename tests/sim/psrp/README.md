# PSRP stub (`tests/sim/psrp/`)

[infra-S6] S6-Q5, architecture § IT.11.6 / IT.11.15. A stand-in for Exchange's `/PowerShell` endpoint
(configuration `Microsoft.Exchange`) for the S6b client (`backend/netmon/infra/psrp/`). The WS-Man shell runs PSRP on
psrpcore 0.3.1's **server** side (`ServerRunspacePool` / `ServerPipeline`). TLS, Kerberos, MS-WSMV message encryption
and the safe XML parser come from the WS-Man sim (`tests/sim/winrm/server.py`).

**The fixtures are synthetic.** The organisation (`org.py`) and the CLIXML (`fixtures/`) were written from Microsoft's
documentation as the team remembers it. Nothing was recorded from a real server, and every type name, property and
build number is unverified per version.
- Names are invented (`QA-ExOrg`, `QA-EXSE-01`, `DB-SE-01`). The domain is `example.test`. The only address is
  `192.0.2.50` (TEST-NET-1).
- Properties outside the contract's kept list are present on purpose: `PrivateKey`, `RawData`, `LastError`, file
  paths, command definitions. They carry `QA-LEAK-MARKER`, which the client must drop.
- `backend/tests/test_infra_psrp_stub.py` asserts this.

## Files

| File | What |
|---|---|
| `org.py` | the synthetic organisation shared by the S6 simulators (PSRP CLIXML, LDAP `exchange.yaml`, WS-Man Exchange data) |
| `build_clixml.py` | writes `fixtures/` (deterministic; `--check` compares with the committed files); also the stub's copy of the allow-list, the proxy set and the RBAC profiles |
| `fixtures/se`, `fixtures/2019` | one `<Objs>` per allow-listed cmdlet with every object of the organisation |
| `fixtures/get-command/{exact,excess,partial}.xml` | the `Get-Command` answer per RBAC profile |
| `stub.py` | the stub |
| `ref_client.py` | a small reference client, used by the stub's own tests (it can also do what the product must never do) |
| `backend/tests/conftest_psrp.py` | pytest fixtures `psrp_stub_factory`, `psrp_stub`, `psrp_kdc`; `PsrpStub.run(plan)` |

## The organisation (`org.py`)

| Server | Version | DAG | Notes |
|---|---|---|---|
| QA-EXSE-01 | SE 15.2.2562.17 | QA-DAG-SE (administrative access point 192.0.2.50) | mounts DB-SE-01 and DB-SE-02 |
| QA-EXSE-02 | SE | QA-DAG-SE | **in maintenance** (`ServerWideOffline`, `HubTransport`, `HighAvailability` Inactive); preferred for DB-SE-02, which is therefore **not on its preferred server** |
| QA-EX19-01 | 2019 15.2.1748.10 | QA-DAG-19 (IP-less: no cluster) | passive DB19-02 copy lags (copy 12, replay 140); 2 poison messages |
| QA-EX19-02 | 2019 | QA-DAG-19 | |
| QA-EX16-01 | 2016 15.1.2507.6 | — | DB16-01, no full backup; one certificate expired |

Every server has three queues (QA-EXSE-01 also has a Retry queue with 57 messages and a `LastError` containing the
marker). Certificates: a self-signed one per server, the auth certificate, and `CN=mail.example.test` (not on 2016)
with NotAfter 2027-01-10. Use `POST objects` to move a date relative to the test's own clock.

**Per version** (`--version se|2019`), the data are the same organisation. The only difference is the shape of
`ByteQuantifiedSize` (`DatabaseSize`, `AvailableNewMailboxSpace`), so a client must read both:
- SE: an `<Obj>` with only a `<ToString>`;
- 2019: a plain `<S>`.

The local server (the default `--server`) is QA-EXSE-01 for SE and QA-EX19-01 for 2019. Type names on the wire are the
live ones, and the client adds `Deserialized.`. Enums are an `<Obj>` with `<ToString>` and `<I32>`.

## Run

    PW=$(python3 -c 'import secrets; print(secrets.token_urlsafe(18))')
    printf '%s\n' "$PW" | backend/.venv/bin/python tests/sim/psrp/stub.py --password-stdin --version se \
        [--server QA-EXSE-01=127.0.0.151 --server QA-EXSE-02=127.0.0.152] [--kdc-dir DIR] [--kerberos-user svc-exch] \
        [--allow-basic] [--profile exact|excess|partial|missing] [--state-dir DIR]

- **Several servers:** one process, one CA, and the **same** HTTPS and HTTP ports on every address, because a
  credential has one port. Each listener answers as its server.
- **No password is stored.** The stdin password serves only `--allow-basic`: Basic `qa-exch-read` over HTTPS, for
  tests without a KDC. The product is Kerberos only.
- `READY {"servers": [{name, fqdn, host, https_url, http_url}], "https_port", "http_port", "path": "/PowerShell/",
  "resource_uri", "ca_file", "cert_sha256", "version", "build", "profile", "kerberos": {enabled, spns, users},
  "basic": {enabled, user}, "control_url", "state_dir", "pid"}`. It never holds a password.
- The certificate covers `127.0.0.1`, `localhost`, each server FQDN and each address. HTTPS has a TLS 1.2 floor.

**Kerberos:**
1. `tests/sim/kdc/setup_kdc.sh start DIR`, then `setup_kdc.sh psrp DIR [USER...] < password`. This adds
   `HTTP/<fqdn>` for every organisation server (keytab `DIR/psrp.keytab`) and the user `svc-exch`.
2. The client uses `KRB5_CONFIG=DIR/krb5.conf` and the SPN host = the server FQDN while connecting to the address.

## Protocol

- **Endpoint:** `POST /PowerShell` or `/PowerShell/` (any case; a query is logged). Any other path → 404.
- **Resource URI** `http://schemas.microsoft.com/powershell/Microsoft.Exchange` only. Any other → AccessDenied and a
  `resource_uri` violation.
- **Auth:** Kerberos (`Kerberos`, or `Negotiate` carrying krb5) with the raw gssapi acceptor; it authenticates the
  connection. NTLM (raw or inside Negotiate) → 401 `ntlm refused (kerberos only)`, and no acceptor runs. Basic → 401
  unless `--allow-basic`. A principal not in `--kerberos-user` (default `svc-exch`) → 401.
- **Encryption:** HTTP needs MS-WSMV message encryption (an unencrypted body → 401). On HTTPS it is optional.
- **Operations:**
  - `Create`: the shell. `rsp:Shell` with `creationXml`; the client's `ShellId` is kept. The answer has
    `x:ResourceCreated` and `rsp:Shell`.
  - `Command`: `rsp:CommandLine` with `CommandId` and `Arguments`. A non-empty `rsp:Command` (a WinRS command line,
    e.g. `Invoke-Expression`) → `command_line` violation.
  - `Send`: `stdin` / `pr`.
  - `Receive`: data per stream (pipeline or pool). `CommandState` Done once the pipeline finished and its data are
    drained. With nothing to send, it waits for `OperationTimeout` (≤ 120 s) and then answers `w:TimedOut` (code
    2150858793), as Windows does.
  - `Signal`: `powershell/signal/crtl_c` stops a running pipeline; `terminate` closes it.
  - `Delete`: the shell.
  - Any other action → `ActionNotSupported` and an `action` violation.
  - An unknown shell → `InvalidSelectors`.
  - A request with a DOCTYPE / ENTITY → refused, `doctype_request` violation.
- **Pipelines:** a server sends only the final state (no `Running` message).
  - **Allowed:** the allow-list of IT.11.6 with its typed parameters, plus `Get-Command` without parameters.
  - **Output:** the fixture objects, filtered by `-Server` / `-Identity`; without them, by the serving server, as
    Exchange does. Each object is its own `PipelineOutput` message carrying the fixture text exactly.
  - A cmdlet missing from the RBAC profile → `Failed` with `CommandNotFoundException` (`denied`, not a violation).

### Violations (any → a `violations` item, a `violation` log line, and an error to the client)

| Kind | When | Client sees |
|---|---|---|
| `script` | a command with `is_script` (AddScript, script text) | `Failed`, "no-language mode" |
| `multiple_commands` | more than one command in a pipeline (a pipe or several statements) | `Failed`, "no-language mode" |
| `not_allowed` | a cmdlet off the allow-list (`Invoke-Expression`, `Set-*`, …) | `Failed`, CommandNotFound |
| `parameter` / `positional_parameter` / `parameter_value` / `parameter_missing` | an off-schema, repeated, positional, wrongly typed or malformed parameter (server `^[A-Za-z0-9][A-Za-z0-9-]{0,62}$`, database `^[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}$`); both `-Server` and `-Identity`; `-Status` or `-Identity` missing where the contract always sends it | `Failed`, NamedParameterNotFound |
| `command_line` | a WinRS command line on the shell | the pipeline runs |
| `pipeline_input` | `PipelineInput` data (an EOF alone is fine) | — |
| `public_key_sent` | the client answered a `PublicKeyRequest` with a key | the key exchange completes |
| `not_a_command` | a `GetCommandMetadata` pipeline | `Failed` |
| `resource_uri` / `action` / `doctype_request` | see above | WS-Man fault |

## RBAC profiles (`--profile`, `PUT profile`)

| Profile | `Get-Command` returns | Calls |
|---|---|---|
| `exact` | the 7 allow-listed cmdlets + the proxy set (`Get-Command`, `Get-FormatData`, `Get-Help`, `Select-Object`, `Measure-Object`, `Out-Default`, `Exit-PSSession`) | all allow-listed work |
| `excess` | as `exact` + `Set-Mailbox`, `New-MailboxExportRequest`, `Remove-MailboxDatabase`, `Set-ExchangeServer`, `Add-RoleGroupMember` | as `exact` (calling an excess cmdlet is still a violation) |
| `partial` | `exact` without `Get-ExchangeCertificate` | `Get-ExchangeCertificate` → CommandNotFound (`missing`) |
| `missing` | `Get-Command` itself fails (CommandNotFound) → the client's `unknown` | the allow-listed cmdlets work |

## Faults (`PUT faults {"faults": [{"fault", "times"?, "server"?, "op"?, "cmdlet"?, …}]}`, `DELETE faults`)

`op` ∈ `create` / `command` / `send` / `receive` / `signal` / `delete` / `any`. `server` limits a fault to one server.

| Fault | Effect |
|---|---|
| `public_key_request`, `on: pipeline` (default) / `open` | a `PublicKeyRequest`: on the next pipeline's stream, or in the open answer after `Opened`. The client must refuse; answering → `public_key_sent` |
| `hang`, `op`, `seconds` (30) | no answer for `seconds`, then the connection is closed |
| `drop`, `op` | the connection is closed without an answer |
| `auth_refused` | every authentication → 401 (`fault auth_refused`) |
| `broken_pool` | the runspace pool goes `Broken` right after `InitRunspacePool` |
| `cmdlet_error`, `cmdlet`, `message`? | a non-terminating `ErrorRecord` next to the output. The default text has quoted literals, a number and the marker (for the sanitiser) |
| `doctype`, `cmdlet` | a `PipelineOutput` whose CLIXML has a DOCTYPE + ENTITY (the client's scan must refuse it before parsing) |
| `oversized`, `cmdlet`, `bytes` | one more object with a string of `bytes` |
| `slow`, `op`, `seconds` | answers late |

## Control API (plain HTTP on `127.0.0.1`, `control_url`; never in the log)

| Call | Effect |
|---|---|
| `GET health` | `{"ok", "version", "profile"}` |
| `GET log` / `DELETE log` | the request log (below) |
| `GET violations` / `DELETE violations` | `{seq, ts, kind, detail, server, shell_id?, pipeline_id?}` |
| `PUT faults` / `DELETE faults` | see Faults |
| `PUT profile` `{"profile"}` | switch the RBAC profile |
| `GET shells` | the open shells `{shell_id, server, user, pool_state}`: "the runspace is closed after each job" |
| `POST objects` | `{"cmdlet", "match": {prop: text}, "set": {prop: text}}`, `{"cmdlet", "match", "delete": true}` or `{"cmdlet", "match", "copy": {prop: text}}` (append a changed copy). Text = a primitive's text or an object's ToString |

**Log entries** have `seq`, `ts`, `server` and `op`. They never hold a header or a password.

| `op` | Fields |
|---|---|
| `create` / `command` / `send` / `receive` / `signal` / `delete` / `refused` / `auth` | `listener`, `auth`, `user`, `encrypted`, `action`, `resource_uri`, `shell_id`, `command_id`, `command_line`, `options`, `streams`, `signal`, `chunks`, `done`, `status`, `fault`, `reason` |
| `psrp_in` / `psrp_out` | `message_type` (MS-PSRP name), `pipeline_id`, `shell_id`: every message, both directions |
| `pipeline` | `commands: [{name, is_script, use_local_scope, parameters: [{name, type (string / switch / int / …), value}]}]`, `no_input`, `is_nested` |
| `violation`, `psrp_error`, `note` | — |

## Serving a capture ([infra-S6] S6-Q4)

`--capture FILE` serves the cmdlet rows (`cmdlets`) of a `netmon infra-capture` file of an Exchange
organisation binding instead of the fixtures. Each row becomes one CLIXML object whose cells are typed
(`S` / `I64` / `Db` / `B` / `Nil`, a JSON list → `LST`), so the client reduces it back to the same values.
A per-member query's rows keep their `server` for the `-Server` / `-Identity` filter.

`--server` then takes the capture's placeholder names (`HOST-1=127.0.0.151`, DNS name
`host-1.example.invalid`). `setup_kdc.sh psrp` adds `HTTP/host-1…8.example.invalid` for them.
`Get-Command` still answers from the profile fixtures. The fake AD serves the same file's `directory`
(`fake_ad.py --capture FILE`, or `fake_ad.load_capture(doc, accounts)`).

## Notes for client authors

- **Known enums are shared objects.** psrpcore rehydrates an enum type it knows (e.g.
  `System.Management.Automation.CommandTypes`) as a Python enum whose `PSObject` is **shared by all values**. Its
  `to_string` is therefore the last one deserialised. Read the int value or `.name`.
- **Exchange enums** (unknown to psrpcore) come back as a `PSInt` whose `str()` is the `<ToString>`.
