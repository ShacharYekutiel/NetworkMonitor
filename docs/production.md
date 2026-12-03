# Production (GitOps)

One Ubuntu server, Docker, no Kubernetes. The server's desired state is the folder
`deploy/production/` on `main`; the server pulls it and applies it. Operator guide (Hebrew):
[deploy/production/README.md](../deploy/production/README.md).

## Architecture

```
 GitHub (private)                                   Production server (Ubuntu)
 ───────────────                                    ──────────────────────────
 tag vX.Y.Z ─► release.yml ─► ghcr.io image :X.Y.Z   netmon-gitops.timer (every 2 min)
                    │                                    │
                    └─► PR "Deploy vX.Y.Z" ──merge──► main ◄── git fetch (/opt/netmon, read-only token)
                        (release.env only)               │
                                                         ▼ deploy/production/ changed?
                                                     sync.sh: validate ─► pg_dump ─► pull ─► up -d
                                                         ─► health (containers + https /api/health)
                                                         ─► fail: roll back containers, mark change bad
   browser ─► 443 Caddy (internal-CA cert) ─► netmon:8080 ─► TimescaleDB   (80 ─► 443 redirect)
```

- **Single repo.** The server clones this repo to `/opt/netmon` with a fine-grained token
  (Contents: read-only) and logs in to ghcr.io with a classic token (read:packages). Tokens live
  only on the server, in `/etc/netmon-gitops/` (root, 0600).
- **Only `deploy/production/` deploys.** `sync.sh` compares the git tree of `deploy/production/`
  on `origin/main` with the deployed one; code-only merges never trigger a deploy.
- **Pinned image.** `deploy/production/release.env` holds `NETMON_VERSION` and
  `NETMON_IMAGE=ghcr.io/shacharyekutiel/networkmonitor:X.Y.Z[@sha256:…]`.
  `ops/check-release.sh` (CI and server) rejects anything else. `:latest` is moved both by
  `image.yml` (every push to `main`) and `release.yml` (tags), so production never uses it.
- **Safety.** A `pg_dump` is taken before every image change (migrations are forward-only; from 1.4.1 on, an
  image started on a database a newer release migrated starts without migrating, so the container rollback works).
  A failed deploy rolls the containers back to the previous good revision and marks the change
  bad until a new change lands; the database is never restored automatically
  (`ops/restore.sh` is manual). Daily backups at 02:17 (DB + app data volume, 14 days).
- **Behind Caddy** the app runs with `NETMON_TRUST_PROXY=true` and `NETMON_COOKIE_SECURE=true`;
  `NETMON_TEST_MODE` is forced off. The app container is not published; Caddy terminates TLS with
  the certificate from the organisation's internal CA (`ops/make-csr.sh`, `ops/install-cert.sh`).

## Release procedure

1. Merge the work to `main` (CI green).
2. Tag: `git tag vX.Y.Z && git push origin vX.Y.Z`.
3. `release.yml` publishes `ghcr.io/shacharyekutiel/networkmonitor:X.Y.Z` (multi-arch), the GitHub
   release, and opens the PR **"Deploy vX.Y.Z to production"** (branch `release/bump-vX.Y.Z`)
   changing only `deploy/production/release.env` (version + digest).
   - Needs Settings → Actions → General → "Allow GitHub Actions to create and approve pull
     requests"; otherwise the job prints a link to open the PR by hand (the release still succeeds).
   - Set the repository variable `PRODUCTION_BUMP_PR=false` to disable the job.
   - PRs created with `GITHUB_TOKEN` do not trigger workflows: the bump job validates
     `release.env` and `compose config` itself, and `production.yml` runs again on the push to
     `main` (close/reopen the PR to run it on the PR).
4. Review and merge the PR. The server deploys within ~2 minutes; follow it with
   `journalctl -u netmon-gitops -f` or `ops/status.sh`.
5. Rollback: `git revert` the bump commit (PR + merge). If the new version already migrated the
   database, also restore the `pre-deploy-<rev>-<ts>.dump` with `ops/restore.sh`. A change that moves the db image
   (TimescaleDB) has its own steps: see "[1.5.1] Upgrade and rollback".

Changes to `compose.yaml`, `config/`, `caddy/` or `ops/` follow the same path (PR → merge →
deploy). `.github/workflows/production.yml` validates every PR touching `deploy/production/`
(shellcheck, release.env, compose config, `caddy validate`, systemd units, sync logic tests).

## Health endpoint

`GET https://<fqdn>/api/health` is public and answers **only** `{"status": "ok"}` (200) or
`{"status": "fail"}` (503, database unreachable). `sync.sh` (`wait_healthy`: 2xx **and** `"status": "ok"`), the
`netmon` container healthcheck (`urlopen`, any non-2xx fails) and external uptime monitors only need that.
Version, uptime, poller, receiver (`ingest`), Kerberos and assistant states and `test_mode` are at
`GET /api/health/details`, which needs a signed-in user or an API token (any role).

- **`ops/status.sh`** prints the public answer and, when the root-only file `/etc/netmon-gitops/status-token`
  (0600) exists, the details too (and the *Assistant* state taken from them). Put a **viewer** API token in it
  (UI: *API tokens*, role *Viewer*, choose an expiry): `sudo install -m 0600 /dev/stdin /etc/netmon-gitops/status-token`
  and paste the token, then Ctrl-D. The token goes to curl on stdin, never on a command line. Without the file the
  script says the details are not shown.
- **External monitoring** that parsed the old body (version, `database`, `ingest`, …) must either check only
  the HTTP code / `status`, or call `/api/health/details` with `Authorization: Bearer <viewer token>`.
  A monitor that matched `"degraded"` must now treat HTTP 503 / `"fail"` as down.

## Traps, syslog and Active Directory (phase 2b-3)

