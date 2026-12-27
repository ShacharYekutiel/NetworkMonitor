// [infra-S6] E2E helpers for the Exchange simulators (S6-Q2), reused from the backend tests' lab
// (backend/tests/test_infra_exchange_e2e.py, conftest_psrp.py):
// - the fake AD with the synthetic organisation's configuration NC (tests/sim/ldap/exchange.yaml; LDAPS with the
//   run.sh test CA, a per-run password on stdin) and its search / write logs;
// - the PSRP stub (tests/sim/psrp/stub.py) as QA-EXSE-01 on 127.0.0.1 and QA-EXSE-02 on 127.0.0.2, Kerberos from
//   run.sh's KDC sim (`setup_kdc.sh psrp`, a per-run password). Kerberos devices are entered by their FQDN (the
//   product asks the KDC for `HTTP/<host as entered>`: its krb5.conf sets `qualify_shortname = ""`), so the members
//   are `qa-exse-01.example.test` / `qa-exse-02.example.test`, resolved by the lab's hosts file (tests/e2e/lab-hosts:
//   CI appends it to /etc/hosts; locally see tests/e2e/README.md), and psrp.keytab holds exactly their
//   `HTTP/<fqdn>` (the organisation's SPNs). A device entered by a short name asks for `HTTP/<short>`, which the KDC
//   does not know: i35 checks that error and the bind-time warning;
// - the WS-Man sim with an Exchange server overlay (`--exchange`, its certificate carries the server's FQDN), the SMTP
//   sinks on 127.0.0.1:25 / :587 (STARTTLS, `--no-mail`) and the HTTPS endpoints target on 127.0.0.1:443
//   (`--exchange`): the `exchange_server` and `exchange_endpoints` bindings of QA-EXSE-01 at its FQDN. Their
//   certificate expires in CERT_DAYS days (item 25);
// - the read-only proofs: only allow-listed `Command` objects reached the PSRP stub (no script, one command per
//   pipeline, typed parameters, no violation), no write-type LDAP request, no MAIL / RCPT / DATA, no authenticated
//   or redirected HTTP request; the run's passwords in no log.
// Every password is generated per run and piped on stdin; none is written to a file or a command line.
import { expect } from '@playwright/test';
import { spawn, spawnSync, type ChildProcess } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import { copyFileSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { Api, uid } from './helpers';
import { startWinrmSim, winrmCredentials, type WinrmSim } from './winrmSim';

const ROOT = join(__dirname, '..', '..', '..');
const SIM = join(ROOT, 'tests', 'sim');
const PY = process.env.PY ?? join(ROOT, 'backend', '.venv', 'bin', 'python');

/** The 7 approved cmdlets (architecture § IT.11.6) and the session's proxy set the excess check may send. */
export const APPROVED = [
  'Get-MailboxDatabaseCopyStatus',
  'Get-MailboxDatabase',
  'Get-DatabaseAvailabilityGroup',
  'Get-ExchangeServer',
  'Get-ServerComponentState',
  'Get-Queue',
  'Get-ExchangeCertificate',
];
const ALLOWED = new Set([...APPROVED, 'Get-Command']);
/** The synthetic organisation (tests/sim/psrp/org.py). */
export const ORG = 'QA-ExOrg';
export const SE_SERVERS = ['QA-EXSE-01', 'QA-EXSE-02'];
export const ALL_SERVERS = ['QA-EX16-01', 'QA-EX19-01', 'QA-EX19-02', 'QA-EXSE-01', 'QA-EXSE-02'];
export const CERT_DAYS = 30;
export const CERT_CN = 'qa-mail.example.test';
/** The members' hosts: FQDNs, as a Kerberos device must be entered (tests/e2e/lab-hosts maps them). */
export const SE_HOSTS: Record<string, string> = { 'QA-EXSE-01': 'qa-exse-01.example.test', 'QA-EXSE-02': 'qa-exse-02.example.test' };
/** The stub's listen address per member (tests/e2e/lab-hosts). */
export const SE_ADDRESSES: Record<string, string> = { 'QA-EXSE-01': '127.0.0.1', 'QA-EXSE-02': '127.0.0.2' };
/** The members' short names (no dot), also in tests/e2e/lab-hosts: the negative case of i35. */
export const SHORT_HOSTS: Record<string, string> = { 'QA-EXSE-01': 'qa-exse-01', 'QA-EXSE-02': 'qa-exse-02' };
const LAB_HOSTS_FILE = join(ROOT, 'tests', 'e2e', 'lab-hosts');

/** Every name of tests/e2e/lab-hosts resolves to its address on this machine (the backend resolves them the same
 *  way); otherwise a clear error naming the file, never a Kerberos failure later. */
export async function requireLabHosts(): Promise<void> {
  const { lookup } = await import('node:dns/promises');
  const bad: string[] = [];
  for (const line of readFileSync(LAB_HOSTS_FILE, 'utf8').split('\n')) {
    const [addr, ...names] = line.replace(/#.*/, '').trim().split(/\s+/);
    if (!addr) continue;
    for (const n of names) {
      const got = await lookup(n, { family: 4 }).then((r) => r.address).catch(() => null);
      if (got !== addr) bad.push(`${n} → ${got ?? 'unresolved'} (want ${addr})`);
    }
  }
  if (bad.length)
    throw new Error(`the E2E lab's host names do not resolve: ${bad.join('; ')}. Add tests/e2e/lab-hosts to /etc/hosts ` +
      '(CI: the "Lab prerequisites" step; locally: tests/e2e/README.md, "Lab host names")');
}

const pw = () => `qa-${randomBytes(12).toString('hex')}`;

export async function freePort(): Promise<number> {
  return new Promise((resolve, reject) => {
    const s = createServer();
    s.once('error', reject);
    s.listen(0, '127.0.0.1', () => {
      const p = (s.address() as { port: number }).port;
      s.close(() => resolve(p));
    });
  });
}

type Proc = { proc: ChildProcess; stop: () => void };

/** Spawns a simulator, writes `stdin` (a password line) and waits for `ready` on stdout. */
async function spawnReady(argv: string[], stdin: string | null, ready: RegExp, what: string): Promise<{ m: RegExpExecArray } & Proc> {
  const proc = spawn(PY, argv, { stdio: ['pipe', 'pipe', 'pipe'] });
  proc.stdin!.end(stdin === null ? '' : `${stdin}\n`);
  let err = '';
  proc.stderr!.on('data', (d) => (err += String(d)));
  const m = await new Promise<RegExpExecArray>((resolve, reject) => {
    let buf = '';
    const t = setTimeout(() => reject(new Error(`${what} did not start: ${err.slice(-2000)}`)), 30_000);
    proc.on('exit', (code) => {
      clearTimeout(t);
      reject(new Error(`${what} exited (${code}): ${err.slice(-2000)}`));
    });
    proc.stdout!.on('data', (d) => {
      buf += String(d);
      const x = ready.exec(buf);
      if (x) {
        clearTimeout(t);
        resolve(x);
      }
    });
  });
  return { m, proc, stop: () => proc.kill('SIGTERM') };
}

async function waitHttp(url: string, what: string): Promise<void> {
  await expect
    .poll(async () => (await fetch(url).then((r) => r.status).catch(() => 0)), { timeout: 30_000, message: `${what} ready` })
    .toBe(200);
}

const getJson = async (url: string, init?: RequestInit): Promise<any> => {
  const r = await fetch(url, init);
  if (r.status !== 200) throw new Error(`${url}: ${r.status} ${await r.text()}`);
  return r.json();
};

// ------------------------------------------------------------------------------------------------ fake AD
export type ExchangeAd = Proc & { password: string; ldapsPort: number; control: string; ca: string };

export async function startExchangeAd(): Promise<ExchangeAd> {
  const certs = process.env.CERTS_DIR;
  if (!certs) throw new Error('CERTS_DIR is not set (run through tests/e2e/run.sh)');
  const password = pw();
  const control = await freePort();
  const p = await spawnReady(
    [join(SIM, 'ldap', 'fake_ad.py'), '--data', join(SIM, 'ldap', 'exchange.yaml'), '--certs', certs, '--ldaps-port', '0',
      '--ldap-port', '-1', '--control-port', String(control), '--password-stdin'],
    password,
    /^READY ldaps=(\d+) /m,
    'fake AD (Exchange)',
  );
  return { ...p, password, ldapsPort: Number(p.m[1]), control: `http://127.0.0.1:${control}`, ca: readFileSync(join(certs, 'ca.pem'), 'ascii') };
}

/** The `ldap` credential: the stub's DC (`localhost`, LDAPS, the test CA), the read account's UPN, this run's password. */
export function ldapCredentials(ad: ExchangeAd): Record<string, unknown> {
  return {
    source: 'credential',
    hosts: ['localhost'],
    domain: null,
    security: 'ldaps',
    port: ad.ldapsPort,
    username: 'svc-exread@example.test',
    password: ad.password,
    verify_tls: true,
    ca_pem: ad.ca,
    pinned_sha256: null,
  };
}

/** Searches only: no write-type request ever reached the directory; the password in no record. */
export async function expectLdapReadOnly(ad: ExchangeAd): Promise<number> {
  const writes = await getJson(`${ad.control}/writes`);
  expect(writes, 'no LDAP write-type request').toEqual([]);
  const searches = await getJson(`${ad.control}/searches`);
  const binds = await getJson(`${ad.control}/binds`);
  expect(JSON.stringify([searches, binds])).not.toContain(ad.password);
  return searches.length;
}

// ------------------------------------------------------------------------------------------------ PSRP stub
export type PsrpStub = Proc & {
  ready: any;
  password: string;
  kdcPort: number;
  dir: string;
};

/** The KDC of run.sh (`$KDC_DIR`): adds the PSRP principals (svc-exch with this run's password, the organisation's
 *  SPNs `HTTP/<fqdn>`: exactly what the product asks for a member entered by its FQDN) and copies krb5.conf +
 *  psrp.keytab into the stub's private dir (the next `setup_kdc.sh psrp` re-writes the shared keytab). */
function psrpKdc(password: string): { dir: string; kdcPort: number } {
  const kdc = process.env.KDC_DIR;
  if (!kdc) throw new Error('KDC_DIR is not set: run.sh found no krb5kdc');
  const r = spawnSync('bash', [join(SIM, 'kdc', 'setup_kdc.sh'), 'psrp', kdc], { input: `${password}\n`, encoding: 'utf8' });
  if (r.status !== 0) throw new Error(`setup_kdc.sh psrp: ${r.stderr}`);
  const dir = mkdtempSync(join(tmpdir(), 'qa-psrp-'));
  copyFileSync(join(kdc, 'krb5.conf'), join(dir, 'krb5.conf'));
  copyFileSync(join(kdc, 'psrp.keytab'), join(dir, 'psrp.keytab'));
  const m = /kdc\s*=\s*127\.0\.0\.1:(\d+)/.exec(readFileSync(join(kdc, 'krb5.conf'), 'utf8'));
  if (!m) throw new Error('no KDC port in krb5.conf');
  return { dir, kdcPort: Number(m[1]) };
}

export async function startPsrpStub(profile: 'exact' | 'excess' | 'missing' = 'exact'): Promise<PsrpStub> {
  const password = pw();
  const { dir, kdcPort } = psrpKdc(password);
  const p = await spawnReady(
    [join(SIM, 'psrp', 'stub.py'), '--password-stdin', '--version', 'se', ...SE_SERVERS.flatMap((n) => ['--server', `${n}=${SE_ADDRESSES[n]}`]),
      '--kdc-dir', dir, '--profile', profile, '--state-dir', join(dir, 'state')],
    pw(), // the stub's Basic account (not allowed here): never used
    /^READY (\{.*\})$/m,
    'PSRP stub',
  );
  const ready = JSON.parse(p.m[1]);
  return {
    ...p,
    ready,
    password,
    kdcPort,
    dir,
    stop: () => {
      p.proc.kill('SIGTERM');
      setTimeout(() => rmSync(dir, { recursive: true, force: true }), 2000);
    },
  };
}

const ctl = (s: PsrpStub, method: string, path: string, body?: unknown) =>
  getJson(s.ready.control_url + path, {
    method,
    headers: body === undefined ? {} : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
export const psrpLog = async (s: PsrpStub): Promise<any[]> => (await ctl(s, 'GET', 'log')).items;
export const psrpClearLog = (s: PsrpStub) => ctl(s, 'DELETE', 'log');
export const psrpProfile = (s: PsrpStub, profile: string) => ctl(s, 'PUT', 'profile', { profile });
export const psrpShells = async (s: PsrpStub): Promise<any[]> => (await ctl(s, 'GET', 'shells')).items;
/** The cmdlets the stub ran, in order (`Get-Command` = the privilege check). */
export const psrpRuns = async (s: PsrpStub): Promise<string[]> =>
  (await psrpLog(s)).filter((e) => e.op === 'pipeline').map((e) => e.commands[0]?.name);

/** The `psrp` credential: Kerberos (the KDC named), HTTPS to the stub's port, the stub's CA. */
export function psrpCredentials(s: PsrpStub): Record<string, unknown> {
  return {
    username: 'svc-exch@EXAMPLE.TEST',
    password: s.password,
    realm: 'EXAMPLE.TEST',
    kdc: [`127.0.0.1:${s.kdcPort}`],
    transport: 'https',
    port: Number(s.ready.https_port),
    verify_tls: true,
    ca_pem: readFileSync(s.ready.ca_file, 'ascii'),
    pinned_sha256: null,
  };
}

/** NL-4 on the stub: no violation, one allow-listed `Command` per pipeline (never script text), typed parameters,
 *  Kerberos only, no shell left open; the password in no log line. */
export async function expectPsrpReadOnly(s: PsrpStub): Promise<void> {
  const v = await ctl(s, 'GET', 'violations');
  expect(v.items, 'no PSRP violation (script, off-list cmdlet, parameter)').toEqual([]);
  const log = await psrpLog(s);
  for (const p of log.filter((e) => e.op === 'pipeline')) {
    expect(p.commands.length, 'one command per pipeline').toBe(1);
    const c = p.commands[0];
    expect(c.is_script, `${c.name}: never script text`).toBe(false);
    expect(ALLOWED.has(c.name), `${c.name} is approved`).toBe(true);
    for (const x of c.parameters) expect(['string', 'switch']).toContain(x.type);
  }
  for (const e of log.filter((x) => x.op === 'create')) expect(e.auth, 'Kerberos only').toBe('kerberos');
  expect(JSON.stringify(log)).not.toContain(s.password);
  await expect.poll(() => psrpShells(s), { timeout: 30_000, message: 'the runspace is closed after each job' }).toEqual([]);
}

// ------------------------------------------------------------------------------------------------ SMTP / HTTPS endpoints
export type Endpoints = { smtp: { port: number; control: string }[]; https: string; stop: () => void };

/** A certificate for the endpoints (CN CERT_CN, SAN localhost) that expires in CERT_DAYS days, issued by run.sh's test
 *  CA ($CERTS_DIR, which the backend trusts through NETMON_EXTRA_CA_FILE): the HTTPS checks verify it. */
function endpointCert(dir: string): { cert: string; key: string } {
  const certs = process.env.CERTS_DIR;
  if (!certs) throw new Error('CERTS_DIR is not set (run through tests/e2e/run.sh)');
  const cert = join(dir, 'ep.pem');
  const key = join(dir, 'ep.key');
  const csr = join(dir, 'ep.csr');
  const ext = join(dir, 'ep.ext');
  writeFileSync(ext, `subjectAltName=DNS:localhost,DNS:${CERT_CN},DNS:${SE_HOSTS['QA-EXSE-01']},IP:127.0.0.1\nextendedKeyUsage=serverAuth\n`);
  for (const argv of [
    ['req', '-new', '-newkey', 'rsa:2048', '-nodes', '-keyout', key, '-out', csr, '-subj', `/CN=${CERT_CN}`],
    ['x509', '-req', '-in', csr, '-CA', join(certs, 'ca.pem'), '-CAkey', join(certs, 'ca.key'), '-CAcreateserial', '-CAserial', join(dir, 'ca.srl'),
      '-out', cert, '-days', String(CERT_DAYS), '-sha256', '-extfile', ext],
  ]) {
    const r = spawnSync('openssl', argv, { encoding: 'utf8' });
    if (r.status !== 0) throw new Error(`openssl ${argv[0]}: ${r.stderr}`);
  }
  return { cert, key };
}

export async function startEndpoints(): Promise<Endpoints> {
  const dir = mkdtempSync(join(tmpdir(), 'qa-exep-'));
  const { cert, key } = endpointCert(dir);
  const procs: ChildProcess[] = [];
  const smtp: { port: number; control: string }[] = [];
  for (const port of [25, 587]) {
    const http = await freePort();
    const proc = spawn(PY, [join(SIM, 'smtp_sink.py'), '--host', '127.0.0.1', '--smtp-port', String(port), '--http-port', String(http),
      '--out', join(dir, `mails-${port}.jsonl`), '--no-mail', '--tls-cert', cert, '--tls-key', key, '--banner', 'QA Exchange sim'], { stdio: 'ignore' });
    procs.push(proc);
    const control = `http://127.0.0.1:${http}`;
    await waitHttp(`${control}/health`, `SMTP sink :${port}`);
    smtp.push({ port, control });
  }
  const proc = spawn(PY, [join(SIM, 'http_target.py'), '--host', '127.0.0.1', '--port', '443', '--exchange', '--tls-cert', cert, '--tls-key', key], {
    stdio: 'ignore',
  });
  procs.push(proc);
  const https = 'https://127.0.0.1:443';
  await expect
    .poll(async () => {
      const r = spawnSync('curl', ['-sk', '-o', '/dev/null', '-w', '%{http_code}', `${https}/health`], { encoding: 'utf8' });
      return r.stdout;
    }, { timeout: 30_000, message: 'HTTPS endpoints target ready' })
    .toBe('200');
  return {
    smtp,
    https,
    stop: () => {
      for (const p of procs) p.kill('SIGTERM');
      setTimeout(() => rmSync(dir, { recursive: true, force: true }), 2000);
    },
  };
}

/** The probes never send mail (no MAIL / RCPT / DATA: SMTP sink violations) and never authenticate or follow a
 *  redirect (HTTPS target violations). Returns the SMTP verbs seen. */
export async function expectProbesReadOnly(ep: Endpoints): Promise<string[]> {
  const verbs: string[] = [];
  for (const s of ep.smtp) {
    expect(await getJson(`${s.control}/violations`), `SMTP :${s.port}: no mail command`).toEqual([]);
    verbs.push(...(await getJson(`${s.control}/commands`)).map((c: any) => c.verb));
  }
  const r = spawnSync('curl', ['-sk', `${ep.https}/exchange/violations`], { encoding: 'utf8' });
  expect(JSON.parse(r.stdout || '[]'), 'no authenticated or redirected HTTP request').toEqual([]);
  for (const v of verbs) expect(['EHLO', 'HELO', 'STARTTLS', 'QUIT', 'NOOP', 'RSET']).toContain(v);
  return verbs;
}

// ------------------------------------------------------------------------------------------------ the organisation
export type OrgLab = {
  ad: ExchangeAd;
  psrp: PsrpStub;
  winrm: WinrmSim;
  ep: Endpoints;
  org: number; // the organisation device
  binding: number; // its exchange_org binding
  members: Record<string, number>; // QA-EXSE-01 / -02 → device id
  secrets: string[];
  stop: () => void;
};

export const collection = async (api: Api, dev: number, source: string): Promise<any> =>
  ((await api.get(`/api/devices/${dev}/infra/collection`)).items ?? []).find((x: any) => x.source === source) ?? null;

/** Asks the collector to run a device's source now and waits until a collection newer than the call is stored. */
export async function collectNow(api: Api, dev: number, source: string, timeout = 120_000): Promise<any> {
  const before = (await collection(api, dev, source))?.last_attempt_at ?? null;
  await api.call('POST', `/api/devices/${dev}/infra/collection/${source}/retry`, undefined, [202, 409]);
  let last: any = null;
  await expect
    .poll(
      async () => {
        last = await collection(api, dev, source);
        return last && last.last_attempt_at && last.last_attempt_at !== before ? last.state : 'waiting';
      },
      { timeout, intervals: [1000, 2000], message: `${source} collection of device ${dev}` },
    )
    .not.toBe('waiting');
  return last;
}

/**
 * The organisation of the specs i34 / i35: the fake AD, the PSRP stub (profile exact), the WS-Man sim as QA-EXSE-01
 * and its endpoints; an organisation device (service) with its `ldap` and `psrp` credentials, `exchange_org` bound
 * and collected; QA-EXSE-01 / -02 devices at their FQDNs (SE_HOSTS) linked as members (QA-EXSE-01 with `exchange_server` and
 * `exchange_endpoints` and a `winrm` credential; QA-EXSE-02 with nothing of its own: its queues come from the
 * cmdlets once they are on). Option B stays off (the management-cmdlets risk is not accepted). [1.11 stage D] no area
 * toggle to turn on any more; the organisation is read through `orgRead` (GET /api/infra/exchange/{id} is removed, H1).
 */
export async function orgLab(api: Api, groupId: number, prefix: string): Promise<OrgLab> {
  await requireLabHosts();
  const ad = await startExchangeAd();
  const psrp = await startPsrpStub('exact');
  const winrm = await startWinrmSim({ version: '2025', exchange: 'QA-EXSE-01' });
  const ep = await startEndpoints();
  const made: number[] = [];
  const stop = () => {
    for (const s of [ad, psrp, winrm, ep]) s.stop();
  };
  try {
    const members: Record<string, number> = {};
    for (const n of SE_SERVERS) {
      const d = await api.post('/api/devices', { group_id: groupId, name: n, host: SE_HOSTS[n], auto_sensors: [], infra_kind: 'server' });
      made.push(d.id);
      members[n] = d.id;
    }
    await api.put(`/api/devices/${members['QA-EXSE-01']}/node-credentials/winrm`, { credentials: winrmCredentials(winrm) });
    const org = await api.post('/api/devices', { group_id: groupId, name: uid(prefix), host: 'qa-exorg.example.test', auto_sensors: [], infra_kind: 'service' });
    made.push(org.id);
    await api.put(`/api/devices/${org.id}/node-credentials/ldap`, { credentials: ldapCredentials(ad) });
    const b = await api.post(`/api/devices/${org.id}/bindings`, { template_id: 'exchange_org', dry_run: false });
    await expect.poll(async () => (await collection(api, org.id, 'ldap'))?.state ?? null, { timeout: 120_000, intervals: [2000], message: 'the first LDAP collection' }).toBe('ok');
    const r = await api.post(`/api/infra/exchange/${b.id}/members`, {
      items: ALL_SERVERS.map((n) =>
        SE_SERVERS.includes(n) ? { server: n, action: 'link', device_id: members[n], bind: [] } : { server: n, action: 'skip', bind: [] },
      ),
    });
    expect(r).toMatchObject({ linked: 2, created: 0, skipped: 3 });
    // QA-EXSE-01's own bindings through the bind API (its version detected at bind). A binding made by the members
    // confirm itself waits for the daily version probe and has no instance sets: i34's defect check, DEFECT_CONFIRM_BIND.
    for (const t of ['exchange_server', 'exchange_endpoints']) await api.post(`/api/devices/${members['QA-EXSE-01']}/bindings`, { template_id: t, dry_run: false });
    await api.put(`/api/devices/${org.id}/node-credentials/psrp`, { credentials: psrpCredentials(psrp) });
    // the members' own collections, then the organisation again (member notices, joins)
    const ex1 = members['QA-EXSE-01'];
    await expect.poll(async () => (await collection(api, ex1, 'winrm'))?.state ?? null, { timeout: 180_000, intervals: [2000], message: 'QA-EXSE-01 WinRM' }).toBe('ok');
    await expect.poll(async () => (await collection(api, ex1, 'http'))?.state ?? null, { timeout: 180_000, intervals: [2000], message: 'QA-EXSE-01 probes' }).toMatch(/^(ok|failed|backoff)$/);
    // the queue counters and the certificates' days are values of QA-EXSE-01's own sensors; the mounted databases are
    // confirmed by a second collection; the organisation joins them (item 26) and announces the servers that are not
    // members at its next collection
    let seen: any = null;
    await expect
      .poll(
        async () => {
          await collectNow(api, ex1, 'winrm');
          await collectNow(api, ex1, 'http');
          await collectNow(api, org.id, 'ldap');
          seen = await orgRead(api, b.id);
          const certs = seen.certificates_expiring.filter((c: any) => c.device_id === ex1 && c.subject_cn === CERT_CN).length;
          const ready = seen.queues.some((q: any) => q.device_id === ex1) && certs === 3 && seen.member_notices.length === 3 &&
            seen.databases_not_preferred.some((d: any) => d.database === 'DB-SE-02');
          return ready ? 'read' : 'waiting';
        },
        { timeout: 300_000, intervals: [1000], message: 'QA-EXSE-01 queues, certificates, mounted databases; notices' },
      )
      .toBe('read')
      .catch((e) => {
        throw new Error(`${e.message}\norganisation: ${JSON.stringify(seen)}`);
      });
    await collectNow(api, org.id, 'ldap');
    return { ad, psrp, winrm, ep, org: org.id, binding: b.id, members, secrets: [ad.password, psrp.password, winrm.password], stop };
  } catch (e) {
    for (const id of made) await deleteExchangeDevice(api, id).catch(() => undefined);
    stop();
    throw e;
  }
}

/**
 * [1.11 stage D] The organisation as the 1.10 card read it (`ExchangeOrg`: members, notices, DAGs, queues, certificates,
 * databases not preferred, cmdlets). H1 removed its read (GET /api/infra/exchange/{id} → 404); the kept
 * `PUT …/server-order` still answers the 1.10 `ExchangeOrg` object (api.md § [1.11 stage D] "H1 routes"), so it is sent
 * with the organisation's own order (empty unless a spec set one), which changes nothing.
 */
export async function orgRead(api: Api, binding: number, order: number[] = []): Promise<any> {
  return api.put(`/api/infra/exchange/${binding}/server-order`, { device_ids: order });
}

/** [1.11 stage D] The organisation device's PowerShell collection sensor (where the management-cmdlets risk is accepted). */
export async function psrpSensor(api: Api, dev: number): Promise<any | null> {
  const items: any[] = (await api.get(`/api/sensors?device_id=${dev}&page_size=500`)).items ?? [];
  return items.find((s) => s.config?.query === 'collector.status' && s.config?.source === 'psrp') ?? null;
}

/** [1.11 stage D] Accepts / withdraws the management-cmdlets risk on the organisation's PowerShell collection sensor. */
export async function setCmdletsRisk(api: Api, dev: number, accepted: boolean): Promise<any> {
  let s: any = null;
  await expect.poll(async () => (s = await psrpSensor(api, dev)) !== null, { timeout: 60_000, message: 'the PowerShell collection sensor' }).toBe(true);
  return api.put(`/api/sensors/${s.id}/risk-acceptance`, accepted ? { accepted: true, confirm: 'accept_risk' } : { accepted: false });
}

/** Deletes a device's bindings (and their sensors) and the device. */
export async function deleteExchangeDevice(api: Api, id: number): Promise<void> {
  const bs = await api.get(`/api/devices/${id}/bindings`).catch(() => ({ items: [] }));
  for (const b of bs.items ?? bs) await api.call('DELETE', `/api/bindings/${b.id}?sensors=delete&devices=delete`, undefined, [204, 404, 409, 422]);
  await api.call('DELETE', `/api/devices/${id}`, undefined, [204, 404]);
}

export async function dropOrgLab(api: Api, lab: OrgLab | null): Promise<void> {
  if (!lab) return;
  // the PSRP stub's request log (auth outcome and refusal reason per request; no secret in it) next to run.sh's logs,
  // so a CI failure at the Kerberos step can be read from the job's artifacts
  if (process.env.BACKEND_LOG) {
    const out = join(dirname(process.env.BACKEND_LOG), `psrp-stub-${lab.binding}.jsonl`);
    await psrpLog(lab.psrp)
      .then((items) => writeFileSync(out, items.map((e) => JSON.stringify(e)).join('\n') + '\n'))
      .catch(() => undefined);
  }
  // [1.11 stage D] the management cmdlets off: the risk withdrawn on the organisation's PowerShell collection sensor
  const s = await psrpSensor(api, lab.org).catch(() => null);
  if (s) await api.call('PUT', `/api/sensors/${s.id}/risk-acceptance`, { accepted: false }, [200, 404, 422]).catch(() => undefined);
  for (const id of [lab.org, ...Object.values(lab.members)]) await deleteExchangeDevice(api, id).catch(() => undefined);
  lab.stop();
}
