// [infra-S3] E2E helpers for the WS-Man (WinRM) simulator (tests/sim/winrm; README.md there): start it with a
// per-run password (piped on stdin, never on a command line or in a file), drive its control API (services,
// event-log records, registry, request log), the read-only proof on its request log, and the API steps that make
// a Windows server device with a `winrm` credential and bind `windows_server`.
import { expect } from '@playwright/test';
import { spawn, type ChildProcess } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { request as httpsRequest } from 'node:https';
import { join } from 'node:path';
import { Api, uid } from './helpers';

const ROOT = join(__dirname, '..', '..', '..');
export const WINRM_DIR = join(ROOT, 'tests', 'sim', 'winrm');
const PY = process.env.PY ?? join(ROOT, 'backend', '.venv', 'bin', 'python');

export type WinrmSim = {
  ready: any;
  password: string;
  /** profile → account name (tests/sim/winrm/profiles.py): nonadmin, local_admin, domain_admin, no_wmi_acl, no_rmu */
  user: (profile?: string) => string;
  httpsPort: number;
  proc: ChildProcess;
  stop: () => void;
};

/** Starts `server.py` (Windows version fixture) with a fresh random password on stdin. */
export async function startWinrmSim(opts: { version?: string; exchange?: string } = {}): Promise<WinrmSim> {
  const password = `qa-${randomBytes(12).toString('hex')}`;
  const argv = [join(WINRM_DIR, 'server.py'), '--password-stdin', '--version', opts.version ?? '2022'];
  // [infra-S6] an Exchange server overlay of the synthetic organisation (tests/sim/winrm/README.md)
  if (opts.exchange) argv.push('--exchange', opts.exchange);
  const proc = spawn(PY, argv, { stdio: ['pipe', 'pipe', 'pipe'] });
  proc.stdin!.end(`${password}\n`);
  let err = '';
  proc.stderr!.on('data', (d) => (err += String(d)));
  const ready = await new Promise<any>((resolve, reject) => {
    let buf = '';
    const t = setTimeout(() => reject(new Error(`WinRM simulator did not start: ${err}`)), 30_000);
    proc.on('exit', (code) => {
      clearTimeout(t);
      reject(new Error(`WinRM simulator exited (${code}): ${err}`));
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
  return {
    ready,
    password,
    user: (p = 'nonadmin') => ready.profiles[p],
    httpsPort: Number(ready.https_port),
    proc,
    stop: () => proc.kill('SIGTERM'),
  };
}

/** The simulator's control API (HTTPS with the test CA; never in its request log). */
export function control(s: WinrmSim, method: string, path: string, body?: unknown): Promise<any> {
  const url = new URL(s.ready.control_url + path);
  const data = body === undefined ? undefined : JSON.stringify(body);
  return new Promise((resolve, reject) => {
    const req = httpsRequest(
      url,
      {
        method,
        ca: readFileSync(s.ready.ca_file),
        minVersion: 'TLSv1.2',
        headers: data ? { 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(data) } : {},
      },
      (res) => {
        let out = '';
        res.on('data', (d) => (out += String(d)));
        res.on('end', () => (res.statusCode === 200 ? resolve(out ? JSON.parse(out) : null) : reject(new Error(`sim ${path}: ${res.statusCode} ${out}`))));
      },
    );
    req.on('error', reject);
    if (data) req.write(data);
    req.end();
  });
}
export const simLog = async (s: WinrmSim): Promise<any[]> => (await control(s, 'GET', 'log')).items;
export const clearSimLog = (s: WinrmSim) => control(s, 'DELETE', 'log');
export const setInstances = (s: WinrmSim, cls: string, match: Record<string, unknown>, set: Record<string, unknown>) =>
  control(s, 'POST', 'instances', { class: cls, match, set });
export const addEvents = async (s: WinrmSim, log: string, ...add: unknown[]): Promise<any[]> =>
  (await control(s, 'POST', 'eventlog', { log, add })).items;
export const setRegistry = (s: WinrmSim, key: string, value: unknown) => control(s, 'POST', 'registry', { key, value });

const ALLOWED = new Set(['identify', 'enumerate', 'pull', 'release', 'invoke', 'auth']);
const CATALOG = new Set(['EnumKey', 'GetDWORDValue', 'GetStringValue', 'GetMultiStringValue', 'CheckAccess']);
/** The plan's read-only proof: only Identify / Enumerate / Pull / Release / catalog Invoke reached the server. */
export async function expectReadOnly(s: WinrmSim): Promise<void> {
  const log = await simLog(s);
  const bad = log.filter((e) => e.op === 'refused' || (e.op && !ALLOWED.has(e.op)) || (e.op === 'invoke' && !CATALOG.has(e.wmi_method)));
  expect(bad, 'only read-only WS-Man operations reach the server').toEqual([]);
}

/** The `winrm` credential body (Basic over HTTPS, this run's password, verify with the test CA). */
export function winrmCredentials(s: WinrmSim, profile = 'nonadmin'): Record<string, unknown> {
  return {
    auth: 'basic',
    username: s.user(profile),
    password: s.password,
    transport: 'https',
    port: s.httpsPort,
    verify_tls: true,
    ca_pem: readFileSync(s.ready.ca_file, 'ascii'),
  };
}

/** A server device at the simulator (host `localhost`, in its certificate) with its winrm credential. */
export async function serverDevice(api: Api, s: WinrmSim, groupId: number, profile = 'nonadmin', prefix = 'qa-win'): Promise<{ id: number; name: string }> {
  const name = uid(prefix);
  const d = await api.post('/api/devices', { group_id: groupId, name, host: 'localhost', auto_sensors: [], infra_kind: 'server' });
  await api.put(`/api/devices/${d.id}/node-credentials/winrm`, { credentials: winrmCredentials(s, profile) });
  return { id: d.id, name };
}

/** Binds `windows_server` (no acceptance unless `digest`) and waits for the first collection of the device's winrm source. */
export async function bindServer(api: Api, deviceId: number, digest?: string, template = 'windows_server'): Promise<number> {
  const b = await api.post(`/api/devices/${deviceId}/bindings`, {
    template_id: template,
    dry_run: false,
    ...(digest ? { winrm: { accept_risk_digest: digest } } : {}),
  });
  await expect
    .poll(
      async () => {
        const c = await api.get(`/api/devices/${deviceId}/infra/collection`);
        return (c.items ?? []).find((x: any) => x.source === 'winrm')?.state ?? null;
      },
      { timeout: 120_000, intervals: [2000], message: `binding ${b.id}: first WinRM collection` },
    )
    .toMatch(/^(ok|blocked)$/);
  return b.id;
}

/** What of the S3 backend is not committed yet (null = complete for `needs`). */
export async function windowsBackendMissing(api: Api, needs: ('credential' | 'servers_api' | 'conntest' | 'bind_block' | 'vendor_fields' | 'ad_import')[]): Promise<string | null> {
  const probe = async (method: string, path: string, data?: unknown): Promise<number> => (await api.ctx.fetch(path, { method, data })).status();
  for (const n of needs) {
    if (n === 'credential') {
      const kinds = await api.get('/api/connection-profiles?kind=winrm').catch(() => null);
      if (kinds === null) return 'S3-06 (credential kind winrm)';
    }
    if (n === 'servers_api' && [404, 405].includes(await probe('GET', '/api/infra/servers'))) return 'S3-08 (GET /api/infra/servers)';
    if (n === 'ad_import' && [404, 405].includes(await probe('GET', '/api/discovery/ad-import/sources'))) return 'S3-10 (AD import)';
    if (n === 'conntest') {
      const st = await probe('POST', '/api/connection-profiles/test', { kind: 'winrm', host: 'localhost' });
      if (st === 422) {
        const r = await api.ctx.fetch('/api/connection-profiles/test', { method: 'POST', data: { kind: 'winrm', host: 'localhost' } });
        if (/kind/.test(JSON.stringify(await r.json()))) return 'S3-04 (winrm connection test)';
      }
    }
  }
  return null;
}

// ------------------------------------------------------------------------------------------------ [infra-S4] cluster
// The multi-node failover-cluster simulator (tests/sim/winrm/cluster, S4-Q0; README.md there): N node instances on
// `<base + 1 + i>` sharing one cluster model, one port pair / CA for every node, a violation listener on the
// cluster's own address (`<base>`), scripted changes through the launcher's control API (127.0.0.1, plain HTTP).
export const CLUSTER_SIM = join(WINRM_DIR, 'cluster', 'cluster_sim.py');

export type ClusterNode = { name: string; host: string; control_url: string; os_version: string };
export type WinrmCluster = {
  ready: any;
  password: string;
  /** profile → account name: cluster_read (the expected setup), cluster_none, cluster_full, and the S3 profiles */
  user: (profile?: string) => string;
  name: string;
  /** the cluster's own address: a cluster device's host; nothing may connect to it */
  address: string;
  httpsPort: number;
  nodes: ClusterNode[];
  proc: ChildProcess;
  stop: () => void;
};

/**
 * Starts `cluster_sim.py` with a fresh random password on stdin. `prefix` names the cluster (`<prefix>-01`) and its
 * nodes (`<prefix>-N1` …): give each spec its own, the E2E specs share one database.
 */
export async function startWinrmCluster(opts: { prefix: string; nodes?: number; version?: string; base?: string; fullAce?: boolean }): Promise<WinrmCluster> {
  const password = `qa-${randomBytes(12).toString('hex')}`;
  const argv = [CLUSTER_SIM, '--password-stdin', '--nodes', String(opts.nodes ?? 3), '--version', opts.version ?? '2022',
    '--base-address', opts.base ?? '127.0.0.150', '--name-prefix', opts.prefix];
  if (opts.fullAce) argv.push('--full-ace');
  const proc = spawn(PY, argv, { stdio: ['pipe', 'pipe', 'pipe'] });
  proc.stdin!.end(`${password}\n`);
  let err = '';
  proc.stderr!.on('data', (d) => (err += String(d)));
  const ready = await new Promise<any>((resolve, reject) => {
    let buf = '';
    const t = setTimeout(() => reject(new Error(`WinRM cluster simulator did not start: ${err}`)), 60_000);
    proc.on('exit', (code) => {
      clearTimeout(t);
      reject(new Error(`WinRM cluster simulator exited (${code}): ${err}`));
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
  return {
    ready,
    password,
    user: (p = 'cluster_read') => ready.profiles[p],
    name: ready.cluster,
    address: ready.address,
    httpsPort: Number(ready.https_port),
    nodes: ready.nodes,
    proc,
    stop: () => proc.kill('SIGTERM'),
  };
}

/** The launcher's control API (plain HTTP on 127.0.0.1). */
export async function clusterControl(c: WinrmCluster, method: string, path: string, body?: unknown): Promise<any> {
  const r = await fetch(c.ready.control_url + path, {
    method,
    headers: body === undefined ? {} : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await r.text();
  if (r.status !== 200) throw new Error(`cluster sim ${path}: ${r.status} ${text}`);
  return text ? JSON.parse(text) : null;
}
/** One scripted change of the shared model (failover, node_down, node_up, pause, fail_resource, add_event, …). */
export const clusterScenario = async (c: WinrmCluster, op: string, kw: Record<string, unknown> = {}): Promise<any> =>
  (await clusterControl(c, 'POST', 'scenario', { op, ...kw })).result;
export const clusterViolations = async (c: WinrmCluster): Promise<any[]> => (await clusterControl(c, 'GET', 'violations')).items;

/** A node as a `WinrmSim`-shaped handle for the S3 control helpers (log, eventlog, …) on its own control listener. */
export function clusterNode(c: WinrmCluster, name: string): WinrmSim {
  const n = c.nodes.find((x) => x.name === name);
  if (!n) throw new Error(`no node ${name}`);
  return {
    ready: { ...c.ready, control_url: n.control_url },
    password: c.password,
    user: c.user,
    httpsPort: c.httpsPort,
    proc: c.proc,
    stop: () => undefined,
  };
}

/** No connection to the cluster's own address, and only read-only WS-Man operations on every node. */
export async function expectClusterReadOnly(c: WinrmCluster): Promise<void> {
  expect(await clusterViolations(c), "nothing connects to the cluster's own address").toEqual([]);
  for (const n of c.nodes) await expectReadOnly(clusterNode(c, n.name));
}

/** The `winrm` credential body for the cluster's nodes (one port, one CA for all of them). */
export function clusterCredentials(c: WinrmCluster, profile = 'cluster_read'): Record<string, unknown> {
  return {
    auth: 'basic',
    username: c.user(profile),
    password: c.password,
    transport: 'https',
    port: c.httpsPort,
    verify_tls: true,
    ca_pem: readFileSync(c.ready.ca_file, 'ascii'),
  };
}

/** A server device for a node (named as the node — matching is by name —, host = the node's address, its credential). */
export async function clusterNodeDevice(api: Api, c: WinrmCluster, node: string, groupId: number, profile = 'cluster_read'): Promise<number> {
  const n = c.nodes.find((x) => x.name === node)!;
  const d = await api.post('/api/devices', { group_id: groupId, name: node, host: n.host, auto_sensors: [], infra_kind: 'server' });
  await api.put(`/api/devices/${d.id}/node-credentials/winrm`, { credentials: clusterCredentials(c, profile) });
  return d.id;
}
