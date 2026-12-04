# TDS stub server (`tests/sim/tds/`)

[infra-S5] S5-Q0, architecture § IT.10.12. A SQL Server stand-in for the SQL client (`backend/netmon/infra/sql/`,
S5-02 … S5-05). It is built to test the client's safety rules (§ IT.10.3 TLS / egress / routing, § IT.10.5 read-only
by construction). It is made from the standard library (`socket`, `ssl` with memory BIOs) plus `cryptography` (a
main backend dependency) for the per-instance test CA.

**The fixtures are synthetic.** `tds_catalog.py` was written from Microsoft's documentation as the team remembers it.
Nothing was recorded from a real server, and every column is unverified per version.
- Names are invented (`QA-SQL-01`, `qa_app`, `qa-nightly-full`). There are no IP addresses.
- Build numbers are made up within each major version (2016 = 13, 2017 = 14, 2019 = 15, 2022 = 16, 2025 = 17, Express = 16).
- The real shapes are anchored by the nightly containers (`backend/tests/test_infra_sql_mssql_server.py`, marker
  `mssql`, `.github/workflows/mssql-nightly.yml`).

## Files

| File | What |
|---|---|
| `tds_stub.py` | the stub (`TdsStub`) and its CLI |
| `tds_catalog.py` | synthetic tables per version (`2016`, `2017`, `2019`, `2022`, `2025`, `express`) and login profile (`readonly`, `sysadmin`, `db_owner_in_one`, `write_grant`, `unreadable`) |
| `tds_pki.py` | one throwaway CA per stub. Leaf variants: `good`, `wrong_ca`, `wrong_name`, `expired` |
| `tds_sspi.py` | the SSPI path: token classification, the SPN read from the tokens, the Kerberos (gssapi) and NTLM (pyspnego) acceptors |
| `backend/tests/conftest_tds.py` | pytest fixtures `tds_sim_factory` (`kdc=`), `tds_sim`, `loopback_addresses`, `tds_kdc` |
| `backend/tests/test_infra_tds_sim.py` | the stub against pytds 1.17.1 |
| `backend/tests/test_infra_tds_sspi.py` | NTLM and Kerberos logins of S5-03 (`netmon/infra/sql/auth.py`) through the real session path |

## Protocol

- **PRELOGIN.** The answer is `ENCRYPT_ON` to a client that offers encryption and `ENCRYPT_REQ` otherwise; faults can
  change it. A client offering `ENCRYPT_NOT_SUP` to a server that requires encryption gets the answer and then a
  close.
- **TLS inside TDS.** The handshake records travel in PRELOGIN packets. Afterwards the TLS records go directly on the
  wire (TDS 7.x). The floor is TLS 1.2.
  - Certificate: CN = the server name (`sql.example.test`, or `server_name=`). SANs: that name, `localhost` and the
    listen addresses.
  - `cert_sha256` is the lowercase hex SHA-256 of the DER leaf, the pin format of the other simulators.
- **TDS 8 / strict.** With `strict_only`, a TLS ClientHello as the first bytes gets a direct TLS handshake (ALPN
  `tds/8.0`) and then TDS inside it. A cleartext PRELOGIN is closed unanswered, as a strict-only server does.
