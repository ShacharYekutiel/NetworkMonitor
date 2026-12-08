// [infra-S7] E2E helpers for the SharePoint simulators (S7-Q4), the S7-Q0…Q2 sims wired into the E2E lab the way
// lib/exchangeSim.ts wires S6's:
// - the HTTP mock of a farm's web applications (tests/sim/sharepoint_http.py): a "load balancer" listener and one per
//   member server on consecutive loopback addresses (SE farm: base .190 = the LB, .191-.193 = QA-SPSE-01…03), one
//   HTTPS and one HTTP port shared by every listener; its certificates are signed with run.sh's test CA
//   (`--ca-dir $CERTS_DIR`, trusted by the backend through NETMON_EXTRA_CA_FILE), so the farm's checks — through the
//   farm address and on each member, which never carry a credential — verify as against a corporate CA;
// - one WS-Man sim per SharePoint server (tests/sim/winrm/server.py `--sharepoint SERVER`, the overlay's OS fixture),
//   listening on that server's mock address (`--host`), so the member device's host serves WinRM and its web
//   applications; a per-run password on stdin;
// - the TDS stub serving the farm's SQL instance (`--capture tests/sim/tds/fixtures/sharepoint_<v>.json` with the
//   shipped `mssql_instance` statements): the content databases of the farm card and the `content_dbs` view;
// - the read-only proofs: no `Authorization` / `Cookie` header, no method but GET, no followed redirect at the HTTP
//   mock; only read-only WS-Man operations and never the registry `dsn` value at the WS-Man sims.
// Nothing here is a product change; every password is generated per run and piped on stdin.
import { expect } from '@playwright/test';
import { spawn, type ChildProcess } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import { existsSync, mkdtempSync, readFileSync, readdirSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { Api, uid } from './helpers';
import { type TdsStub } from './tdsSim';
import { control as winrmControl, expectReadOnly as expectWinrmReadOnly, winrmCredentials, type WinrmSim } from './winrmSim';

const ROOT = join(__dirname, '..', '..', '..');
const SIM = join(ROOT, 'tests', 'sim');
const SP_DIR = join(SIM, 'winrm', 'sharepoint');
const PY = process.env.PY ?? join(ROOT, 'backend', '.venv', 'bin', 'python');

/** The synthetic SE farm (tests/sim/winrm/sharepoint/farm.py). */
export const SE = {
  farm: 'QA-SPFARM-SE',
  farmId: 'f4aac58d-91b9-5b98-91c4-b99f1e316c0c',
  build: '16.0.20326.20278',
  servers: ['QA-SPSE-01', 'QA-SPSE-02', 'QA-SPSE-03'],
  /** the server of another SE farm (same version, another farm id) */
  other: 'QA-SPSE-11',
  /** tests/sim/tds/fixtures/sharepoint_se.json `content_dbs` */
  contentDbs: [
    'SharePoint_AdminContent_a8da8c30288e546a9d47fde8e6a4c39e',
    'WSS_Content_Intranet',
    'WSS_Content_Teams',
    'WSS_Content_Legacy',
    'SP_Content_MySites',
    'SP_Content_Portal',
  ],
  /** over the item-34 default of 200 GB */
  bigDb: 'WSS_Content_Legacy',
} as const;
/** The SE farm's mock addresses: the LB at .190, the farm's servers after it, the other farm's server at .200. */
export const SE_BASE = '127.0.0.190';
export const SE2_BASE = '127.0.0.200';

const pw = () => `qa-${randomBytes(12).toString('hex')}`;

async function spawnReady(argv: string[], stdin: string | null, what: string): Promise<{ ready: any; proc: ChildProcess }> {
  const proc = spawn(PY, argv, { stdio: ['pipe', 'pipe', 'pipe'] });
  proc.stdin!.end(stdin === null ? '' : `${stdin}\n`);
  let err = '';
  proc.stderr!.on('data', (d) => (err += String(d)));
  const ready = await new Promise<any>((resolve, reject) => {
    let buf = '';
    const t = setTimeout(() => reject(new Error(`${what} did not start: ${err.slice(-2000)}`)), 60_000);
    proc.on('exit', (code) => {
      clearTimeout(t);
      reject(new Error(`${what} exited (${code}): ${err.slice(-2000)}`));
    });
    proc.stdout!.on('data', (d) => {
      buf += String(d);
      const m = /^READY (\{.*\})$/m.exec(buf);
      if (m) {
        clearTimeout(t);
        resolve(JSON.parse(m[1]));
      }
    });
  });
  return { ready, proc };
}

// ------------------------------------------------------------------------------------------------ HTTP mock
export type SpHttp = {
  ready: any;
  /** the HTTPS / HTTP port of every listener */
  port: number;
  httpPort: number;
  /** `lb` or a server name → its loopback address */
  address: (listener: string) => string;
  stop: () => void;
};

export async function startSpHttp(farm: string = SE.farm, base: string = SE_BASE): Promise<SpHttp> {
  const certs = process.env.CERTS_DIR;
  if (!certs) throw new Error('CERTS_DIR is not set (run through tests/e2e/run.sh)');
  const { ready, proc } = await spawnReady(
    [join(SIM, 'sharepoint_http.py'), '--farm', farm, '--base-address', base, '--ca-dir', certs],
    null,
    `SharePoint HTTP mock (${farm})`,
  );
  return {
    ready,
    port: Number(ready.port),
    httpPort: Number(ready.http_port),
    address: (l) => ready.listeners[l].address,
    stop: () => proc.kill('SIGTERM'),
  };
}

async function httpControl(h: SpHttp, method: string, path: string, body?: unknown): Promise<any> {
  const r = await fetch(h.ready.control_url + path, {
    method,
    headers: body === undefined ? {} : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await r.text();
  if (r.status !== 200) throw new Error(`SharePoint mock ${path}: ${r.status} ${text}`);
  return text ? JSON.parse(text) : null;
}
/** The request entries (no handshake / fault stage entries). */
export const spRequests = async (h: SpHttp): Promise<any[]> =>
  ((await httpControl(h, 'GET', 'log')).items as any[]).filter((e) => !('stage' in e));
export const spClearLog = (h: SpHttp) => httpControl(h, 'DELETE', 'log');
export const spFaults = (h: SpHttp, ...faults: unknown[]) => httpControl(h, 'PUT', 'faults', { faults });
export const spClearFaults = (h: SpHttp) => httpControl(h, 'DELETE', 'faults');

/** NL-1 / NL-4 at the mock: no credential, no cookie, GET only, no redirect followed. */
export async function expectHttpReadOnly(h: SpHttp): Promise<void> {
  expect((await httpControl(h, 'GET', 'violations')).items, 'no Authorization / Cookie / non-GET / followed redirect').toEqual([]);
  for (const e of await spRequests(h)) expect(e.authorization, `request ${e.seq} carries no Authorization`).toBe(false);
}

// ------------------------------------------------------------------------------------------------ WS-Man sims
/** The overlay of a server (its OS fixture is the sim's --version). */
export function overlay(server: string): any {
  for (const v of readdirSync(SP_DIR)) {
    const f = join(SP_DIR, v, `${server}.json`);
    if (existsSync(f)) return JSON.parse(readFileSync(f, 'utf8'));
  }
  throw new Error(`no SharePoint overlay ${server}`);
}

/** A WS-Man sim with the server's SharePoint overlay on `host` (its HTTP mock address). */
export async function startSpServer(server: string, host: string, acl?: string): Promise<WinrmSim> {
  const password = pw();
  const state = mkdtempSync(join(tmpdir(), 'qa-spwinrm-'));
  const argv = [join(SIM, 'winrm', 'server.py'), '--password-stdin', '--version', overlay(server).os_fixture, '--host', host,
    '--sharepoint', server, '--state-dir', state];
  if (acl) argv.push('--sharepoint-acl', acl);
  const { ready, proc } = await spawnReady(argv, password, `WS-Man sim (${server})`);
  return {
    ready,
    password,
    user: (p = 'nonadmin') => ready.profiles[p],
    httpsPort: Number(ready.https_port),
    proc,
    stop: () => {
      proc.kill('SIGTERM');
      setTimeout(() => rmSync(state, { recursive: true, force: true }), 2000);
    },
  };
}

/** Only read-only WS-Man operations, and never the `dsn` registry value (the sim's forbidden_value_read). */
export async function expectServerReadOnly(s: WinrmSim): Promise<void> {
  await expectWinrmReadOnly(s);
  expect((await winrmControl(s, 'GET', 'violations')).items ?? [], 'the dsn value is never read').toEqual([]);
}

// ------------------------------------------------------------------------------------------------ TDS stub
/** The TDS stub answering the shipped `mssql_instance` statements from the farm's SQL fixture. */
export async function startSpTds(version: 'se' | '2019' | '2016' = 'se'): Promise<TdsStub> {
  const password = pw();
  const state = mkdtempSync(join(tmpdir(), 'qa-sptds-'));
  const { ready, proc } = await spawnReady(
    [join(SIM, 'tds', 'tds_stub.py'), '--password-stdin', '--mssql-catalog', '--control', '--server-name', 'localhost',
      '--state-dir', state, '--capture', join(SIM, 'tds', 'fixtures', `sharepoint_${version}.json`)],
    password,
    'TDS stub (SharePoint)',
  );
  return {
    ready,
    password,
    port: Number(ready.port),
    proc,
    stop: () => {
      proc.kill('SIGTERM');
      setTimeout(() => rmSync(state, { recursive: true, force: true }), 2000);
    },
  };
}

// ------------------------------------------------------------------------------------------------ the lab
export type SpLab = {
  http: SpHttp;
  /** the other farm's mock (QA-SPSE-11), when asked */
  http2: SpHttp | null;
  servers: Record<string, WinrmSim>;
  stop: () => void;
};

/** The SE farm's HTTP mock and its three servers' WS-Man sims (+ QA-SPSE-11 of another farm with `other`). */
export async function startSpLab(opts: { other?: boolean } = {}): Promise<SpLab> {
  const started: { stop: () => void }[] = [];
  try {
    const http = await startSpHttp(SE.farm, SE_BASE);
    started.push(http);
    const servers: Record<string, WinrmSim> = {};
    for (const s of SE.servers) {
      servers[s] = await startSpServer(s, http.address(s));
      started.push(servers[s]);
    }
    let http2: SpHttp | null = null;
    if (opts.other) {
      http2 = await startSpHttp('QA-SPFARM-SE2', SE2_BASE);
      started.push(http2);
      servers[SE.other] = await startSpServer(SE.other, http2.address(SE.other));
      started.push(servers[SE.other]);
    }
    return { http, http2, servers, stop: () => started.forEach((x) => x.stop()) };
  } catch (e) {
    started.forEach((x) => x.stop());
    throw e;
  }
}

// ------------------------------------------------------------------------------------------------ API steps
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

/** A server device named as the sim's server (matching is by name), host = its address, with its winrm credential. */
export async function spServerDevice(api: Api, lab: SpLab, server: string, groupId: number, name = server): Promise<number> {
  const s = lab.servers[server];
  const d = await api.post('/api/devices', { group_id: groupId, name, host: hostOf(lab, server), auto_sensors: [], infra_kind: 'server' });
  await api.put(`/api/devices/${d.id}/node-credentials/winrm`, { credentials: winrmCredentials(s) });
  return d.id;
}
function hostOf(lab: SpLab, server: string): string {
  return server === SE.other ? lab.http2!.address(server) : lab.http.address(server);
}

/** The binding's view page (as the UI reads it). */
export const viewPage = (api: Api, binding: number, view: string, q = ''): Promise<any> =>
  api.get(`/api/bindings/${binding}/views/${view}${q ? `?${q}` : ''}`);

/** Binds `sharepoint_server` and waits for its stored `setup` row (the farm identity the farm bind reads). */
export async function bindSpServer(api: Api, dev: number): Promise<number> {
  const b = await api.post(`/api/devices/${dev}/bindings`, { template_id: 'sharepoint_server', dry_run: false });
  await expect
    .poll(async () => (await viewPage(api, b.id, 'setup').catch(() => ({ rows: [] }))).rows?.length ?? 0, {
      timeout: 180_000,
      intervals: [2000],
      message: `binding ${b.id}: the first SharePoint setup row`,
    })
    .toBeGreaterThan(0);
  return b.id;
}

/** The `web_apps` items of the SE farm's mock: `intranet` (https, 401; 503 on QA-SPSE-02), `my` (https, a certificate
 *  10 days from expiry), `teams` (http). */
export function seWebApps(h: SpHttp, ids: string[] = ['intranet', 'my', 'teams']): Record<string, unknown>[] {
  const all: Record<string, Record<string, unknown>> = {
    intranet: { id: 'intranet', host: 'intranet.example.test', scheme: 'https', port: h.port, path: '/' },
    my: { id: 'my', host: 'my.example.test', scheme: 'https', port: h.port, path: '/' },
    teams: { id: 'teams', host: 'teams.example.test', scheme: 'http', port: h.httpPort, path: '/', cert: false },
  };
  return ids.map((i) => all[i]);
}

/** Deletes a device's bindings (and their sensors) and the device. */
export async function deleteSpDevice(api: Api, id: number): Promise<void> {
  const bs = await api.get(`/api/devices/${id}/bindings`).catch(() => ({ items: [] }));
  for (const b of bs.items ?? bs) await api.call('DELETE', `/api/bindings/${b.id}?sensors=delete&devices=delete`, undefined, [204, 404, 409, 422]);
  await api.call('DELETE', `/api/devices/${id}`, undefined, [204, 404]);
}

/** A farm (service) device at the mock's load balancer. */
export async function farmDevice(api: Api, h: SpHttp, groupId: number, prefix = 'qa-spfarm'): Promise<number> {
  return (await api.post('/api/devices', { group_id: groupId, name: uid(prefix), host: h.address('lb'), auto_sensors: [], infra_kind: 'service' })).id;
}
