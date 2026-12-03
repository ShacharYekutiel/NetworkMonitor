// [infra-S1] E2E helpers for the vSphere simulator (tests/sim/vcsim; README.md there): start vcsim (+ the privilege
// shim) for a spec, switch the shim's profile, make vCenter-user changes (vimctl.py), and the API steps that bind
// a vCenter service device. The simulator login is generated per run (test-only, never stored or printed).
import { expect } from '@playwright/test';
import { spawn, spawnSync, type ChildProcess } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { request as httpsRequest } from 'node:https';
import { join } from 'node:path';
import { Api, uid } from './helpers';

const ROOT = join(__dirname, '..', '..', '..');
export const VCSIM_DIR = join(ROOT, 'tests', 'sim', 'vcsim');
const PY = process.env.PY ?? join(ROOT, 'backend', '.venv', 'bin', 'python');

export type Vcsim = {
  ready: any;
  user: string;
  password: string;
  proc: ChildProcess;
  stop: () => void;
};

/** True when a vcsim binary is configured (VCSIM_BIN) or in fetch.sh's cache. */
export function vcsimAvailable(): boolean {
  return !!process.env.VCSIM_BIN || spawnSync('bash', [join(VCSIM_DIR, 'fetch.sh'), '--print-path']).status === 0;
}
export const VCSIM_SKIP = 'vcsim binary not found: run tests/sim/vcsim/fetch.sh (govmomi v0.56.2) or set VCSIM_BIN';

/**
 * Starts `vcsimctl.py run` (saved model `version`, shim `profile`, extra vcsim flags after `--`). A generated model
 * (`version: 'default'`) reports vCenter 6.5.0, which no vmware_vcenter variant collects: give it `about`.
 */
export async function startVcsim(opts: { version?: string; shim?: string; about?: string; args?: string[] } = {}): Promise<Vcsim> {
  const user = `qa-${randomBytes(3).toString('hex')}`;
  const password = `qa-${randomBytes(9).toString('hex')}`;
  // the password goes on stdin (--password-stdin), never on a command line
  const argv = [join(VCSIM_DIR, 'vcsimctl.py'), 'run', '--version', opts.version ?? '8.0.3', '--username', user, '--password-stdin'];
  if (opts.shim) argv.push('--shim', opts.shim);
  if (opts.about) argv.push('--about', opts.about);
  if (opts.args?.length) argv.push('--', ...opts.args);
  const proc = spawn(PY, argv, { stdio: ['pipe', 'pipe', 'pipe'] });
  proc.stdin!.end(`${password}\n`);
  let err = '';
  proc.stderr!.on('data', (d) => (err += String(d)));
  const ready = await new Promise<any>((resolve, reject) => {
    let buf = '';
    const t = setTimeout(() => reject(new Error(`vcsim did not start: ${err}`)), 120_000);
    proc.on('exit', (code) => {
      clearTimeout(t);
      reject(new Error(`vcsim exited (${code}): ${err}`));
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
  return { ready, user, password, proc, stop: () => proc.kill('SIGTERM') };
}

/** The shim's control API (test CA). */
export function shim(v: Vcsim, method: string, path: string, body?: unknown): Promise<any> {
  const url = new URL(v.ready.shim.control_url + path);
  const data = body === undefined ? undefined : JSON.stringify(body);
  return new Promise((resolve, reject) => {
    const req = httpsRequest(
      url,
      { method, ca: readFileSync(v.ready.ca_file), headers: data ? { 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(data) } : {} },
      (res) => {
        let out = '';
        res.on('data', (d) => (out += String(d)));
        res.on('end', () => (res.statusCode === 200 ? resolve(out ? JSON.parse(out) : null) : reject(new Error(`shim ${path}: ${res.statusCode} ${out}`))));
      },
    );
    req.on('error', reject);
    if (data) req.write(data);
    req.end();
  });
}
export const shimProfile = (v: Vcsim, profile: string) => shim(v, 'PUT', 'profile', { profile });

/** A vCenter user's change on vcsim (tests/sim/vcsim/vimctl.py). */
export function vim(v: Vcsim, action: string, ...args: string[]): any {
  const r = spawnSync(PY, [join(VCSIM_DIR, 'vimctl.py'), JSON.stringify(v.ready), action, ...args, '--user', v.user, '--password-stdin'], {
    encoding: 'utf8',
    input: `${v.password}\n`,
  });
  expect(r.status, `vimctl ${action} ${args.join(' ')}: ${r.stdout} ${r.stderr}`).toBe(0);
  return JSON.parse(r.stdout.trim().split('\n').pop()!);
}

/**
 * A vCenter service device with its vsphere credential (this run's CA and login). Host `localhost` (in the test
 * certificate): every vcsim host reports 127.0.0.1 as its management address.
 */
export async function vcenterDevice(api: Api, v: Vcsim, groupId: number, prefix = 'qa-vc'): Promise<{ id: number; name: string }> {
  const name = uid(prefix);
  const d = await api.post('/api/devices', { group_id: groupId, name, host: 'localhost', auto_sensors: [], infra_kind: 'service' });
  await api.put(`/api/devices/${d.id}/node-credentials/vsphere`, {
    credentials: { username: v.user, password: v.password, port: v.ready.port, verify_tls: true, ca_pem: readFileSync(v.ready.ca_file, 'ascii') },
  });
  return { id: d.id, name };
}

/** Waits until the binding's inventory lists `hosts` hosts (an empty stale page before the first collection). */
export async function waitInventory(api: Api, binding: number, hosts = 4): Promise<void> {
  await expect
    .poll(
      async () => {
        const r = await api.get(`/api/infra/objects?type=host&binding_id=${binding}&limit=10`);
        return r.items.length;
      },
      { timeout: 120_000, intervals: [2000], message: `binding ${binding}: inventory read` },
    )
    .toBe(hosts);
}
