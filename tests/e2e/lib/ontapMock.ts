// [infra-S2] E2E helpers for the ONTAP REST mock (tests/sim/ontap; README.md there): start it with a per-run
// password (piped on stdin, never on a command line or in a file), drive its control API (faults, EMS events,
// record changes, request log), and the API steps that bind a `netapp_ontap` cluster device.
import { expect } from '@playwright/test';
import { spawn, type ChildProcess } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { request as httpsRequest } from 'node:https';
import { join } from 'node:path';
import { Api, uid } from './helpers';

const ROOT = join(__dirname, '..', '..', '..');
export const ONTAP_DIR = join(ROOT, 'tests', 'sim', 'ontap');
const PY = process.env.PY ?? join(ROOT, 'backend', '.venv', 'bin', 'python');

export type OntapMock = {
  ready: any;
  password: string;
  /** profile → account name (tests/sim/ontap/profiles.py) */
  user: (profile?: string) => string;
  proc: ChildProcess;
  stop: () => void;
};

/** Starts `server.py` (release, scale profile) with a fresh random password on stdin. */
export async function startOntapMock(opts: { release?: string; scale?: boolean } = {}): Promise<OntapMock> {
  const password = `qa-${randomBytes(12).toString('hex')}`;
  const argv = [join(ONTAP_DIR, 'server.py'), '--password-stdin', '--release', opts.release ?? '9.12.1'];
  if (opts.scale) argv.push('--scale');
  const proc = spawn(PY, argv, { stdio: ['pipe', 'pipe', 'pipe'] });
  proc.stdin!.end(`${password}\n`);
  let err = '';
  proc.stderr!.on('data', (d) => (err += String(d)));
  const ready = await new Promise<any>((resolve, reject) => {
    let buf = '';
    const t = setTimeout(() => reject(new Error(`ONTAP mock did not start: ${err}`)), opts.scale ? 90_000 : 30_000);
    proc.on('exit', (code) => {
      clearTimeout(t);
      reject(new Error(`ONTAP mock exited (${code}): ${err}`));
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
  return { ready, password, user: (p = 'ro') => ready.profiles[p], proc, stop: () => proc.kill('SIGTERM') };
}

/** The mock's control API (test CA). */
export function control(m: OntapMock, method: string, path: string, body?: unknown): Promise<any> {
  const url = new URL(m.ready.control_url + path);
  const data = body === undefined ? undefined : JSON.stringify(body);
  return new Promise((resolve, reject) => {
    const req = httpsRequest(
      url,
      {
        method,
        ca: readFileSync(m.ready.ca_file),
        minVersion: 'TLSv1.2',
        headers: data ? { 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(data) } : {},
      },
      (res) => {
        let out = '';
        res.on('data', (d) => (out += String(d)));
        res.on('end', () => (res.statusCode === 200 ? resolve(out ? JSON.parse(out) : null) : reject(new Error(`mock ${path}: ${res.statusCode} ${out}`))));
      },
    );
    req.on('error', reject);
    if (data) req.write(data);
    req.end();
  });
}
export const mockLog = async (m: OntapMock): Promise<any[]> => (await control(m, 'GET', 'log')).items;
export const clearMockLog = (m: OntapMock) => control(m, 'DELETE', 'log');
export const setFaults = (m: OntapMock, ...faults: unknown[]) => control(m, 'PUT', 'faults', { faults });
export const addEms = async (m: OntapMock, ...events: unknown[]): Promise<any[]> => (await control(m, 'POST', 'ems', { events })).items;
export const updateRecord = (m: OntapMock, path: string, key: string, set: Record<string, unknown>) =>
  control(m, 'POST', 'records', { path, key, set });

/** The `storage_api` credential body of a profile account (this run's password; verify with the test CA). */
export function storageCredentials(m: OntapMock, profile = 'ro'): Record<string, unknown> {
  return {
    auth: 'basic',
    username: m.user(profile),
    password: m.password,
    port: m.ready.port,
    verify_tls: true,
    ca_pem: readFileSync(m.ready.ca_file, 'ascii'),
  };
}

/** A service device at the mock (host `localhost`, in the test certificate) with its storage_api credential. */
export async function clusterDevice(api: Api, m: OntapMock, groupId: number, profile = 'ro', prefix = 'qa-ontap'): Promise<{ id: number; name: string }> {
  const name = uid(prefix);
  const d = await api.post('/api/devices', { group_id: groupId, name, host: 'localhost', auto_sensors: [], infra_kind: 'service' });
  await api.put(`/api/devices/${d.id}/node-credentials/storage_api`, { credentials: storageCredentials(m, profile) });
  return { id: d.id, name };
}

/** Binds netapp_ontap (no acceptance unless `digest`) and waits for its first collection to be ok. */
export async function bindCluster(api: Api, deviceId: number, digest?: string): Promise<number> {
  const b = await api.post(`/api/devices/${deviceId}/bindings`, {
    template_id: 'netapp_ontap',
    dry_run: false,
    storage: digest ? { accept_risk_digest: digest } : {},
  });
  await expect
    .poll(async () => (await api.get(`/api/infra/storage/${b.id}`)).collection?.state ?? null, {
      timeout: 120_000,
      intervals: [2000],
      message: `binding ${b.id}: first collection`,
    })
    .toMatch(/^(ok|blocked)$/);
  return b.id;
}

/** Why the S2 backend cannot run these specs yet (null when it can): the template and the storage routes. */
export async function storageBackendMissing(api: Api): Promise<string | null> {
  const tpl = await api.ctx.get('/api/device-templates/netapp_ontap');
  if (!tpl.ok()) return `template netapp_ontap not available (${tpl.status()}; S2-08)`;
  const src = await api.ctx.get('/api/infra/storage');
  if (src.status() === 404) return 'GET /api/infra/storage not built (S2-07)';
  return null;
}