- **LOGIN7 (SQL login).** User `netmon-test` (or `username=`) with the run's password. The password is compared in
  constant time, never logged and never kept beyond the comparison.
  - A wrong user or password → error 18456, class 14, state 8, `Login failed for user '<user>'.`
  - Success → ENVCHANGE database + packet size, LOGINACK (TDS 7.4, the version's build), DONE.
- **Integrated authentication (SSPI).** A LOGIN7 with `fIntSecurity` carries the first token. The server answers
  with SSPI tokens (`0xED`). The client's continuation tokens are accepted as packet type 0x10 (LOGIN7) or 0x11
  (SSPI), and the type that arrived is logged. pytds 1.17.1 sends them as 0x10 (`process_auth` writes without
  `begin_packet`). The final server token (the Kerberos AP-REP) goes in the LOGINACK response.
  - **Kerberos**, raw krb5 or SPNEGO carrying krb5: a real gssapi accept with the stub's keytab
    (`set_keytab`, or `tds_sim_factory(kdc=tds_kdc)`, which adds `MSSQLSvc/<server_name>:<port>` to the KDC sim).
    `kerberos_users=[...]` limits the principals that may log in (else → 18456).
  - **NTLM** (raw NTLMSSP): pyspnego's acceptor. Accounts are `<username>` and `EXAMPLE\<username>` with the
    run's password, stored as an NT-hash-only file (0600). pyspnego reads its store only from the process-wide
    `NTLM_USER_FILE`, so the stub sets it around each acceptor step under a lock and restores it.
  - **SPN.** The SPN the client asked for is read from the tokens before any acceptor runs, so it is known even when
    acceptance fails: the ticket's `sname@realm` for Kerberos, and `MsvAvTargetName` for NTLM, which is
    `MSSQLSvc/<host>` with no port.
  - **Refusals.** Kerberos (no keytab, wrong key, a reject) → 18452 "untrusted domain". NTLM (wrong password) →
    18456. SPNEGO with NTLM inside is not supported (→ 18452).
- **SQL batches.** The client shapes agreed with B5 (2026-12-04), each its own batch:
  1. the session batch, exactly `SET NOCOUNT ON; SET LOCK_TIMEOUT <ms>; SET DEADLOCK_PRIORITY LOW;`;
  2. optionally `USE [<db>];` (bracket-quoted, `]]` escaped);
  3. exactly one catalog statement. Whitespace is normalised; nothing else may be in the batch.

  Anything else is a **violation**: error 50000, a `violation` log entry and a `stub.violations` item.
- **Catalog.** `statements={query_id: (text, [columns])}`. The answer is the query id's table projected on those
  columns. Column names are the shipped statements' result names (snake_case).
  - `about`: `product_version`, `product_level`, `edition`, `engine_edition`, `instance_name`, `machine_name`,
    `is_clustered`, `is_hadr_enabled`.
  - `databases`: one joined row per database, as the single shipped statement returns it: state, recovery model,
    log reuse wait, `size_mb`, `volume_free_mb`, `log_used_pct`, `full_backup_at` / `diff_backup_at` /
    `log_backup_at` (NULL = never). There is no separate backups table.
  - Privileges: `server_roles`, `server_permissions`, `privilege_databases` (online databases), and the
    per-database `db_roles` / `db_permissions`. Those two answer with the current database's rows only
    (`DB_NAME()`: LOGIN7's database or the last `USE [x];`). Role checks are ints 1 / 0, as on the server.
  - Column types are inferred: bool → BIT, int → BIGINT, float → FLOAT, datetime → DATETIME, else NVARCHAR(4000).
  - A table `{"error": (number, class, message)}` is a version error, not a violation. Example: `host` before 2017
    → 208.
  - The shipped texts come with `mssql_instance.yaml` (S5-05).
- **Shipped catalog.** `mssql_catalog(stub)` (`backend/tests/conftest_tds.py`) registers every variant of every
  `mssql_instance` query (`<id>`, `<id>#1`, …), the privilege reads and the connection test's own `about` /
  `host` texts. One table can answer several texts: `add_statement(id, text, columns, table=...)`.
  `catalog_query_ids()` lists the catalog statements received, in order (the read-only proof).
- **Topologies.** `TdsStub(topology=...)`:
  - `standalone`, the default;
  - `ag_replica`: `is_hadr_enabled` 1, availability group `QA-AG1` with two replicas, `qa_app` in it, and
    listener `qa-ag1-listener.example.test`;
  - `fci`: `is_clustered` 1, `machine_name` `QA-SQLFCI`.
- **Other requests.** TRANS begin / commit / rollback (so `autocommit=False` works) and ATTENTION (DONE with the
  attention bit) are answered. RPC and other packet types → violation.

## Faults

`stub.set_fault(name, *args, address=None, **kw)`; `address` limits a fault to one listen address; `clear_faults()`.

| Fault | Effect |
|---|---|
| `routing`, `to=(host, port)` | LOGINACK plus a routing ENVCHANGE (type 20). **pytds 1.17.1 follows it by itself**: it connects by name and sends LOGIN7 with the password again (see below) |
| `encrypt_not_sup` | PRELOGIN answer `ENCRYPT_NOT_SUP`; a client that goes on sends LOGIN7 in clear (`login7.encrypted: false`) |
| `encrypt_off` | PRELOGIN answer `ENCRYPT_OFF` (TLS for LOGIN7 only if the client also says off) |
| `strict_only` | see TDS 8 above |
| `login_failed`, `number=18456, state=1, message=None` | LOGIN7 answered with that error |
| `hang`, `stage`, `seconds=None` | no answer at `prelogin` / `tls` / `login` / `batch` until `seconds` or `stop()` |
| `drop_after_prelogin`, `answer=False` | close after reading PRELOGIN: without an answer (a failed connect: the next address is tried) or after it (`answer=True`: that server's answer, no other address) |
| `tls_cert`, `variant` | `wrong_ca`, `wrong_name`, `expired` |
| `slow_query`, `seconds` | catalog statements answer late |
| `lock_timeout` | catalog statements fail with 1222 |

## Request log

`stub.log` is a list of dicts `{t, conn, addr, stage, …}`. `addr` is the listen address the client reached; one stub
can listen on several 127.0.0.x addresses on one port, which is the next-address fixture.

| Stage | Fields |
|---|---|
| `connect` | `peer` — one per TCP accept |
| `prelogin` | `encrypted`, `client_encryption` (`on` / `off` / `not_sup` / `req`) |
| `tls_done` / `tls_failed` | `mode` (`tds7` / `strict`), `version`, `cert` (variant), `cert_sha256`, `alpn`, `server_name` (SNI) / `error` |
| `login7` | `encrypted`, `has_password`, `user`, `tds_version`, `option_flags1/2/3`, `type_flags`, `readonly_intent` (ApplicationIntent bit), `integrated_security`, `database`, `server_name`, `app_name`, `host_name`, `language`, `sspi_len` |
| `login_ack` / `login_failed` / `routing_sent` | `database` / `number`, `state` / `to` |
| `batch` | `kind` (`session` + `lock_timeout_ms`, `use` + `database`, `catalog` + `query_id`), `digest` |
| `sspi` | `seq` (0 = in LOGIN7), `packet_type` (16 / 17), `packet`, `mechanism` (`ntlm`, `krb5`, `spnego-krb5`, …), `length`, `spn`, NTLM `user` / `domain` |
| `sspi_done` / `sspi_failed` | `mechanism`, `initiator`, `spn`, `rounds`, `final_token` / `mechanism`, `error`, `spn`, `rounds` |
| `trans`, `attention`, `violation`, `hang`, `close` | `request` / — / `what`, `digest` / `at` / `reason` |
| `stub_error` | `error`: a bug in the stub, logged instead of a crashed thread (the connection is closed) |

Helpers:
- `entries(stage=None, addr=None)`, `stages(conn=None)`;
- `wait_for(stage, count=1, timeout=5, addr=None)`: server threads log after the client returns, e.g. `close`;
- `login7_with_password(addr=None)`, `violations`, `batches`, `info()` (the READY facts).

## pytds 1.17.1 facts found with the stub (test_infra_tds_sim.py)

- **Routing.** On a routing ENVCHANGE, `pytds/__init__.py:459-491` closes the caller's socket, opens its own to the
  route target by name (no egress check) and sends LOGIN7 with the password again. S5-02 must refuse before that
  (`routing_refused`).
- **Retry.** `disable_connect_retry=True` does not disable pytds's retry wrapper; it gives the first attempt the whole
  `login_timeout`. A login error other than 18456 / 18486 / 18487 / 18488 / 18452 (e.g. 18470, 4060) is swallowed:
  pytds sleeps out the rest of the timeout and raises a bare `TimeoutError` with the server error in `__cause__`.
  With `sock=` there is no second LOGIN7.
- **validate_host.** With pyOpenSSL 26.4, `validate_host=True` crashes with `AttributeError: 'X509' object has no
  attribute 'get_extension'` whenever the certificate CN is not the host name (SAN-only match). This happens after
  the handshake and before LOGIN7. The name check belongs in the product's own verify callback (§ IT.10.3).

## Run

    PW=$(python3 -c 'import secrets; print(secrets.token_urlsafe(18))')
    printf '%s\n' "$PW" | backend/.venv/bin/python tests/sim/tds/tds_stub.py --password-stdin --version 2022 \
        [--user netmon-test] [--host 127.0.0.1]... [--port 0] [--server-name sql.example.test] \
        [--profile readonly] [--statements FILE] [--fault NAME[=JSON]]... [--state-dir DIR] [--log FILE]

**No password is stored in the repository.** The caller generates one per run and pipes it in on stdin (at least 12
characters). The pytest fixtures generate it with `secrets.token_urlsafe` and hand it over as `stub.password`.

`READY {"host", "addresses", "port", "server_name", "ca_file", "cert_sha256", "version", "profile", "username",
"login": "per_run", "synthetic": true, "product_version", "state_dir"}`. `--log` writes the request log as JSON
lines on exit.

Further options (browser E2E: `tests/e2e/lib/tdsSim.ts`):
- `--mssql-catalog` answers the product's shipped statements (`tds_mssql.py`; run with the backend's interpreter).
- `--topology standalone|ag_replica|fci` and `--instance-name NAME` shape the instance.
- `--capture FILE` serves a `netmon infra-capture` file of a `db` binding (S5-Q4). Its tables replace the fixture's,
  and its product version is announced in PRELOGIN / LOGINACK.
- `--control` serves a control API on 127.0.0.1 (plain HTTP, never the TDS port, nothing secret; READY
  `control_url`):
  - `GET /log`: entries, violations and catalog query ids;
  - `POST /tables {"name", "rows"}`;
  - `POST /fault {"name", "address"?, "kw"?}`;
  - `DELETE /fault`.

`--statements` takes `{query_id: {"text": ..., "columns": [...]}}`. With `--server-name localhost` and `--user sa`
the stub stands in for the nightly server of the `NETMON_TEST_MSSQL_*` contract, which is how
`test_infra_sql_mssql_server.py` was checked before its first nightly run.

## SharePoint instances ([infra-S7] S7-Q2)

`fixtures/sharepoint_{se,2019,2016}.json` (written by `build_sharepoint.py`, `--check`, from the synthetic farms in
`tests/sim/winrm/sharepoint/farm.py`) are `netmon-capture/1` documents of a `db` binding: serve one with
`tds_sim_factory(capture=sharepoint_tds("se"))` (`backend/tests/conftest_sharepoint.py`) or `--capture FILE`. They
hold the `mssql_instance` answers (`about`, `databases`, the read-only privilege reads) of an instance with
`SharePoint_Config`, `SharePoint_AdminContent_<guid>`, `WSS_Content_*` / `SP_Content_*` (and plain `WSS_Content` on
2016) and the service-application databases (search, managed metadata, secure store, app management, BDC, usage,
state, user profile). `content_dbs` / `service_dbs` / `other_dbs` name what the farm's `content_dbs` view must show
and not show. QA-SQLSP-16 is shared with another application (`QA_ContentArchive`, `qa_hr_app`): the default
`content_db_pattern` `(?i)content` matches `QA_ContentArchive` too (owner item 33). On SE, `WSS_Content_Legacy` is
over 200 GB (owner item 34) and `SP_Content_Portal` is `RECOVERY_PENDING`.

**Database-context rule** (additive): `TdsStub(allowed_contexts=[...])`, `--allowed-context DB` (repeatable), or a
capture document's `allowed_contexts` (the SharePoint fixtures: `["master", "msdb"]`). A LOGIN7 database, a
`USE [x];` or a catalog statement in a context outside the list is a `violation` log entry and a `stub.violations`
item `{conn, addr, what: "database context", via: "login database" | "use" | "statement", database, query_id?}`;
it is still answered. Without the list (every other stub) nothing changes; `info()` / READY gain
`allowed_contexts` (null).

## Not yet

- SSPI with SPNEGO carrying NTLM, and channel bindings.
- The SQL Browser (UDP 1434): with S5-02's `browser.py`.
- The shipped catalog texts: with S5-05.