All 2b-3 features are **off** after the upgrade and are turned on in the UI (*Settings → Features*); none of
them needs a server change or a deploy. Operator details (Hebrew), device examples and commands:
[deploy/production/README.md](../deploy/production/README.md#snmp-traps-ו-syslog-שלב-2b-3).

- **Ports.** `compose.yaml` publishes `162:1162/udp` (traps), `514:1514/udp` and `514:1514/tcp` (syslog) on the
  `netmon` service and sets `NETMON_TRAP_PORT=1162`, `NETMON_SYSLOG_PORT=1514`, `NETMON_SYSLOG_TCP_PORT=1514`
  (the image defaults are the same; the app stays non-root, uid 10001). The receivers open their sockets only
  while the feature is ON (`/api/health/details` → `ingest`, *Settings → Features* status line).
- **Sender IP.** Published ports use iptables DNAT, which keeps the source address of external senders, so
  messages are attributed by IP. Traffic from the Docker host itself goes through `docker-proxy` and arrives from
  the bridge gateway (`172.x.0.1`): test from another machine. Docker Desktop (Windows/macOS) never keeps the
  sender IP (the UI then shows a NAT warning); it is not used in production.
- **UDP conntrack.** A sender that kept sending while the container was replaced can keep a stale conntrack
  entry. `ops/sync.sh` runs `conntrack -D -p udp --dport 162` / `514` (best effort, when the `conntrack` package
  is installed — `bootstrap.sh` installs it) after a deploy or drift repair that recreated the `netmon` container.
- **Firewall.** ufw does **not** filter Docker-published ports (Docker's `FORWARD`/`DOCKER` chains run first).
  Restrict senders in the `DOCKER-USER` chain on the *original* port, e.g.
  `iptables -I DOCKER-USER -p udp -m conntrack --ctstate DNAT --ctdir ORIGINAL --ctorigdstport 514 ! -s 10.0.0.0/8 -j DROP`.
  `ops/ingest-firewall.sh` (optional, not applied automatically) maintains a `NETMON-INGEST` chain from
  `/etc/netmon-gitops/ingest-allow.conf`; `netmon-ingest-firewall.service` (installed, not enabled) re-applies it
  at boot and Docker restarts. `--ctstate DNAT` keeps the app's outgoing SIEM forwarding to remote port 514
  unaffected. The app's ignore list is a second layer.
- **Conflicts.** `ss -lunpt '( sport = :162 or sport = :514 )'` must show only `docker-proxy` (no `snmptrapd`,
  no rsyslog `imudp`/`imtcp` on 514). `ops/status.sh` shows the listeners and the sender filter.
- **Disk.** Syslog at `warning` from ~30 switches ≈ 1 msg/s ≈ 75 MB/day (≈ 2.2 GB for the default 30 days);
  `informational` everywhere is ~10× that.
- **Active Directory (LDAPS).** The DC certificate is verified against the same trust set as HTTPS: the image's
  OS store, certifi and `/etc/netmon-gitops/ca/` (mounted as `/etc/netmon/certs`, the default
  `NETMON_EXTRA_CA_DIR`). The corporate root CA installed by `bootstrap.sh` is enough; DC names in the settings
  must match their certificates. `ldap3` is a regular dependency of the image.
- **pg_trgm** (log text search) ships with the TimescaleDB image; the app creates the extension at startup
  (`/api/health/details` → `"trgm": true`).

### Syslog flood protection — behaviour change on upgrade (migration `0018`)

Two protections are **ON by default, also after an upgrade** (*Settings → Traps & syslog → Syslog flood
protection*, each with its current value and an explanation; turning one off restores the old behaviour):

- **Deduplication** (`syslog_dedup_enabled`, window `syslog_dedup_window_s` = 60 s): identical messages (same
  source, program, MSGID, severity and text) within 60 s of the first one are stored as **one row** with
  `repeat_count` / `last_seen`; the Logs page shows `×37`. Histograms and totals count messages. Anything that
  reads `syslog_messages` directly must take `repeat_count` into account.
- **Per-source rate limit** (`syslog_rate_limit_enabled`, `syslog_rate_limit_per_min` = 3000): above 3000 new rows
  per minute from one source the excess is not stored; it is counted (`dropped.source_rate_limit`, per source in
  *Logs → Flood protection*) and a system event says so at most once an hour per source. A healthy device never
  comes close (the noisiest device in the owner's network sends ~59 rows/min); it is a storm guard.

**Filter rules** (drop, or keep only the newest N per source) are empty after the upgrade and change nothing until
an operator adds one (*Logs → Flood protection*, with the top talkers of the last 24 h and a one-click "Create
rule"). Cleaning already-stored rows is only ever offered, with the exact count, and runs in batches. Event rules
and SIEM forwarding still see every message. Migration `0018` adds three columns with constant defaults (no table
rewrite) and one empty partial index; a rollback to the previous image keeps working on the migrated database
(its INSERT leaves the new columns at their defaults); `netmon migrate --to 0016` removes them.

### Interface sensor event noise — behaviour change on upgrade (1.7.0, migration `0020`)

Two protections of the **event log** are **ON by default, also after an upgrade** (*Settings → General → Sensor
event noise*; turning one off restores the old behaviour and shows what it held back):

- **Record a change only after it holds** (`sensor_event_debounce_enabled`, `sensor_event_debounce_polls` = 1,
  `sensor_event_debounce_min_s` = 0): a status change of a polled sensor (ping, interface, SNMP, HTTP, …) appears in
  the event log once the next check confirmed it (one check interval later), with its real time. A change back
  before that (one failed poll that recovers on the next poll) leaves no row in the log.
- **Collapse flapping sensors** (`sensor_event_flap_enabled`; `flap_threshold` 5 changes within `flap_window_min`
  10 min, settled after `flap_quiet_min` 15 min — the same definition as port flapping): further changes of a
  flapping sensor are counted in one "flapping" event instead of a row each; when it settles the log ends in the
  sensor's real status.

**Not changed:** the sensor's current status (real time), and **alerts** — they are sent exactly as before (a rule's
`delay_s` and the port-flapping hold-down are still what keep blips out of notifications). Every change is still
stored: *Events → Show hidden changes* shows them, and *Events → Noisiest sensors* lists the sensors with the most
changes (the access ports to leave out). Reports and availability use every change. Anything that reads the
`events` table directly sees the new `noise` column (NULL = shown).

**Important ports only.** Before, a port with a critical interface sensor always counted as important for
link-down / flapping alerts, so after a template created sensors on all ports, every port could be important. The
criteria are now a choice (*Settings → General → Important ports*: uplinks, LAGs, trunks, IRF ports, a description
pattern, and per port "important / not important" in the port card). **An upgraded install keeps the old rule**
(`important_port_criteria` includes `critical_sensor`, written by migration `0020`), so no alert silently stops; the
card shows a notice — clear "Ports with a critical interface sensor" to alert on uplinks / trunks / LAGs only. A new
install starts without it.

**Apply template** has a port filter (VLAN include / exclude, description, port mode, LLDP/CDP neighbour) with a
count of the ports that will / will not get sensors; the default choice is still "Important ports".

Migration `0020` adds five NULL columns to `events` (no rewrite), two empty partial indexes, the table
`port_importance_overrides` and, on an existing install, the settings row above. Rollback: the previous image works
on the migrated database (hidden rows show as ordinary rows there); `netmon migrate --to 0019` removes everything
(flapping rows deleted).

**Per sensor / device / group (migration `0021`).** Each protection can also be set to *Inherit* / *On* / *Off* for a
single sensor, a device or a group (sensor and device forms, group form, *Noisiest sensors → Protection…*, the
sensor bulk bar), and the debounce values too; the first level that decides wins (sensor → device → group → parent
groups → *Settings*). The sensor / device / group page shows the effective value and where it comes from when it is
not the global setting. Migration `0021` adds four columns to `groups`, `devices` and `sensors` (`inherit` / NULL:
no rewrite, every sensor keeps following *Settings* after the upgrade); `netmon migrate --to 0020` removes them.

## Phase 3: flows, config backup, SSO, reports, chat acknowledge

Everything new is **off** after the upgrade and is turned on in *Settings → Features*. The only server-side items are
the flow ports (already in `compose.yaml`), the Caddy short-name redirect (in `caddy/Caddyfile`), the outbound proxy
for the app (`/etc/netmon-gitops/app.env`, server only) and NTP. Operator guide (Hebrew):
[deploy/production/README.md](../deploy/production/README.md#שלב-3-flows-גיבוי-קונפיגורציה-sso).

### Flow ports
- `compose.yaml` publishes `2055:2055/udp` (NetFlow v5/v9 + IPFIX), `4739:4739/udp` (IPFIX) and `6343:6343/udp`
  (sFlow v5) and sets `NETMON_NETFLOW_PORT` / `NETMON_IPFIX_PORT` / `NETMON_SFLOW_PORT` to the same values (the image
  defaults). All are > 1024, so there is no remapping and the non-root app binds them directly. Nothing listens until
  *Flows* is ON (`/api/health/details` → `ingest.netflow|ipfix|sflow`).
- Source-IP preservation, the Docker-host test caveat (`172.x.0.1`) and the Docker Desktop caveat of the traps/syslog
  section apply unchanged. NetFlow/IPFIX exporters are identified by their UDP source address, sFlow by the agent
  address in the datagram; unknown exporters are listed in the UI and dropped until accepted.
- **Conntrack.** Exporters send every few seconds from one fixed source port, so a stale entry after a container
  replacement would never expire. `ops/sync.sh` now flushes UDP 162, 514, 2055, 4739 and 6343 after a deploy or drift
  repair that recreated `netmon`.
- **Firewall.** `ops/ingest-firewall.sh` (optional) covers the three flow ports with the same allow list
  (`/etc/netmon-gitops/ingest-allow.conf` = device networks). `ops/status.sh` shows the flow listeners, the sender
  filter, the database size with the flow tables (≈ 0.4 GB per busy exporter at the default retention) and the
  NTP state.
- **Outbound only:** config backup connects to the devices on TCP 22; no inbound port.

### Caddy: one canonical name
`https://netmonitor` (short name) now **redirects** to `https://<NETMON_FQDN>` instead of serving the app: the Kerberos
SPN exists for the FQDN only, and SSO, the session cookie and the Origin check must use one host. The certificate
keeps both SANs (`make-csr.sh` is unchanged), so the redirect shows no warning. No SSO directive is needed: Caddy's
`reverse_proxy` passes `Authorization: Negotiate` and `WWW-Authenticate` through; the OIDC callback is under `/api`;
`/noc` and `/ack` are SPA routes (their tokens are in URL fragments, and Caddy has no access log).

### Kerberos SSO (AD administrator, once)
1. DNS: `netmonitor.example.net` must be an **A record** (with a CNAME, Chrome/Edge request a ticket for the target).
2. Service account, e.g. `svc-netmon-http`: password never expires, *This account supports Kerberos AES 256 bit
   encryption* checked, no other rights.
3. On a domain controller (elevated prompt):
   ```
   setspn -S HTTP/netmonitor.example.net EXAMPLE\svc-netmon-http
   ktpass /princ HTTP/netmonitor.example.net@EXAMPLE.NET /mapuser EXAMPLE\svc-netmon-http /crypto AES256-SHA1 /ptype KRB5_NT_PRINCIPAL /pass <new password> /out netmon-http.keytab
   ```
   `ktpass` sets that password on the account and maps the principal, so the AES salt in the keytab matches AD.
   Check with `setspn -L EXAMPLE\svc-netmon-http` (exactly one `HTTP/netmonitor.example.net`; `setspn -X` finds
   duplicates). Only the FQDN gets an SPN.
4. Upload `netmon-http.keytab` in *Settings → Single sign-on → Kerberos*; the principal must be listed with etype 18
   (aes256-cts). Then **delete the file** (it is equivalent to the account's password).
5. Browsers (GPO): `https://netmonitor.example.net` in the **Local intranet** zone (*Site to Zone Assignment List*,
   value `1`; used by Edge and Chrome on Windows), or the Chrome/Edge policy `AuthServerAllowlist =
   netmonitor.example.net`. Firefox: `network.negotiate-auth.trusted-uris`.
6. Server time: NTP to the domain controllers (skew > 5 min breaks Kerberos):
   ```bash
   sudo mkdir -p /etc/systemd/timesyncd.conf.d
   printf '[Time]\nNTP=dc1.example.net dc2.example.net\n' | sudo tee /etc/systemd/timesyncd.conf.d/netmon.conf
   sudo systemctl restart systemd-timesyncd && timedatectl timesync-status
   ```
7. *Active Directory* (`ldap`, 2b-3) must be ON and configured: SSO users get their role from the same AD groups.

**Keytab handling.** Nothing is stored on the host: the keytab is uploaded through the UI (≤ 64 KiB, admin only),
stored AES-GCM-encrypted in the database (covered by the daily DB backup) and written to
`/data/run/http.keytab` (0600, inside the `netmon-data` volume) only while *Kerberos SSO* is ON; `/data/run/`
(keytab, generated `krb5.conf`, replay cache) is recreated at start and is not needed in a restore. Rotation: run
`ktpass` again with a new password (the kvno increases) and upload the new keytab; the UI warns when only RC4 keys
(etype 23) are present. The image ships MIT krb5 (`libgssapi-krb5-2`) and python-gssapi; no `/etc/krb5.conf` is used.

### Entra ID (only if *Sign in with Microsoft* is wanted)
App registration (single tenant), platform **Web**, redirect URI
`https://netmonitor.example.net/api/auth/oidc/callback`; a client secret (enter its expiry date in the UI, which warns
30 days before); app roles `NetMon.Admin` / `NetMon.Viewer` assigned to users/groups in *Enterprise applications*;
token configuration: optional claims `email`, `preferred_username`. The proxy must allow
`login.microsoftonline.com`.

### Outbound proxy for the app
httpx (Telegram, Teams, OIDC, webhooks, reports) honours `HTTPS_PROXY` / `NO_PROXY` from
`/etc/netmon-gitops/app.env` (host file, never in git); SSH, SNMP, flows and LDAP never use a proxy. `bootstrap.sh`
creates `app.env` only once (a new server also gets the internal domain, e.g. `.example.net`, in `NO_PROXY`). On the
existing server edit it by hand:
```
HTTPS_PROXY=http://<proxy>:<port>
HTTP_PROXY=http://<proxy>:<port>
NO_PROXY=localhost,127.0.0.1,::1,db,netmon,proxy,.example.net,<internal webhook targets>
```
then `cd /opt/netmon/deploy/production && sudo docker compose --env-file release.env up -d netmon` (recreates the
container with the new environment). The proxy must allow **long requests (≥ 70 s)** to `api.telegram.org`
(Telegram long polling for *Chat acknowledge*); if it cuts them, lower *Telegram poll timeout* (10–50 s, default 50)
in the settings.

### Database growth and backups
Config versions ≈ 30 MB for 30 devices × 100 versions; flows ≈ 0.4 GB per busy exporter (raw 24 h, minutes 48 h,
hourly 30 d); reports ≈ 200 KB per run; `known_macs` ≈ 200 B per MAC. The daily backup (DB dump + data volume)
covers config versions, flows, reports and the encrypted keytab; nothing new has to be added to it.

## Phase 3b: "Ask the network" assistant (Amazon Bedrock)

Contract: [architecture.md § 14.9](architecture.md#149-deployment-3b) (and § 14.2, § 14.6). Hebrew step-by-step
guide for the owner: [deploy/production/README.md](../deploy/production/README.md) ("עוזר AI").

**Everything is OFF after the upgrade.** Nothing changes on the server unless the owner configures it: no new
container, image package, inbound port or volume. What the server side adds:

| File | Purpose |
|---|---|
| `ops/assistant-net.sh` | `check`: DNS, address class (private/public), direct-vs-proxy decision (same NO_PROXY rules as the app) and reachability for the Bedrock / Roles Anywhere / KB / control-plane hosts and any VPC endpoint name. `no-proxy [--restart] ENTRY…`: adds entries to `NO_PROXY` in `app.env` once. |
| `ops/status.sh` | New section *Assistant*: state from `/api/health/details` (needs the optional `status-token`, see *Health endpoint*), proxy and whether `*.vpce.amazonaws.com` bypasses it, optional certificate host files (expiry, key mode). The *Time* section now also mentions AWS signing (5 min skew). |
| `aws/*.json` | IAM templates with placeholders: `bedrock-invoke-policy.json`, `bedrock-knowledge-base-policy.json` (only with a KB), `bedrock-list-models-policy.json` (optional *List models* button), `rolesanywhere-trust-policy.json`, `vpc-endpoint-policy.json`. |
| `aws/render-policies.py` | Fills the templates (stdlib only, runs on a Windows admin PC too): `python3 render-policies.py --account 111122223333 --region us-east-1 --profile us.anthropic.<model> [--light-profile …] [--trust-anchor-id …] [--kb-id …]` → `./out/*.json`. |
| `compose.yaml` | Read-only mount `/etc/netmon-gitops/aws` → `/etc/netmon/aws` (only used when the certificate is kept as host files). |
| `bootstrap.sh` | A new server's `app.env` gets `.vpce.amazonaws.com` in `NO_PROXY`; creates `/etc/netmon-gitops/aws`. |

Native installers: `deploy/linux/install.sh --https-proxy …` and `deploy/windows/install.ps1 -HttpsProxy …` now
always add `.vpce.amazonaws.com` to the service's `NO_PROXY`; add private regional names with `--no-proxy` /
`-NoProxy`.

Order of work: (1) region and inference profile → (2) network → (3) IAM Roles Anywhere (or (4) an access key) →
(5) optional Knowledge Base → *Settings → Assistant* → **Test connection** → bottom switch ON → (6) caps.

### 1. Region and inference profile

In il-central-1, Claude models are offered only through the **global** cross-region inference profile. Two
supported setups:

| | **A. us-east-1 + `us.` profile (recommended)** | **B. il-central-1 + `global.` profile** |
|---|---|---|
| Where prompts are processed | Only in the US regions listed in the profile | Any commercial AWS region worldwide |
| App settings | Region `us-east-1`, model `us.anthropic.<model>` | Region `il-central-1`, model `global.anthropic.<model>` |
| Network from the office | Needs a path to us-east-1 (Direct Connect gateway, TGW peering, or the public endpoint via the proxy; § 2) | VPC endpoint in the existing il-central-1 VPC that Direct Connect already reaches (simplest) |
| Latency | +~150 ms per round trip Israel ↔ us-east-1 — negligible next to model time (seconds) | Lowest to the endpoint; the model may still run far away |
| Policy | Clear data geography (US) for the security team | Requires accepting "anywhere"; region-restricting SCPs must allow global inference |
| Price | AWS pricing page for the US profile | AWS pricing page for the global profile (AWS has priced global profiles differently from geographic ones — compare) |

Either way: Bedrock does not keep prompts by default (§ 6), the AWS bill and CloudWatch metrics are in the source
region, and the setting can be changed later (new Test required).

**Enable model access** (once per AWS account, in the chosen source region): Bedrock console → switch to the region
→ *Model catalog* → *Anthropic* → choose a current Claude model → if asked, submit the Anthropic **use-case form**
and/or *Request model access* (the console flow has changed over time: in newer consoles serverless models are
enabled on first use, but Anthropic models still need the one-time use-case form). An organisation SCP or an IAM
deny on `aws-marketplace:*` subscription actions can block the first use — the AWS admin does this step with
an admin role.

**Find the inference profile ID:** Bedrock console → *Infer* → *Cross-region inference* (in some console versions:
*Inference profiles*) → the *System-defined* tab → the row for the chosen Claude model with the `us.` (A) or
`global.` (B) prefix → copy **Inference profile ID** (e.g. `us.anthropic.claude-<model>-v1:0`) and keep the
**ARN** for the policy. CLI alternative:

```bash
aws bedrock list-inference-profiles --region us-east-1 \
  --query "inferenceProfileSummaries[?contains(inferenceProfileId,'anthropic')].[inferenceProfileId,status]" --output table
```

Optional *light model* (`model_id_light`): a cheaper Claude model's profile from the same list, used for background
features (alert notes, correlation, digest, report summaries). Calling the bare model ID instead of the profile ID
fails with "on-demand throughput isn't supported" (shown as `bedrock_model_invalid`).

**SCPs:** cross-region inference is evaluated in the destination regions too. If the organisation restricts regions
with `aws:RequestedRegion`, the AWS admin must allow the regions of the `us.` profile (A) or follow the AWS
documentation for global inference profiles (B) — check *Bedrock → Cross-region inference → prerequisites* in the
current AWS docs.

### 2. Network

| Host (per chosen region `<r>`) | Needed for |
|---|---|
| `bedrock-runtime.<r>.amazonaws.com` (or its VPC endpoint name) | always (Converse / ConverseStream) |
| `rolesanywhere.<r>.amazonaws.com` (or VPC endpoint) | IAM Roles Anywhere (`CreateSession`) |
| `bedrock-agent-runtime.<r>.amazonaws.com` | only with the Knowledge Base |
| `bedrock.<r>.amazonaws.com` | only for the optional *List models* button |

All HTTPS/443 outbound from the server; nothing inbound. **Clock:** SigV4 rejects requests with > 5 min skew — NTP
to the DCs (already needed by Kerberos; `status.sh` → *Time*).

**VPC interface endpoints (recommended).** In the region of the endpoint you call (A: us-east-1, B: il-central-1),
VPC console → *Endpoints* → *Create endpoint* → *AWS services* → `com.amazonaws.<r>.bedrock-runtime` (plus
`com.amazonaws.<r>.rolesanywhere` when offered in that region and Roles Anywhere should stay private, plus
`com.amazonaws.<r>.bedrock-agent-runtime` for a KB) → subnets in two AZs → **security group: inbound TCP 443 from
the office server's address** (`/32`; add office ranges only if other hosts need it) → policy: *Custom*, paste
`aws/vpc-endpoint-policy.json` (filled; limits the endpoint to the NetMonitor role/user). Private DNS: see below.

**Reaching us-east-1 from the office (setup A).** Direct Connect lands in the owner's il-central-1 network today.
Options, in order of preference:
1. **Direct Connect gateway (global) → us-east-1.** A DX gateway is not tied to a region: associate the existing DX
   gateway (if Direct Connect uses a transit VIF: with a Transit Gateway in us-east-1; if it uses a private VIF:
   with the virtual private gateway of a us-east-1 VPC) and add the us-east-1 VPC CIDR to the association's
   *allowed prefixes*. The office router learns the prefix over BGP; traffic goes DX location → AWS backbone →
   us-east-1. A DX gateway does not route between the VPCs/TGWs associated with it — that is not needed here (only
   office ↔ us-east-1). CIDRs must not overlap.
2. **Transit Gateway inter-region peering.** Peer the il-central-1 TGW (already reached over DX) with a us-east-1
   TGW; add static routes on both TGW route tables (peering attachments have no route propagation) for the us-east-1
   VPC CIDR and the office ranges, and advertise the us-east-1 CIDR to the office over DX. Inter-region data
   transfer is charged per GB (small for text).
3. **Public endpoint through the corporate proxy** (no AWS network work): leave *Endpoint URL* empty, *Proxy: from
   environment* (or *custom*), and allow `bedrock-runtime.us-east-1.amazonaws.com` and
   `rolesanywhere.<r>.amazonaws.com` on the proxy. Traffic is TLS end to end and SigV4-signed; the proxy must not
   buffer streamed responses (Test warns `stream_buffered`). A Direct Connect *public VIF*, if one exists, also
   reaches the public endpoints.

VPC peering is **not** an option for office traffic (not transitive).

**DNS.** Prefer the **endpoint-specific name** from the endpoint's *Details* tab
(`vpce-0abc…-xyz.bedrock-runtime.<r>.vpce.amazonaws.com`) as the app's *Endpoint URL* (`https://…`, no path): it
resolves in public DNS to the endpoint's private IPs, so no DNS change is needed. Only if the regional name
(`bedrock-runtime.<r>.amazonaws.com`) must resolve privately: enable *private DNS* on the endpoint, create a Route 53
Resolver **inbound endpoint** in that VPC and an AD DNS **conditional forwarder** for that exact name to it (a
forwarder for all of `amazonaws.com` would break other AWS access). Same for `rolesanywhere`.

**Proxy / NO_PROXY.** With a proxy in `app.env`, a VPC endpoint name must bypass it (otherwise the request goes to
the internet, or fails because the proxy cannot resolve it). Either choose *Proxy: direct* in *Settings → Assistant*
(affects only the assistant's AWS calls) or keep *from environment* and:

```bash
sudo /opt/netmon/deploy/production/ops/assistant-net.sh no-proxy --restart .vpce.amazonaws.com
# regional names that resolve privately (private DNS), e.g.:
sudo /opt/netmon/deploy/production/ops/assistant-net.sh no-proxy --restart bedrock-runtime.il-central-1.amazonaws.com rolesanywhere.il-central-1.amazonaws.com
# verify routing and reachability (read-only):
sudo /opt/netmon/deploy/production/ops/assistant-net.sh check --region us-east-1 --host vpce-0abc…-xyz.bedrock-runtime.us-east-1.vpce.amazonaws.com
```

New servers get `.vpce.amazonaws.com` in `NO_PROXY` from `bootstrap.sh`. The app's *Test connection* shows the host,
`via: direct|proxy …`, the address class (`private` expected over DX) and warns `vpce_via_proxy`.

### 3. IAM Roles Anywhere (recommended)

The server gets **temporary** AWS credentials (default 1 h) with an X.509 certificate from the internal PKI; no
long-lived secret exists. Create everything in one region where Roles Anywhere is available (normally the Bedrock
region of § 1; check that IAM Roles Anywhere is offered there) — that is the app's *Roles Anywhere region*.

1. **Trust anchor.** PKI admin exports the **issuing CA** certificate *Example-PKI-SERV-CA* as Base-64 (PEM) (CA
   console → CA properties → *View certificate* → *Copy to file* → Base-64, or `certutil -ca.cert serv-ca.cer` and
   `certutil -encode`). AWS admin: IAM Roles Anywhere → *Create a trust anchor* → name `example-pki-serv-ca` →
   *External certificate bundle* → paste the PEM. (If PKI-ROOT-CA is used as the anchor instead, the issuing CA must
   be uploaded as the chain in the app.) Before the CA certificate itself is renewed, add the new CA certificate to
   the bundle so both are trusted during the change-over.
2. **Revocation (CRL).** Roles Anywhere does **not** download CRLs from the CDP. Import the CA's CRL and refresh it
   on the CA's publication schedule (e.g. a scheduled task on the CA or an admin host):
   ```bash
   aws rolesanywhere import-crl --region <ra-region> --name example-pki-serv-ca --enabled \
     --crl-data fileb://Example-PKI-SERV-CA.crl --trust-anchor-arn <trust-anchor-arn>
   aws rolesanywhere update-crl --region <ra-region> --crl-id <crl-id> --crl-data fileb://Example-PKI-SERV-CA.crl
   ```
   (`certutil -CRL` publishes; the `.crl` is DER.) Without CRL import, rely on short certificate lifetimes; the
   emergency stop is *Disable* on the profile or trust anchor.
3. **Role** `netmon-bedrock`: IAM → Roles → *Create role* → *Custom trust policy* → paste the filled
   `aws/rolesanywhere-trust-policy.json`. It trusts only `rolesanywhere.amazonaws.com`, only through this trust
   anchor (`aws:SourceArn`) and only for a certificate with subject `CN=netmonitor.example.net` issued by
   `CN=Example-PKI-SERV-CA` (`aws:PrincipalTag/x509Subject/CN`, `…/x509Issuer/CN`; confirm both values on the issued
certificate with `openssl x509 -in netmonitor.cer -noout -subject -issuer` and adjust the template if they differ). Permissions: add an inline
   policy from the filled `aws/bedrock-invoke-policy.json`; add `aws/bedrock-knowledge-base-policy.json` **only** if
   a Knowledge Base is used and `aws/bedrock-list-models-policy.json` only for the optional *List models* button.
   - Converse and ConverseStream are authorised by `bedrock:InvokeModel` and `bedrock:InvokeModelWithResponseStream`
     (there is no separate `bedrock:Converse` IAM action); nothing else is granted (no `bedrock:*`, no write, no
     `iam:*`).
   - The first statement allows the chosen inference profile(s); the second allows the underlying foundation model
     in **any** region (a cross-region profile routes to several regions; `*` also matches the region-less ARN used
     by `global.` profiles) **only** when the call comes through those profiles (`bedrock:InferenceProfileArn`).
   - Role *Maximum session duration* ≥ the app's session duration (default 3600 s).
   - **[1.4.1] The CN in the trust policy must equal the subject CN of the issued certificate, character for
     character.** The role is assumed only when `aws:PrincipalTag/x509Subject/CN` matches; any difference (short
     name instead of the FQDN, another host name, a CN the CA rewrote from the template) fails with
     *AccessDenied* on `CreateSession` although the certificate itself is valid. Read the CN from the **issued**
     certificate, not from the request:
     ```
     openssl x509 -in netmonitor.cer -noout -subject -issuer     # Linux; add -inform der for a DER file
     certutil -dump netmonitor.cer                                # Windows: the "Subject:" and "Issuer:" lines
     ```
     and render the policy with exactly that value: `render-policies.py … --cert-cn <subject CN>
     --trust-anchor-id <id or ARN>`. The script accepts the trust anchor as the bare id **or** as the full ARN from
     the console (it checks the ARN's region and account against `--ra-region` / `--account` and stops on a
     mismatch), rejects a value that is not a plain CN (`CN=…`, several RDNs, wildcards) and prints the CN and the
     trust anchor ARN the rendered policy expects.
4. **Profile:** IAM Roles Anywhere → *Create a profile* → name `netmonitor` → role `netmon-bedrock` → session
   duration 1 h (must be ≥ the app's setting) → no session policy needed. Note the three ARNs (trust anchor,
   profile, role).
5. **Certificate (CSR generated in the app).** *Settings → Assistant* → auth mode *IAM Roles Anywhere* →
   **Create CSR**: the app generates the private key (it never leaves the server; stored encrypted in the DB) and
   offers `netmonitor.csr` with subject `CN=netmonitor.example.net`. The PKI admin issues it from a template with:
   key usage *Digital Signature*; EKU **Client Authentication**; subject *supplied in the request*; RSA ≥ 2048 or ECDSA
   P-256/P-384; SHA-256; validity 1 year (≤ 2). E.g. duplicate the *Computer* template as `NetMonBedrockClient`
   (Compatibility ≥ 2008, *Extensions → Application Policies* = Client Authentication only, *Subject Name* = Supply
   in the request), publish it, then:
   ```
   certreq -submit -config "<ca-host>\Example-PKI-SERV-CA" -attrib "CertificateTemplate:NetMonBedrockClient" netmonitor.csr netmonitor.cer
   ```
   [1.4.1] `CertificateTemplate:` takes the **template name** (the *Template name* field on the template's
   *General* tab, no spaces, e.g. `NetMonBedrockClient`), **not** the *Template display name* (e.g. "NetMon Bedrock
   Client"); with the display name `certreq` answers *The requested certificate template is not supported by this
   CA*. `certutil -CATemplates -config "<ca-host>\Example-PKI-SERV-CA"` lists the names the CA offers.

   The certificate card in *Settings → Assistant* has **two modes**:
   - **Generate a CSR** (this step, recommended): the private key is created on the server and stays there. After
     the CA has signed the request, upload **only the issued certificate** (`netmonitor.cer`, plus the chain when
     the anchor is the root). There is no private key to upload — the key field is not shown in this mode, and a
     certificate that does not belong to the pending request's key is refused.
   - **Upload certificate and key**: for a key pair created elsewhere (`.pfx`, or PEM certificate + private key).
     Use it only when the CSR flow is not possible.
   Upload `netmonitor.cer` (PEM or DER; plus the issuing CA as chain only when the anchor is the root) in the same
   form → the app checks that it matches the key and shows subject, issuer, expiry. Alternatives: upload a `.pfx`
   exported from AD CS, or host files (`NETMON_AWS_RA_CERT_FILE` / `_KEY_FILE` / `_CHAIN_FILE` in `app.env` pointing
   to `/etc/netmon/aws/…`; host folder `/etc/netmon-gitops/aws/`, key `0600` owned by uid `10001`).
6. **In the app:** region, Roles Anywhere region, trust anchor / profile / role ARNs, model ID (§ 1), Endpoint URL
   and Roles Anywhere endpoint (§ 2, empty = public), proxy mode → **Test connection** → the bottom switch.
7. **Rotation.** The app warns 30 days before expiry (UI, a daily `system` event, `status.sh` for host files):
   *Create CSR* again (new key) → issue → upload → Test. Nothing changes in AWS while the CN and the issuing CA
   stay the same. Revoke the old certificate on the CA after the switch (and refresh the CRL in AWS).

### 4. Alternative: static access key

Only if Roles Anywhere is not possible. IAM → Users → `netmon-bedrock-key`, **no console access**, inline policy =
the same filled `aws/bedrock-invoke-policy.json` (+ KB policy if used). *Security credentials* → *Create access key*
→ *Application running outside AWS*. In the app: auth mode *Access key*, the key ID, the secret (write-only,
encrypted) and the creation date (reminder at 90 days). Rotate every 90 days: create the second key → enter it →
Test → *Deactivate* the old key → delete it a week later. Optional extra guard: an IAM condition on
`aws:SourceVpce` (VPC endpoint) or `aws:SourceIp` (public endpoint via the proxy's egress address). Add the user's
ARN to the VPC endpoint policy if one is used.

### 5. Knowledge Base (optional, feature `ai_knowledge`)

1. S3 bucket in the **same region** as Bedrock (block public access, SSE-S3 or SSE-KMS) with the runbooks /
   procedures (PDF, DOCX, HTML, MD, TXT). **No secrets in the documents** — passages are shown to admins and sent
   to the model.
2. Bedrock → *Knowledge Bases* → *Create* → S3 data source → a **multilingual** embeddings model (Hebrew + English)
   → vector store (compare the options' fixed monthly minimum before choosing) → *Sync*; schedule re-syncs or sync
   after changing documents.
3. Copy the **Knowledge Base ID**; render the policies with `--kb-id` and attach
   `bedrock-knowledge-base-policy.json` to the role/user (`bedrock:Retrieve` on that KB only).
4. Network: a `com.amazonaws.<r>.bedrock-agent-runtime` VPC endpoint (or allow
   `bedrock-agent-runtime.<r>.amazonaws.com` on the proxy).
5. *Settings → Assistant → Knowledge Base*: KB ID, endpoint → **Test** → bottom switch.

### 6. Cost, the monthly cap, data handling

- Cost = input tokens × input price + output tokens × output price (+ cache read/write). A typical question uses
  ≈ 6 000–20 000 input tokens over 2–4 model calls and 300–900 output tokens; with *illustrative* prices of 3 / 15 USD
  per million input / output tokens that is ≈ 0.03 USD per question, ≈ 1 USD per day for 30 questions.
- In the app (*Settings → Assistant → Usage and caps*): enter the **prices** of the chosen model and profile from
  the AWS Bedrock pricing page (USD per million tokens; the app ships no prices), then set the **monthly cost cap in
  USD** (e.g. 50). The token cap (default 5 M/month), per-admin daily questions (50) and the background stop
  (80 %: background AI features stop first, interactive use stops at 100 %) apply as well. Without prices only the
  token cap works.
- Second guard in AWS: *AWS Budgets* → cost budget filtered on the Amazon Bedrock service with an e-mail alert at
  80 % / 100 %. Compare the app's usage page with Cost Explorer after a few days.
- **Data handling — for the organisation's security team to verify** against the current AWS service terms, the AWS
  DPA and the account's settings (the app makes no compliance statement): according to AWS documentation at the
  time of writing, Amazon Bedrock does not store prompts and completions by default, does not use them to train
  models and does not share them with the model provider; inference runs in the source region or in the regions of
  the chosen cross-region profile (`us.`: US regions; `global.`: any commercial region); **model invocation
  logging** is an account-level opt-in (*Bedrock → Settings*) that, if enabled, writes prompts and answers to the
  account's CloudWatch Logs / S3. What NetMonitor sends and redacts: architecture.md § 14.6.1.

### Troubleshooting (assistant)

| Test step / code | Check |
|---|---|
| `endpoint` fails, `aws_network` | `assistant-net.sh check …`; VPC endpoint SG allows 443 from the server; route over DX; `NO_PROXY` / *Proxy: direct*; corporate CA in `/etc/netmon-gitops/ca` if the proxy inspects TLS. |
| `vpce_via_proxy` warning | `assistant-net.sh no-proxy --restart .vpce.amazonaws.com` or *Proxy: direct*. |
| `rolesanywhere_failed` "Untrusted certificate" | Trust anchor holds the issuing CA? Chain uploaded when the anchor is the root? CRL marks it revoked? |
| `rolesanywhere_failed` "Unable to assume role" | Trust policy CN / issuer CN / trust-anchor ARN; profile lists the role; session duration ≤ profile/role maximum. |
| `aws_clock_skew` | NTP (`status.sh` → Time). |
| `bedrock_model_access` | Model access / Anthropic use-case form in that region (§ 1). |
| `bedrock_model_invalid` | Use the inference **profile** ID (`us.…` / `global.…`), not the bare model ID; profile exists in that region. |
| `bedrock_access_denied` | Policy ARNs (region, account, profile ID, foundation-model ID); VPC endpoint policy; SCPs for cross-region inference. |
| `stream_buffered` warning | The proxy buffers responses — use a VPC endpoint with *Proxy: direct*, or a proxy exception. |

## Alert severity (feature `alert_severity`)

**Off** after the upgrade; turned on in *Settings → Features* ("Alert severity"). No server change, no port, no
deploy step; migration `0015` only adds nullable columns. While off nothing changes (messages, rule matching, API
fields). When on, every active problem and every new event gets one of five severities — critical > major >
minor > warning > info:

- **Default classification** (*Settings → General → Alert severity*, every row editable, "Reset to defaults"): down + impact
  critical → critical, down + impact warning → major, down + impact none → minor, warning → warning, recoveries and
  other informational changes → info.
- **Per sensor**: an optional severity for the down state and one for the warning state (sensor page or the
  multi-select bar, like *impact*). **Trap / syslog rules**: an optional severity per rule.
- **Notification rules** can be limited to some severities (empty = all, the behaviour before). Email, Telegram and
  Teams messages show a *Severity* row; webhook payloads get a `severity` key (existing keys unchanged).
- A severity is stored when the problem starts; editing the classification later re-classifies **active** problems
  only (audit log `sensor.severity`), history keeps its values. Problems that started before the feature was turned
  on are classified when it is turned on; their history stays without a severity.

Contract: [api.md § Alert severity](api.md#severity-alert-severity).

## [1.9.0] Upgrade and rollback (read before deploying)

1.9.0 = 1.8.1 (section below) + **shared AWS connections** (phase 4, PR 4-0a): the AWS authentication of the
assistant moves to *Settings → AWS*, where any number of connections can be kept (one is the default), and the
assistant can reach Bedrock through **one role hop** (`sts:AssumeRole` into another account, e.g. Roles Anywhere in
a network account → the Bedrock account). Design: [architecture.md § 15.1](architecture.md#spec-4-0a) (release notes
§ 15.1.17); tables: data-model.md § [4] "AWS connections"; API: api.md § [4] "Shared AWS connections". The upgrade
is from **1.8.1** (`alembic_version` `0030`); an older install (1.8.0 at `0024`–`0027`, or earlier) goes straight to
1.9.0, which runs the earlier migrations first — including 1.8.1's `0028`–`0030`, so read the
[1.8.1 section](#181-upgrade-and-rollback-security-hardening) too (setup token, egress filter, unknown senders). No new
feature toggle, no new container, port or host change.

**Migration number (provisional).** The AWS connections migration is `0033_phase4_aws_connections` in this build. The
number is **provisional**: `0031` / `0032` are held by other lines that are not merged yet, and the final number is
assigned when 1.9.0 is merged into `main`. Where this section says `0033`, read the number of the
`*_phase4_aws_connections.py` file in the image you deploy (`ls backend/netmon/migrations/versions` in the release, or
`alembic_version` after the upgrade).

**What changes on upgrade.** Nothing to do before deploying. The gitops deploy takes its
`pre-deploy-<rev>-<ts>.dump` first, as always. At the first start 1.9.0 runs migration `0033_phase4_aws_connections`
(provisional number, see above):

- it creates the table `aws_connections`; when the assistant settings hold any AWS authentication (Roles Anywhere
  ARNs or certificate, a pending CSR, an access key, or the default chain), it adds the connection **"Default"**
  from them — the encrypted secrets (secret access key, session token, the certificate's private key, the CSR key)
  are copied **as they are** (same `secret.key`, same encryption context), the Roles Anywhere endpoint becomes an
  endpoint override, the proxy settings move to the connection — and points the assistant at it, used directly.
  The assistant keeps answering; nothing has to be entered again. Without any AWS authentication no connection is
  created (the assistant stays "not configured", as before).
- the assistant's old authentication keys are **kept** in its settings (for the rollback, below) and mirrored from
  "Default" while the assistant uses "Default" directly.

What the admin sees: a new tab *Settings → AWS* (list, editor, certificate card with CSR / PKCS#7 upload and copy
between connections, *Expected IAM policies*, *Test* per hop with hints that name the value to fix); on *Settings →
Assistant* the authentication fields and the certificate card are replaced by the card *AWS access* (connection,
*Use the connection directly* / *Assume a role* with role ARN and ExternalId / *Another role of the same Roles
Anywhere profile*). Changing the connection or the access while the assistant is ON needs a passing *Test* first
(as every connection change of the assistant); *Set as default* while the ON assistant uses "the default connection"
also runs a Test first. API changes: `GET /api/assistant/settings` no longer returns the authentication fields
(they are under `GET /api/aws/connections`); sending one of them to `PUT /api/assistant/settings`, `/test` or `/models`
answers `422 validation_error` "moved to Settings → AWS"; `/api/assistant/cert*` are removed (the certificate is
`/api/aws/connections/{id}/cert*`); `GET /api/assistant/status` gains `aws` (the live chain, no secrets). API tokens
cannot reach `/api/aws/*` (session only, like `/api/assistant*`). `netmon secrets rekey` re-encrypts the connection
secrets too.

Network: nothing new while the assistant uses a connection directly. A role hop needs `sts.<region>.amazonaws.com`
(through the proxy, or an interface VPC endpoint entered as endpoint override `(sts, <region>)` of the connection).
Every AWS request (Bedrock, STS, Roles Anywhere) goes through the egress filter of 1.4.1 / 1.8.1 at connection
time, as the SMTP / AD / SIEM / Telegram targets of 1.8.1 do: interface VPC endpoints on private addresses keep
working; link-local / cloud-metadata targets are refused (loopback is not an allowed endpoint outside the test lab).
In 1.8.x the assistant's Bedrock endpoint was checked only when it was saved and tested.

**Verify** after the deploy: `sudo ./ops/status.sh` (1.9.0, healthy; `alembic_version` `0033` — the provisional number, see above); *Settings → AWS*
lists "Default" (Default tag, used by the assistant); its *Test* is green (`identity` may warn `sts_unreachable` when
STS is not reachable — harmless while nothing uses a hop); the assistant answers a question.

**Rollback to 1.8.1.** Revert only `release.env` as for the earlier releases. 1.8.1 starts on the migrated database
without migrating (one WARNING "The database is at migration 0033, which this version does not know … Starting
without migrating") and reads the assistant's **old authentication keys** (1.8.1 reads them exactly as 1.8.0 did):

- while the assistant uses **"Default" directly**, every change made in 1.9.0 to "Default" (keys, certificate, CSR,
  proxy, Roles Anywhere endpoint, region) was written to those keys in the same transaction (the legacy mirror), so
  1.8.1's assistant works with the current setup;
- once the assistant was moved to **another connection or to a role hop**, the mirror stops and 1.8.1 finds the
  **last mirrored state** — the old setup (e.g. Roles Anywhere in the Bedrock account), which works only as long as
  those AWS resources still exist (do not remove the old trust anchor / profile / role while a rollback may be
  needed — architecture § 15.1.9, step 7). The other connections are invisible to 1.8.1;
- alerts, polling and everything else are not affected by any of this.

As with every rollback onto a newer schema, 1.8.1 skips its start-up secrets synchronisation ([1.4.2]) while the
database is at `0033`, and `netmon secrets` of 1.8.1 refuses ("this version does not know" the revision). Nothing of
1.8.1's own state is touched by 1.9.0 (its secrets stay encrypted only, its settings rows keep their values), so the
1.8.1 behaviour after the rollback is the one described in its section below. Deploying 1.9.0 again later continues
on the same data.

Removing the 1.9.0 schema is optional and only possible **with the 1.9.0 image**, app stopped, **before** the revert:
```bash
cd /opt/netmon/deploy/production
sudo systemctl stop netmon-gitops.timer
sudo docker compose --env-file release.env stop netmon
sudo docker compose --env-file release.env run --rm --no-deps netmon migrate --to 0030
# merge the revert of "Deploy v1.9.0 to production", then:
sudo systemctl start netmon-gitops.timer                    # deploys 1.8.1
```
`--to 0030` removes `connection_id` / `access` from the assistant settings and drops `aws_connections`; the old keys
(the mirror) stay, so 1.8.1's assistant works as described above and the schema is exactly the 1.8.1 schema. It is
**refused** while a connection other than the migrated "Default" exists or the assistant uses another connection or a
hop ("P4-1 downgrade refused …"): move the assistant back to "Default" / *Use the connection directly* and delete the
other connections first, or set `NETMON_FORCE_DOWNGRADE=1` (`-e NETMON_FORCE_DOWNGRADE=1` on the `run`) to drop them
anyway — the assistant then has the last mirrored setup. Going further back is the 1.8.1 / 1.8.0 rollback below, done
with the 1.9.0 image (`--to 0024` passes through `0030`). To go back to the pre-upgrade data instead, restore the
`pre-deploy-<rev>-<ts>.dump` with `ops/restore.sh`.

**Owner acceptance on real AWS** (cannot be verified in CI or the E2E lab, which use the STS / Roles Anywhere /
Bedrock mocks; full text: architecture § 15.1.12). Layout: Roles Anywhere in the network account → `sts:AssumeRole`
into the Bedrock account, reached from the 1.8.x layout (Roles Anywhere in the Bedrock account) without downtime.

| # | Check | Pass when |
|---|---|---|
| A1 | Deploy 1.9.0 | the assistant answers without any admin action; *Settings → AWS* shows "Default" (Roles Anywhere, Bedrock account); its Test is green (`identity` may warn `sts_unreachable` — note it) |
| A2 | *Expected IAM policies* of "Default" | the trust policy shown matches the one in the Bedrock account (trust anchor ARN once; CN equals the certificate CN) |
| A3 | Add "Network account" (copy certificate, new ARNs), Test | `credentials` and `identity` green, account = network account |
| A4 | Assistant → *AWS access* → "Network account", *Assume a role*, Bedrock role ARN, ExternalId; Test; Save; ask | steps `credentials`, `identity`, `hop`, `hop_identity`, `endpoint`, `converse` green; the answer arrives; status shows the chain |
| A5 | Wait 65 minutes, ask again | the answer arrives; status shows a refreshed hop (`last_refresh` < 60 min, new `expires_at`) |
| A6 | Negative (restore after each): remove `sts:SetSourceIdentity` from the Bedrock role trust policy; a wrong ExternalId; remove `sts:AssumeRole` from the base role's permissions | the Test fails at `hop` each time, with the hints `set_source_identity`; `external_id` / `trust_policy`; `caller_policy` and the concrete ARNs |
| A7 | Record the working policies | the Bedrock role trust policy has **no** `sts:TagSession` and the hop works; `aws:SourceIdentity` equals `CN=<certificate CN>` |
| A8 | *Set as default* "Network account"; after some days delete "Default" | the assistant is unaffected |
| A9 | (optional, after A8, before removing the old AWS resources) container rollback drill to 1.8.1 on a test machine with a copy of the database | 1.8.1 starts and its assistant answers with the old Bedrock-account setup |

## [1.8.1] Upgrade and rollback (security hardening)

Full list of behaviour changes, defaults and off switches: [release-notes-1.8.1-security.md](release-notes-1.8.1-security.md).

- **Migration `0028`** (no schema change, seconds): an existing installation keeps storing syslog / traps from unknown
  sources; *Allow targets on this server (loopback)* is turned on when the SMTP server, an AD server or a SIEM target
  is on this server (logged); the plaintext copies of encrypted secrets are removed.
- **Deploy.** As usual (the pre-deploy dump is taken because the app image changes). No new environment variable is
  needed in `compose.yaml`: the defaults apply (`NETMON_MAX_BODY_BYTES` 2 MiB; the setup token only matters before the
  first administrator exists: [First administrator](#first-administrator-setup-token-181)).
- **Verify.** `sudo ./ops/status.sh` (1.8.1, healthy); in `docker compose logs netmon` no "blocked by the egress
  filter" warning, or only for targets you expect; *Send test email*, the AD test and the SIEM test once.
- **Rollback to 1.8.0: fully reversible** by reverting `release.env` only. 1.8.0 starts on the 0028 database without
  migrating and reads the encrypted secrets and the settings rows as 1.8.1 left them (stored unknown-source policy,
  loopback setting). A rollback further back than 1.4.2 needs `netmon secrets restore-plaintext` first.

### First administrator (setup token) [1.8.1]

An existing server is not affected (its administrator exists; no token is created). On a **new** server the setup page at `https://<fqdn>/` asks for a one-time setup token until the first
administrator exists. The app creates it at startup, prints it once in its log and stores it in `/data/setup-token`
in the `netmon-data` volume (owner-only, deleted after the setup). `bootstrap.sh` prints these commands at the end:

```bash
cd /opt/netmon/deploy/production
sudo docker compose --env-file release.env exec netmon cat /data/setup-token
# or: the log line "Initial setup is waiting for its first administrator"
sudo docker compose --env-file release.env logs netmon | grep 'setup token'
```

Automated (unattended) server builds preset it instead: `NETMON_SETUP_TOKEN=<value>` (letters, digits and
`. _ ~ + / = -`, at most 256 characters, e.g. from `openssl rand -hex 24`) in `/etc/netmon-gitops/app.env` before the
first deploy (`bootstrap.sh` keeps an existing `app.env`); a preset token is neither printed nor written to the file.
The script that creates the administrator sends it as `setup_token` in `POST /api/setup` (api.md § [1.8.1]). Remove
the line once the administrator exists. `NETMON_SETUP_TOKEN_REQUIRED=0` turns the protection off (not recommended).

## [1.8.0] Upgrade and rollback (read before deploying)

1.8.0 = 1.7.0 (section below) + per-device alert grouping with pending-notification visibility, and "existing
problems" when an alert rule is created or enabled. Design: `docs/alert-grouping.md`, `docs/alert-existing-problems.md`;
semantics: `docs/data-model.md` § [grouping] / [existing]; API: `docs/api.md` § [grouping] / [existing]. The upgrade
is from **1.7.0** (`alembic_version` `0022`); an install on an older release can go straight to 1.8.0, which then runs
the earlier releases' migrations first (see their sections).

**What changes on upgrade.** Nothing to do before deploying. The gitops deploy takes its
`pre-deploy-<rev>-<ts>.dump` first, as always. At the first start 1.8.0 runs migrations `0023` and `0024` (plain DDL;
every new column is NULL or has a constant default: no table rewrite, also on a large `events` table; the new CHECK
constraints of `events`, `alert_state`, `alert_rules`, `groups` and `devices` are validated with one scan of each table
during the start). `0023_alert_grouping` adds two tables (`device_incidents`, `device_incident_members`), columns, the
event kinds `alert_grouped` / `notification_held` (every 1.7.0 kind, including `sensor_flapping`, is kept) and a trigger
on `events` (a held-notification row follows the 1.7.0 visibility of its status change). `0024_rule_existing_problems`
adds the table `alert_rule_existing_actions`. **No settings row is written**, so an upgraded install runs with the code
defaults:

- **Grouping ON** (`alert_grouping_enabled` = true), N = 3 sensors, collection window W = 30 s, silent-join limit
  A = 24 h, mode Wait, every group / device override *Inherit*, every rule's grouping mode *Default*.
- On a device with at least 3 enabled, non-paused sensors **every first problem message is sent 30 s later than in
  1.7.0** (after the rule's delay), also when only one sensor fails; when 3 or more sensors are due within those 30 s
  each channel gets **one** device message (webhook `event: "device.incident"`, a new event type: an integration that
  only understands `sensor.*` must be adapted, or the device / group set to Off). Later failures on that device (within
  24 h) join silently; at most one "no longer answers" update, one "partially recovered" and one "device recovered" per
  incident; escalations and reminders become one per channel for the device.
- Problems already notified before the upgrade finish individually; rows still waiting for their rule delay are
  grouped normally when due. Devices with fewer than 3 sensors send exactly as before.
- All devices: sensors with a held notification show "Notification held …" (API `pending_notification`) and the event
  log gains `notification_held` lines (`alert_hold_events_enabled` = on) and `alert_grouped` lines; email and Telegram
  messages sent after a port-flapping hold carry "(after flapping)" as Teams already did. The device page shows an
  *Alert grouping* card (one line while the device overrides nothing; *Show all options* opens every value and where
  it comes from).
- **Existing problems.** Creating an alert rule, or enabling a disabled one, now opens a dialog when sensors the rule
  covers are already down / warning: *Do nothing* (default, nothing recorded), *Send one summary* (one message per
  channel), or *Notify them as new problems* (the normal engine path, grouping included). The confirmation step shows
  the exact messages per channel; more than 20 messages to one channel need an explicit tick. Nothing is sent without
  that choice, so existing rules and automation that create rules through the API behave as in 1.7.0.
- "Same event, same channel → once" across rules (a global and a sensor rule on one channel) is now decided from the
  stored alert state, so it also holds when the second rule's message falls due after a restart (1.7.0 could send it
  twice then).
- **Configuration backup: alert on the first failure.** `config_backup_fail_threshold` now defaults to **1** (was 2).
  An upgraded install that never saved the setting now raises the `backup_failed` condition (and alerts) on the
  first failed attempt; an install that saved a value keeps it. Settings → Configuration backup.
- **Configuration backup: one report per run** (`config_backup_run_report`, ON by default, also after an upgrade).
  The failures of a scheduled backup pass (or of a manual run over several devices) are announced in one message per
  rule and channel ("Configuration backup failed on 7 of 120 devices", grouped by reason) when the run ends, instead
  of one message per device; the recoveries of a later run likewise ("backup is OK again on N devices"). A run's
  report waits at most until the later of its last device's due time and the queue time, plus one backup timeout
  and 5 minutes. Turn the setting off for the 1.7.0 behaviour (one message per device). Migration `0027` (table
  `config_backup_runs`, `alert_state.backup_run_id`); its downgrade sends held notifications one by one.
- **Notification send log** (migration `0026`): every delivery attempt and every decision not to send is logged
  (Notifications → Send log, admins); kept 30 days (`notification_log_retention_days`).

Nothing in 1.8.0 talks to a monitored device. The UI preferences of 1.7.0 stay in the account; 1.8.0 adds none (its
new tables remember column order and widths in the account like every other table).

**How to turn each part off** (no restart needed; admin):

| Goal | Where |
|---|---|
| Exactly the previous sending everywhere | *Settings → Alerts → Alert grouping* → "Group alerts per device" off (`PUT /api/settings {"alert_grouping_enabled": false}`). Collecting incidents are released at once (individual messages); incidents already notified run to their end. |
| Off for some devices / groups | group or device form → Alert grouping → Off (`"alert_grouping": {"grouping": "off"}`), inherited below a group |
| No extra wait for a rule's first alert | alert rule → Grouping: Immediate (`"grouping_mode": "immediate"`) |
| No wait at all | collection window 0 (global, group or device) |
| No `notification_held` lines | "Record held notifications in the event log" off (`alert_hold_events_enabled: false`); the UI indicator stays |
| No existing-problems messages | choose *Do nothing* (the default) in the dialog; there is no setting |

**Verify** after the deploy: `sudo ./ops/status.sh` (1.8.0, healthy; `alembic_version` `0024`); `GET /api/settings`
shows the six `alert_grouping_*` / `alert_hold_events_enabled` keys with the defaults above; *Alerts → Device incidents*
opens.

**Rollback to 1.7.0.** Revert only `release.env` as for the earlier releases. 1.7.0 starts on the migrated database
without migrating (one WARNING "The database is at migration 0024, which this version does not know … Starting
without migrating") and works on it: its INSERTs leave the new columns at their defaults and it never reads them or
the new tables. **Caveat — held rows:** rows that were **held for a collection window at the moment of the rollback**
have `due_at = NULL` and are not sent by 1.7.0 until their sensor changes again. To release them, run the schema
downgrade below (it sets `due_at = now()` for them first, so 1.7.0 sends them), or, without it, run
`UPDATE alert_state SET due_at = now() WHERE incident_hold` once. Device incidents and existing-problem actions recorded
under 1.8.0 are not visible in 1.7.0. As with every rollback onto a newer schema, 1.7.0 skips its start-up secrets
synchronisation ([1.4.2]) while the database is at `0024`. Deploying 1.8.0 again later continues on the same data.

Removing the 1.8.0 schema is optional and only possible **with the 1.8.0 image** (1.7.0 does not know `0023` /
`0024`: "No such revision"), with the app stopped, **before** the revert:
```bash
cd /opt/netmon/deploy/production
sudo systemctl stop netmon-gitops.timer                     # no drift repair while the app is stopped
sudo docker compose --env-file release.env stop netmon
sudo docker compose --env-file release.env run --rm --no-deps netmon migrate --to 0022
# merge the revert of "Deploy v1.8.0 to production", then:
sudo systemctl start netmon-gitops.timer                    # deploys 1.7.0
```
`--to 0022` drops `alert_rule_existing_actions` (`0024`, the history of existing-problem actions), then (`0023`)
releases held rows (`due_at = now()`), deletes the `alert_grouped` / `notification_held` events, restores the 1.7.0
event-kind check (with `sensor_flapping`), drops the trigger, the two incident tables, the new columns of `events`,
`alert_state`, `alert_rules`, `groups`, `devices`, and the six grouping settings rows; the schema is then exactly the
1.7.0 schema (`users.preferences` and the 1.7.0 noise tables are kept). Going further back is the 1.7.0 rollback below,
done with the 1.8.0 image (`--to 0019` passes through `0022`). To go back to the pre-upgrade data instead, restore the
`pre-deploy-<rev>-<ts>.dump` with `ops/restore.sh` (everything recorded since the deploy is lost).

## [1.7.0] Upgrade and rollback (read before deploying)

1.7.0 = 1.6.0 (connection profiles, section below) + interface sensor event noise (debounce, flapping collapse,
important-port criteria) and its per-sensor / device / group overrides. Details: "Interface sensor event noise —
behaviour change on upgrade" above. Also **[prefs]**: the UI view options are stored in the user's account instead of
each browser (below).

**What changes on upgrade** (from 1.6.0; an install still on 1.5.1 can go straight to 1.7.0, which then runs `0019` of
the connection profiles first, see its section below). Nothing to do before deploying. At the first start 1.7.0 runs
migrations `0020`, `0021` and `0022` (plain DDL with NULL / constant defaults: no table rewrite; the two new CHECK
constraints of `events` are validated with one scan of that table, under its lock, during the start; `0022` adds
`users.preferences jsonb NOT NULL DEFAULT '{}'`). The gitops deploy takes its `pre-deploy-<rev>-<ts>.dump` first, as
for every image change. The database image (TimescaleDB 2.32.1) is not changed by 1.7.0.

**Defaults: the same for new and upgraded installs** (code defaults in `netmon/services/settings.py`; no migration
writes them):
- `sensor_event_debounce_enabled` = on, `sensor_event_debounce_polls` = 1, `sensor_event_debounce_min_s` = 0: a
  status change of a polled sensor appears in the event log one check interval later, once the next check confirmed
  it; a one-poll blip leaves no visible row.
- `sensor_event_flap_enabled` = on (with the existing `flap_threshold` 5 / `flap_window_min` 10 /
  `flap_quiet_min` 15 of port flapping): further changes of a flapping sensor are counted in one "flapping" event.
- `important_port_description_pattern` = "" (off); no port marked important / not important.
- Overrides (migration `0021`): every group, device and sensor = *Inherit* (`noise_debounce` / `noise_flap` =
  `inherit`, values NULL), so every sensor follows *Settings* after the upgrade.

So the **event log** of an upgraded install changes at once (fewer rows; *Events → Show hidden changes* shows them
all). **Alerts do not change**: notifications, the sensor's current status, reports and availability use every change
exactly as before.

**Topology map: unmanaged neighbours hidden by default.** On *Map* the checkbox "Show unmanaged neighbours" (Hebrew
"הצגת שכנים לא מנוהלים") now starts **off**: on user-facing access switches it showed every PC. The choice is
remembered in the user's account (**[prefs]**, below; before: per browser, `localStorage` key
`netmon.topology.neighbors`): a new user starts with the neighbours hidden; a choice a browser already stored is
copied into the account the first time (if the account has none), so ticked stays ticked. Nothing is
deleted: ticking the box shows them again, and *Add link* still offers a neighbour as the second end while they are
hidden. A rollback to 1.6.0 brings back its default (shown) only for browsers that never stored a choice.

**Important ports: different for new and upgraded installs** (`important_port_criteria`):
- **Upgraded install**: migration `0020` writes `["uplink", "lag", "trunk", "irf", "critical_sensor"]` when the
  `settings` table already has a row (every install that has started once has at least `impact_backfill_version`).
  `critical_sensor` keeps the pre-upgrade link-down / port-flapping alert scope: a port with a `critical` interface
  sensor still counts as important, so **no link-down alert silently stops**. *Settings → General → Important ports*
  shows a notice; clearing "Ports with a critical interface sensor" is the operator's choice.
- **New install** (empty `settings` at migration time): no row is written, the code default
  `["uplink", "lag", "trunk", "irf"]` applies (without `critical_sensor`).
- A value saved later in *Settings* wins in both cases; the migration never overwrites an existing key.

**UI preferences follow the account (migration `0022`).** The theme, the topology map options (unmanaged
neighbours, stale links, traffic, group), the logs live tail, the sensor chart range, the ☰ menu (docked, tab), the
inventory tree's open nodes, the port list columns, the column order / widths of the data tables and the assistant
chat model are saved in the user's account and follow the user to every computer and browser (full list:
[api.md § [prefs]](api.md#prefs-account-ui-preferences)). What users see:
- Nothing is lost on upgrade: the first time a user opens a screen in a browser after the upgrade, that browser's
  old choice is copied into the account **only if the account has none yet**; after that the browser's old value is
  not used again. So the first browser a user opens decides; other browsers then show the same.
- The *unmanaged neighbours* option of the topology map is now **off by default** (see above; a user who had chosen
  it keeps it through the copy above).
- Viewers and Active Directory / single sign-on users have their own preferences too. Changing a preference writes no
  audit row. Kept per browser (not preferences): the sign-in session, the NOC screen and acknowledge-link tokens, and
  the last theme / language as a hint for the first paint and the login page.

**Verify** after the deploy: `sudo ./ops/status.sh` (1.7.0, healthy; `alembic_version` `0022`); in the app *Settings →
General → Sensor event noise* (both on) and *Important ports* (on an upgraded install "Ports with a critical interface
sensor" is ticked).

**Rollback to 1.6.0.** Revert only `release.env` (as in the 1.6.0 rollback (b) below). 1.6.0 starts on the migrated
database without migrating (one WARNING "The database is at migration 0022, which this version does not know …
Starting without migrating") and works on it: the new columns are NULL / have defaults and are ignored; connection
profiles and their assignments are untouched. What differs under 1.6.0: rows the event log hid (`events.noise` set)
and the `sensor_flapping` rows show as ordinary rows, and the important-port criteria and overrides have no effect
(1.6.0's own rule applies: critical interface sensor = important). The UI preferences go back to each browser's
localStorage (1.7.0 left the old browser values in place, so a browser shows what it showed before the upgrade;
choices made under 1.7.0 stay in the account and are not visible in 1.6.0). Deploying 1.7.0 again later continues on
the same data (no migration runs twice). As with every rollback onto a newer schema, 1.6.0 skips its start-up secrets
synchronisation ([1.4.2]) while the database is at `0022`.

Removing the 1.7.0 schema is optional and only possible **with the 1.7.0 image** (1.6.0 does not know `0020`–`0022`:
"No such revision"), with the app stopped, **before** the revert:
```bash
cd /opt/netmon/deploy/production
sudo systemctl stop netmon-gitops.timer                     # no drift repair while the app is stopped
sudo docker compose --env-file release.env stop netmon
sudo docker compose --env-file release.env run --rm --no-deps netmon migrate --to 0019
# merge the revert of "Deploy v1.7.0 to production", then:
sudo systemctl start netmon-gitops.timer                    # deploys 1.6.0
```
`--to 0019` drops `users.preferences` (`0022`, the saved UI preferences are lost), the overrides columns (`0021`), the
five `events` columns, the `sensor_flapping` rows, the table `port_importance_overrides` and the settings row
`important_port_criteria` (`0020`); the schema is then exactly the 1.6.0 schema (connection profiles kept;
`secret.key` is not needed for this step). Settings keys written by 1.7.0 (`sensor_event_*`,
`important_port_description_pattern`) stay in `settings` and are ignored by 1.6.0. Going further back to 1.5.1 is the
1.6.0 rollback below, done with the 1.7.0 image (`--to 0018` passes through `0019`). To go back to the pre-upgrade
data instead, restore the `pre-deploy-<rev>-<ts>.dump` with `ops/restore.sh` (everything recorded since the deploy is
lost).

## [1.6.0] Upgrade and rollback (connection profiles)

1.6.0 is deployed on top of 1.5.1 with the TimescaleDB 2.32.1 database image (the production state since the db
image change below). It changes neither the db image nor the TimescaleDB extension.

**What changes on upgrade.** Nothing to do before deploying. The app image changes, so `sync.sh` takes
`/var/backups/netmon/pre-deploy-<rev>-<ts>.dump` first (extension 2.32.1, restorable with the installed
`ops/restore.sh` without an image change). At its first start 1.6.0 runs one migration, `0018` → `0019`: it only
adds the tables `connection_profiles` / `connection_profile_assignments` and a few discovery columns; it changes no
stored value, so every group and device keeps exactly its SNMP / SSH credentials ("Manual" or "Inherit"), and every
poll is unchanged. Connection profiles have no feature toggle; only admins see *Settings → Connection profiles*.

**Verify** (`cd /opt/netmon/deploy/production` on the server): `sudo ./ops/status.sh` (1.6.0, healthy) and
```bash
sudo docker compose --env-file release.env exec -T db psql -X -U netmon -d netmon -Atc 'SELECT version_num FROM alembic_version'   # 0019
```

**After the upgrade: devices without working SNMP settings.** Create one SNMP profile (*Settings → Connection
profiles*), use *Test connection* against one of the devices, then choose it on the top-level group (*SNMP:
Profile*). Every device below that group that is on "Inherit" polls with it from its next poll; nothing has to be
restarted (step by step: [connection-profiles.md § How-to](connection-profiles.md#how-to-one-snmp-profile-for-a-group)).

**Behaviour change: discovery import saves no credentials by default.** The import's "save SNMP" / "save SSH" boxes
start unticked (owner decision), and an API client that omits `save_snmp` / `save_ssh` now gets "inherit from the
import group" (before 1.6.0 the SNMP credentials that answered were always stored on the device). The import page
says per host, and in a summary, when the group's inherited settings are not the ones that worked; scripts that
import through the API and relied on the old default must send `"save_snmp": true`.

**Operational note: SSH in discovery is opt-in.** A scan only tries SSH logins when SSH profiles or typed SSH
credentials are selected for it, only on hosts whose SSH port is open, one attempt per candidate (at most 4), and it
only logs in and disconnects. Failed logins can still lock accounts or raise security alerts on devices: choose
candidates deliberately.

**Rollback to 1.5.1** (owner decision Q1). Three ways, from the cleanest:
- **(a) Downgrade the schema, then revert `release.env`.** The downgrade copies every profile into the groups' /
  devices' own credentials (as "Manual"), so every device keeps working credentials under 1.5.1. It needs
  `/data/secret.key` (in the data volume, the container has it); it stops with an error and changes nothing when a
  profile secret cannot be decrypted.
  ```bash
  cd /opt/netmon/deploy/production
  sudo systemctl stop netmon-gitops.timer                    # no deploy in between
  sudo docker compose --env-file release.env stop netmon     # the server must be stopped
  sudo docker compose --env-file release.env run --rm --no-deps netmon migrate --to 0018   # 1.6.0 image
  # PR: git revert -m 1 <merge commit of "Deploy v1.6.0 to production">   (touches release.env only), merge
  sudo systemctl start netmon-gitops.timer                   # deploys 1.5.1 within ~2 minutes
  ```
- **(b) Revert only `release.env`** (as for 1.5.1). 1.5.1 starts on the `0019` database without migrating (log
  WARNING "…migrated by a newer release. Starting without migrating…") and ignores the new tables: a group / device
  that uses a profile behaves there as it did before the profile was chosen when it kept its earlier manual
  credentials (they are stored dormant), otherwise as "Inherit" — devices may then fall back to their group's or the
  built-in credentials (the devices that got their SNMP settings only from a profile stop polling) until 1.6.0 is
  back. Deploying 1.6.0 again restores every assignment. This is also what the automatic rollback of a failed
  1.6.0 deploy does (no profile exists yet at that moment, so nothing changes for any device).
- **(c) Restore the `pre-deploy-<rev>-<ts>.dump`** with `ops/restore.sh` (everything written since is lost), then
  revert `release.env`.

**`secret.key` and profiles.** Profile secrets are stored encrypted only (no plaintext copy, unlike the 1.4.2 copies
of group / device credentials). A database restored next to a different `/data/secret.key` shows the profile in
*Settings → Connection profiles* with "the stored secrets cannot be decrypted — enter them again", and every device
that gets its SNMP / SSH from it fails (SNMP: timeout) until the secret is entered again in the profile (one edit
repairs all of them; checked in QA). Keep `secret.key` with the backups ([1.4.2] `secret.key` below).

## [1.5.1] Upgrade and rollback (read before deploying)

The TimescaleDB image upgrade is **not** part of 1.5.1. 1.5.1 installs the tools that make it safe; the image moves
afterwards in a separate one-line PR ("The database image change after 1.5.1" below).

**What changes in 1.5.1.**
- **App image** on Python 3.14 (`python:3.14-slim`; the SPA is built with Node 26). No setting changes, **no** schema
  migrations.
- **Caddy** 2.10.2 → 2.11.9 with `max_header_size 64KiB` in `caddy/Caddyfile` (2.11.6 lowered the default to 16 KiB;
  Kerberos `Authorization: Negotiate` headers of users in many AD groups need more). busybox (init) 1.37 → 1.38.
- **Database image unchanged**: `timescale/timescaledb:2.31.0-pg16` (`deploy/production/compose.yaml`).
- **The app updates the TimescaleDB extension by itself** when the db image provides a newer version: at startup,
  before its migrations, it runs `ALTER EXTENSION timescaledb UPDATE` and logs
  `TimescaleDB extension updated from X to Y` (`backend/netmon/db/timescale.py`, `update_extension`, called from
  `Runtime.start`). The running app does the same after a database restart: the lock watchdog
  (`Runtime.check_lock`, every 30 s) re-acquires the single-instance lock on the restarted server and then runs the
  same check, so a recreated `db` container on a newer image needs no app restart. With the unchanged image there is
  nothing to update. Another client (psql, a backup) connected during the few seconds of that update can get
  `FATAL: extension "timescaledb" version mismatch` once and should simply reconnect; the app itself discards its
  pooled connections around the update and checks each one before use (`pool_pre_ping`).
- **Fixed ops scripts**, installed on the server by this deploy (`install_ops` in `ops/sync.sh` runs after the deploy
  is healthy; the timer runs the installed copies):
  - `ops/sync.sh` refuses a `deploy/production` change whose db image cannot load the extension version in the
    database, before anything is touched (marked bad, notification "…refused…cannot load TimescaleDB…"); an automatic
    rollback or drift repair to such a revision keeps `db` on the image it runs (notification "…The db container
    stays on …"); a db image change takes the pre-deploy `pg_dump` like an app image change; and after a db image
    change with the same app image it recreates the `netmon` container once `db` is healthy, so the app starts again
    and updates the extension (Compose itself recreates only `db`).
  - `ops/restore.sh` restores a dump at the extension version that wrote it, then updates (see rollback (b) below).
  - `ops/backup.sh`, `ops/lib.sh`: the shared dump / version helpers.

**Deploy.** Tag `v1.5.1` and merge the PR "Deploy v1.5.1 to production". No backup by hand: the app image changes, so
the `sync.sh` installed today takes `/var/backups/netmon/pre-deploy-<rev>-<ts>.dump` first. The database and its
extension are not touched, so the background jobs keep running as before.

**Verify** (`cd /opt/netmon/deploy/production` on the server): `sudo ./ops/status.sh` (1.5.1, healthy), and that the
new scripts are installed: `journalctl -u netmon-gitops | grep 'installed /usr/local/lib/netmon-gitops'` (or compare
`ops/sync.sh` with the installed copy: `sudo cmp ops/sync.sh /usr/local/lib/netmon-gitops/sync.sh`).

**Rollback: fully reversible.** Revert **only** `release.env` (the app goes back to 1.5.0; 1.5.1 has no migrations and
did not change the extension):
```bash
git switch -c rollback-1.5.0 origin/main
git revert -m 1 <merge commit of "Deploy v1.5.1 to production">   # touches release.env only
git push -u origin rollback-1.5.0                                # PR, merge
```
The server redeploys 1.5.0 within ~2 minutes. Do not revert the whole release merge (that also brings back the old
`ops/` scripts, which the database image change below relies on).

**Native installs (Linux, Windows).** 1.5.1 does not change TimescaleDB there (Linux: the OS package; Windows:
`install.ps1` installs TimescaleDB (`-TimescaleVersion`) only when it is missing). The automatic update needs the extension owner;
native installs create the extension as `postgres`, so after an OS package update of TimescaleDB the app logs a
WARNING with the command instead. Then:
```bash
sudo runuser -u postgres -- pg_dump -Fc netmon > netmon-before-update.dump      # first: the only way back
sudo systemctl stop netmon
sudo runuser -u postgres -- psql -X -d netmon -c 'ALTER EXTENSION timescaledb UPDATE'
sudo runuser -u postgres -- psql -X -d netmon -c "SELECT default_version, installed_version FROM pg_available_extensions WHERE name = 'timescaledb'"
sudo systemctl start netmon
```
(Windows: `Stop-Service NetworkMonitor`, the same SQL with `& 'C:\Program Files\PostgreSQL\16\bin\psql.exe' -X -h
127.0.0.1 -U postgres -d netmon -c ...`, `Start-Service NetworkMonitor`.) The job checks below work the same with
`psql -X -d netmon` as `postgres`. Restoring a dump: the version-aware steps in
[deploy/README.md](../deploy/README.md#backup-and-restore) ("Restore = same TimescaleDB version first, then update");
the Debian/RPM packages keep earlier versions, the Windows zip holds only one (copy the older DLLs as described there).

### The database image change after 1.5.1 (TimescaleDB 2.31.0 → 2.32.1)

A separate PR changes one line of `deploy/production/compose.yaml`: `timescale/timescaledb:2.31.0-pg16` →
`2.32.1-pg16` (PostgreSQL 16.15 → 16.16 inside the image; same data directory, no PostgreSQL major upgrade). The same
PR moves the defaults of `deploy/docker-compose.yml`, `deploy/docker-compose.dev.yml`, `deploy/.env.example` and
`install.ps1 -TimescaleVersion`. Merge it **only after 1.5.1 runs healthy** (so the fixed scripts are installed).

**What is irreversible: the extension update.** Facts (checked against the published images and Timescale's docs):
- The 2.32.1-pg16 image ships the libraries and install scripts of the earlier releases (it is built `FROM` the
  previous image), including `timescaledb-2.31.0.so`, `timescaledb--2.31.0.sql` and `timescaledb--2.31.0--2.32.1.sql`.
  It opens a database still on 2.31.0 and can `CREATE EXTENSION timescaledb VERSION '2.31.0'`.
- The 2.31.0-pg16 image has nothing newer than 2.31.0. Once the database is on 2.32.1 it **cannot open it**
  (`could not access file "$libdir/timescaledb-2.32.1"`; Timescale troubleshooting). Timescale supports a downgrade
  script for one step only (2.32.1 → 2.32.0), not back to 2.31.0: do not use it.
- Under PostgreSQL 16.16 the 2.31.0 library fails every background job (retention, compression, continuous-aggregate
  refresh; TimescaleDB 2.31.1/2.32.1 release notes, fix #11015). So the database must not stay on 2.31.0 under the
  new image: the extension has to be updated right after `db` moves.

**What happens when the PR is merged** (the `sync.sh` installed by 1.5.1):
1. The db image changes, so it takes `/var/backups/netmon/pre-deploy-<rev>-<ts>.dump` (extension 2.31.0) first.
2. `docker compose up -d --remove-orphans` recreates `db` on 2.32.1 (extension still 2.31.0). It does **not** restart
   `netmon`: the app image is unchanged and its `depends_on: db` has no `restart: true`.
3. `sync.sh` sees the db image changed while the `netmon` container was not recreated, waits for `db` to be healthy and
   runs `docker compose up -d --no-deps --force-recreate netmon`. The app (1.5.1) starts, `Runtime.start` calls
   `update_extension`, which runs `ALTER EXTENSION timescaledb UPDATE` (2.31.0 → 2.32.1) before anything else.
   The running 1.5.1 app would also update it by itself within ~30 s of the db restart (lock watchdog, see "What
   changes in 1.5.1"); `sync.sh` still recreates `netmon` because that does not depend on the running app's version
   (1.5.0, rollback option (a) below, updates only at startup) and the extension is then updated before the health
   check runs. Compose stops the old container before it starts the new one, so the two never run
   the update at the same time (and `ALTER EXTENSION` is transactional: one interrupted by the stop is rolled back).
4. Health check, as for every deploy. If it fails, the automatic rollback to the 1.5.1 revision keeps `db` on 2.32.1
   when the extension was already updated (notification "…The db container stays on
   timescale/timescaledb:2.32.1-pg16…"), and the change is marked bad.

For the plain Docker install (`deploy/docker-compose.yml`) `docker compose up -d` recreates only `db`; the running
app (1.5.1 or later) notices the database restart within ~30 s and updates the extension (log:
`Advisory lock re-acquired`, then `TimescaleDB extension updated from 2.31.0 to 2.32.1`). The file deliberately has
no `depends_on: db: restart: true`: with it, Docker Compose 2.19.0–2.20.2 fail `docker compose restart netmon`
("service db is required by netmon but is disabled. Can be enabled by profiles []", docker/compose#10892, fixed in
2.20.3) and Compose 2.16 and older reject the file ("Additional property restart is not allowed"). It would not
even have helped there: before Compose 2.29.4, `up` never restarts the dependents of a recreated service (`restart:
true` only affected `docker compose restart`), so on such a version the app was not restarted either. The app-side
update works with every Compose version.

**Verify after the image change** (`cd /opt/netmon/deploy/production` on the server):
```bash
P='sudo docker compose --env-file release.env exec -T db psql -X -U netmon -d netmon'
# installed vs available extension version: both 2.32.1
$P -c "SELECT default_version AS available, installed_version FROM pg_available_extensions WHERE name = 'timescaledb'"
sudo docker compose --env-file release.env logs netmon | grep 'TimescaleDB extension updated'
journalctl -u netmon-gitops | grep 'recreating it so the app updates the TimescaleDB extension'
# background jobs: last_run_status Success, total_failures not growing, next_start in the future
$P -c "SELECT j.job_id, j.proc_name, j.hypertable_name, s.last_run_status, s.last_successful_finish,
             s.total_runs, s.total_failures, s.next_start
      FROM timescaledb_information.jobs j LEFT JOIN timescaledb_information.job_stats s USING (job_id)
      WHERE j.job_id >= 1000 ORDER BY 1"
$P -c "SELECT job_id, proc_name, start_time, sqlerrcode, err_message FROM timescaledb_information.job_errors
      WHERE start_time > now() - interval '1 day' ORDER BY start_time DESC LIMIT 20"
# do not wait for the schedule: run one job now (job_id from the list; an error is printed if it fails)
$P -c "CALL run_job(1000)"
sudo ./ops/status.sh
```
The jobs are the retention policies (`measurements`, `traps`, `syslog_messages`, flow tables), the compression
policy of `measurements` and, with the Flows feature, the continuous-aggregate refresh policies of the hourly flow
views. Several run only every 12–24 h, so right after the change `last_run_status` can still be empty: use
`CALL run_job(<id>)`. If the installed version is still 2.31.0 (the app could not update it: a WARNING with the
command is in its log), restart the app: `sudo docker compose --env-file release.env restart netmon`.

**Rollback after the image change.** Reverting the db image line is **refused** by `sync.sh` once the extension is on
2.32.1 (marked bad, nothing touched). The ways back:

**(a) App back to 1.5.0, keep the 2.32.1 database image.** Supported: 1.5.1 has no migrations, 1.5.0 never touches
the extension version, and TimescaleDB 2.32.0/2.32.1 list no backward-incompatible change or removed function among
those the app uses (`create_hypertable`, retention/compression policies, `drop_chunks`, `timescaledb_information`).
CI job `app-on-new-db` (`.github/workflows/production.yml`) runs the app image pinned in `release.env` on the updated
extension: healthy, TimescaleDB on, every policy job runs. Revert only `release.env` as in the 1.5.1 rollback above.

**(b) The pre-change data from the pre-deploy dump.** Everything written since the dump is lost. `ops/restore.sh`
(installed by 1.5.1) reads the dump's extension version, recreates the database from `template0`, creates the
extension at **that** version, restores (`timescaledb_pre_restore` / `post_restore`), then runs
`ALTER EXTENSION timescaledb UPDATE` to the image's version. If the db image does not ship the dump's version it stops
**before** touching anything and names the tag to use (`timescale/timescaledb:<version>-pg16`).
- **(b1) keep the 2.32.1 image** (simplest):
  ```bash
  cd /opt/netmon/deploy/production
  ls -lt /var/backups/netmon/pre-deploy-*.dump | head        # the one taken before the db image change
  sudo ./ops/restore.sh --dump /var/backups/netmon/pre-deploy-<rev>-<ts>.dump
  # shows "DB: timescale/timescaledb:2.32.1-pg16 (TimescaleDB 2.32.1); dump on 2.31.0 -> create 2.31.0, restore,
  # update to 2.32.1"; type RESTORE. The current database is dumped first to /var/backups/netmon/pre-restore-<ts>.dump.
  ```
- **(b2) back to the 2.31.0 image as well.** A PR that reverts the db image PR (`compose.yaml` back to
  `timescale/timescaledb:2.31.0-pg16`). `sync.sh` refuses it while the database is on 2.32.1 (marked bad), so apply
  it by hand together with the restore:
  ```bash
  sudo systemctl stop netmon-gitops.timer
  cd /opt/netmon && sudo git fetch origin && sudo git checkout --detach origin/main
  cd deploy/production
  sudo ./ops/restore.sh --dump /var/backups/netmon/pre-deploy-<rev>-<ts>.dump   # dump on 2.31.0 -> create 2.31.0, no update
  sudo ./ops/sync.sh --force          # clears the bad mark, records the revision (healthy)
  sudo systemctl start netmon-gitops.timer
  ```
  A dump written **after** the change (a daily `netmon-db-<ts>.dump` on 2.32.1) cannot be restored under 2.31.0:
  `restore.sh` stops with "…written by TimescaleDB 2.32.1, but timescale/timescaledb:2.31.0-pg16 (compose.yaml)
  cannot create that version…". Use (b1) for those.

## [1.5.0] Upgrade and rollback (read before deploying)

**What changes on upgrade.** Nothing to do before deploying. At the first start 1.5.0 runs migrations 0013–0016 and
0018 (there is no 0017). The gitops deploy takes its `pg_dump` first, as for every image change.

**What operators notice afterwards.**
- **New look.** The web UI is redesigned (navigation, device tree, tables, right-click menus). No setting is lost.
- **`GET /api/health` is minimal** (see "Health endpoint"): the public body is only `{"status": "ok"}`, or
  `{"status": "fail"}` with HTTP 503 when the database is unreachable (it used to be 200 "degraded"). External
  monitoring that read the old body must use the HTTP status, or call `/api/health/details` with a viewer token.
  `ops/status.sh` prints the details only when `/etc/netmon-gitops/status-token` exists.
- **Syslog flood protection is active at once** (see "[syslog-protection]" above): identical messages within 60 s
  become one row with a repeat count, and one source is capped at 3000 stored rows per minute. Both have an off
  switch in *Settings → Traps & syslog*. Filter rules start empty.
- **Trap authentication warning.** *Settings → Traps & syslog* shows a warning while the mode is "Accept any
  community". The mode itself is not changed by the upgrade.
- **Notifications.** When no enabled rule sends to an enabled channel, the Notifications page says so and offers a
  default rule. Existing rules are untouched.
- **Alert severity** stays a feature that is off until an admin turns it on (see "Alert severity").
- **Moving devices and groups** (drag and drop, multi-select, "Move to…") is available to admins. A move that makes
  devices lose inherited SNMP settings is shown as a warning before it is confirmed.

**The plaintext secret copies are still kept.** 1.5.0 does not remove them (the "[1.4.2] Upgrade and rollback"
section below still applies); `netmon secrets remove-plaintext` remains the operator's choice.

**Rollback to 1.4.2.** The container rollback works on the migrated database (an older image starts without
migrating). Rows written by 1.5.0 features (severity values, syslog repeat counts, filter rules) are ignored by
1.4.2. To go back to the pre-upgrade data, restore the `pre-deploy-<rev>-<ts>.dump` with `ops/restore.sh`.

## [1.4.2] Upgrade and rollback (read before deploying)

**What changes on upgrade.** Nothing to do. At the first start 1.4.2 runs migration 0012: every stored SNMP
community / v3 key, discovery credential, trap community / v3 key, the SMTP password, the Telegram bot token and the
Teams / webhook URLs and headers get an **encrypted copy** next to the value. The UI, the API and polling do not
change. The log shows `Migration 0012: encrypted copies of stored secrets added {...}`. Audit rows that held
discovery extra communities or webhook URLs in clear are masked (one way). Every browser keeps its session.

**The plaintext stays for one release, on purpose.** If the deploy fails its health check, `ops/sync.sh` starts the
previous image (1.4.1) on the database 1.4.2 has already migrated, and 1.4.1 only reads the plaintext. Keeping it in
sync is what makes that rollback — and a later manual `git revert` to 1.4.1 — work with every sensor, mail, Telegram
and Teams message intact. So, until one of these happens, the database and its dumps **still contain the
plaintext**:
- the next release (1.4.3) removes it in its migration, once 1.4.2 has run well; or
- you remove it now, when you no longer need a rollback to 1.4.1:

  ```bash
  cd /opt/netmon/deploy/production
  sudo docker compose --env-file release.env exec netmon netmon secrets remove-plaintext
  sudo docker compose --env-file release.env restart netmon
  sudo docker compose --env-file release.env exec netmon netmon secrets status
  ```

  Undo (needed **before** any rollback to 1.4.1 after a removal): `netmon secrets restore-plaintext`, then restart.

**What the admin sees on a rollback to 1.4.1.**
- Automatic (failed deploy): the notification "Deploy … FAILED … Rolled back to …: healthy. The database was NOT
  restored." 1.4.1 logs one WARNING "The database is at migration 0012, which this version does not know …
  Starting without migrating" and runs normally on the plaintext. The encrypted copies are ignored by 1.4.1. Fix
  the cause and deploy 1.4.2 again; at its next start it re-synchronises every copy (also values changed under 1.4.1).
- Manual `git revert` after you ran `remove-plaintext`: run `netmon secrets restore-plaintext` with the 1.4.2 image
  **first** (otherwise 1.4.1 would find no community, no SMTP password, no bot token). Alternatively, with the server
  stopped, `netmon migrate --to 0011` returns the database to the exact 1.4.1 form.
- **Rolling back to 1.4.0 or older** (no rollback guard: it fails with "Can't locate revision"): restore the
  `pre-deploy-<rev>-<ts>.dump` with `ops/restore.sh` (deploy/production/README.md, "שחזור").

## [1.4.2] `secret.key`

`/data/secret.key` (data volume) signs sessions and is the key of every encrypted value. It is in the daily
`netmon-data-<ts>.tar.gz` backup, **not** in the DB dump — keep both.
- **Lost / replaced:** while the plaintext copies exist (1.4.2 default) nothing stops working except the secrets
  that were only ever stored encrypted (LDAP bind password, Kerberos keytab, OIDC client secret, SSH credentials,
  assistant AWS keys) — enter those again. After `remove-plaintext`, SNMP sensors of the affected devices fail and
  the device page reports unreadable credentials until they are entered again. Better: restore `secret.key` from
  the data backup.
- **Rotate** (e.g. after a suspected leak), server stopped:

  ```bash
  cd /opt/netmon/deploy/production
  sudo docker compose --env-file release.env stop netmon
  sudo docker compose --env-file release.env run --rm --no-deps netmon netmon secrets rekey
  sudo docker compose --env-file release.env up -d netmon
  ```

  Every encrypted value is re-encrypted in one transaction (nothing changes if one cannot be decrypted), then the
  key file is replaced (`secret.key.old` is kept — delete it once the server runs). Everyone signs in again;
  chat-acknowledge links in messages already sent stop working. If the key file was replaced but the command was
  interrupted: `netmon secrets rekey --old-key-file /data/secret.key.old`.

## [1.4.2] Container hardening

All services drop every Linux capability and add back only what they need, cannot gain privileges, run on a
read-only root filesystem and have resource limits (table: architecture.md § 16.2). What it means for the server:
- The database runs as `postgres` (uid 70) instead of starting as root; the existing volume is already owned by it.
- Caddy's admin API is off: a certificate change restarts the proxy (`ops/install-cert.sh` does it).
- Limits: app 4 GB / 2048 processes, Caddy 512 MB, init 64 MB; the database has no memory limit (its
  `shared_buffers` were sized to the host's RAM when it was created). A large installation that needs more changes
  `compose.yaml` by PR.
- HSTS `includeSubDomains` (only when **every** host under the domain serves HTTPS): `NETMON_HSTS_INCLUDE_SUBDOMAINS=true`
  in `/etc/netmon-gitops/app.env` and `NETMON_HSTS=max-age=31536000; includeSubDomains` in `site.env`.
- Left out on purpose: a non-root Caddy (the host TLS key is root-only `0600`, and the deploy that would change its
  ownership runs the previously installed `sync.sh`); user namespaces / seccomp profiles beyond Docker's default.

## [1.4.2] Release pin and branch protection

- `ops/check-release.sh` now requires `NETMON_IMAGE=…:<version>@sha256:<digest>` (the bump PR from `release.yml`
  always writes it). Emergency hand-made release with a tag only: run the check / sync with
  `NETMON_ALLOW_UNPINNED_IMAGE=1` (systemd drop-in `Environment=` for `netmon-gitops.service`), then pin it.
- `production.yml` fails if anything but the placeholders is committed under `deploy/certs/`.
- `.github/CODEOWNERS` names the owner for `deploy/production/**` (including `ops/`), `.github/workflows/**`,
  `deploy/certs/**` and the `Dockerfile`. It takes effect only with branch protection. Settings the owner should
  enable on `main` (*Settings → Rules → Rulesets*, or *Branches → Branch protection rules*):
  - Require a pull request before merging, at least 1 approval, **Require review from Code Owners**, dismiss stale
    approvals on new commits.
  - Require status checks to pass: `validate` (Production config), the CI jobs (`backend`, `frontend`, `docker`,
    `scripts`, E2E) and **CodeQL** (`Analyze`); require branches to be up to date.
  - Block force pushes and deletions; include administrators (no bypass) or keep the bypass list empty.
  - Optional: require signed commits / signed tags (`v*` tag protection), restrict who may push `v*` tags (a tag
    publishes an image and opens the deploy PR).

## Phase 4: AWS connections, cloud view, high availability, backups to S3, traffic capture

PR 4-0a (shared AWS connections) ships in **release 1.9.0** (section [1.9.0] above); the rest is planned
(contract only). Everything new is **off** after the upgrade. Contract:
[architecture.md § 15](architecture.md#15-phase-4-aws-cloud-view-and-vpc-flow-logs-high-availability-monitoring-depth-s3-backups-traffic-capture).
A single server without `node.env` stays a single node exactly as today. With the HA PRs every server sees one `db`
restart (new PostgreSQL flags: `wal_log_hints=on`, replication slots, `ssl`, hba file — needed only for HA, harmless
otherwise).

### AWS (connections, cloud inventory, VPC Flow Logs, S3) — no server change
- The AWS authentication of the assistant (IAM Roles Anywhere with the PKI certificate, or the access key)
  becomes the connection "Default" in *Settings → AWS* automatically (1.9.0, migration `0025`; the encrypted values
  are copied as they are). The assistant keeps working. The old settings stay in place and are kept in sync while
  the assistant uses "Default" directly, so a container rollback to 1.8.0 still finds them (details: [1.9.0]).
- Supported layouts: Roles Anywhere in the network account with one `sts:AssumeRole` hop into the Bedrock account
  (the owner's target), Roles Anywhere in the Bedrock account (as deployed for 1.4.0), a single account, access keys
  or an instance role. The move between layouts has no downtime: architecture § 15.1.9; the owner's acceptance
  checklist on real AWS: § 15.1.12. *Settings → AWS → Expected IAM policies* shows the exact trust and permission
  policies for the values entered (trust anchor ARN once, the certificate's CN and issuer CN, the source identity
  `CN=<CN>` for the second hop; `sts:SetSourceIdentity` on both sides of the hop, no `sts:TagSession` needed there).
- Certificate from the internal CA (AD CS): *Generate CSR* in the connection's certificate card, submit it with
  `certreq -submit -attrib "CertificateTemplate:<template name>" netmonitor.csr netmonitor.cer` — the template
  **name**, not its display name (error 0x80094800 otherwise) — and upload the issued `.cer` / `.p7b` without a key.
  Use a CN without spaces (e.g. `netmonitor.example.net`): it becomes the session's source identity.
- Policies and Terraform examples: `deploy/production/aws/` (`render-policies.py`, `terraform/network-base`,
  `terraform/bedrock-base`, `terraform/single-account`; added by PR 4-0b). The renderer needs the issuer CN and the
  certificate CN as arguments (no organisation-specific defaults).
- Network: `sts.<region>.amazonaws.com` is a new required host when a consumer uses a role hop. Interface VPC endpoints (`sts`, `ec2`,
  `logs`, `monitoring`, `s3`, `rolesanywhere`, `bedrock-runtime`) are entered per (service, region) in *Settings →
  AWS*; otherwise the outbound proxy (`/etc/netmon-gitops/app.env`). `ops/assistant-net.sh check` covers the new
  hosts.
- Cost: reading flow logs from S3 costs a few LIST / GET requests and the transfer of the compressed bytes. What AWS
  charges for *delivering* flow logs (S3 vs CloudWatch Logs, text vs Parquet) is decided where the flow log is
  created.

### High availability (two nodes + witness)
- **Files:** `deploy/production/nodes/<node>.env` (in git, static identity, no secrets) and on each server
  `/etc/netmon-gitops/node.env` with `NETMON_NODE=<node>` (`ops/bootstrap.sh --node office1`). `sync.sh` then uses
  `--env-file release.env --env-file nodes/<node>.env`. Both nodes always deploy the same `release.env`.
- **Order** (`ops/ha-gate.sh`, called by `sync.sh`): a new **netmon** image deploys on the **active** node first and
  on the standby after the active is healthy on it; a new **db** image deploys on the **standby** first. PostgreSQL
  major upgrades are manual (`check-release.sh` refuses them while `nodes/*.env` exist unless
  `NETMON_ALLOW_PG_MAJOR=1`).
- **Join a standby:** on the active node *Settings → High availability → Prepare pairing* (one-time code), then on
  the standby host `sudo /opt/netmon/deploy/production/ops/ha-join.sh --primary office1.example.net --code …`
  (copies `secret.key`, the DB and replication passwords and the HA certificates, runs `pg_basebackup`).
- **Firewall:** `ops/ha-firewall.sh` opens 5432/tcp on the node address to the peer only; Caddy serves
  `/api/ha/peer/*` and `/api/ha/pair` to the peer address only.
- **Rejoin after a failover:** automatic (`HA_AUTO_REJOIN=1`): the timer runs `ops/ha-rejoin.sh` (exports the
  divergent audit rows to `/var/backups/netmon/ha/`, then `pg_rewind`); `ops/ha-rejoin.sh --rebuild` by hand if
  rewind is impossible.
- **Backups:** `backup.sh` dumps the DB only on the active node; the standby archives its data volume only.
- **Witness:** `deploy/witness/` (compose + `witness.cfn.yaml`), a `t4g.nano` in a separate VPC, port 8443 from the two
  nodes and the proxy egress; alerts through SNS, e-mail (SMTP), Teams or Telegram; the witness may also run on any
  Docker host outside AWS. It runs the same image version.
- **DNS:** recommended — the active node updates `netmonitor.example.net` in AD by secure dynamic update (GSS-TSIG)
  with the dedicated account `svc-netmon-dns` that has Write on that record only (architecture § 15.11.4);
  the other method: CNAME to a Route 53 private zone record updated by the active node (does not resolve from the
  office during a DX outage; architecture § 15.3.9). Both nodes' certificates must contain `netmonitor.example.net` and the node names.
- **Devices** send traps/syslog/flows to **both** node addresses and allow SNMP from both; the system never changes
  device configuration — the `/ha` page lists which devices already send to the standby.
- **Status:** `ops/status.sh` (role, epoch, lag, witness, spool) and `ops/ha-status.sh` (JSON).

### Backups to S3
In-app (`s3_backup`, AWS S3): daily `pg_dump` streamed to S3 at 02:47, retention by S3 lifecycle or in the app,
restore from the UI (maintenance mode, safety dump, database swap, restart), optional export of config versions to
the same bucket. The host backups of `backup.sh` stay; `secret.key` is
uploaded only wrapped with a passphrase (option). Bucket: versioning (+ Object Lock) recommended.

### Traffic capture add-on (optional)
Enable with `COMPOSE_PROFILES=capture` and `NETMON_CAPTURE_IFACES=ens224` (the mirror NIC, no IP) in the node's role
file; `release.env` pins `NETMON_CAPTURE_IMAGE` (same version). Services: `capture-agent` (host network,
`NET_RAW`/`NET_ADMIN`, only the listed interfaces) and `capture-decoder` (tshark, no network, no capabilities).
ERSPAN/GRE mirrors from switches are configured by hand, once. On-device capture (Comware `packet-capture`, Check
Point `tcpdump`) needs no add-on for download; on Comware a custom user role allowing only the capture commands may
be needed (README example).
