// [infra-S5] E2E helpers for the TDS stub (tests/sim/tds; README.md there): start it with a per-run password (piped
// on stdin, never on a command line or in a file) answering the product's shipped statements (`--mssql-catalog`),
// read its request log through its control API (127.0.0.1, plain HTTP, nothing secret in it), the read-only proof,
// and the API steps that make a SQL Server device with a `db` credential and bind `mssql_instance`.
import { expect } from '@playwright/test';
import { spawn, type ChildProcess } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { Api, uid } from './helpers';

const ROOT = join(__dirname, '..', '..', '..');
export const TDS_STUB = join(ROOT, 'tests', 'sim', 'tds', 'tds_stub.py');
const PY = process.env.PY ?? join(ROOT, 'backend', '.venv', 'bin', 'python');

export type TdsStub = {
  ready: any;
  password: string;
  port: number;
  proc: ChildProcess;
  stop: () => void;
};

export type StubOptions = {
  version?: string; // 2016 | 2017 | 2019 | 2022 | 2025 | express
  profile?: 'readonly' | 'sysadmin' | 'db_owner_in_one' | 'write_grant' | 'unreadable';
  topology?: 'standalone' | 'ag_replica' | 'fci';
  instanceName?: string;
};

/** Starts `tds_stub.py` (certificate CN `localhost`, the device's host) with a fresh random password on stdin. */
export async function startTdsStub(opts: StubOptions = {}): Promise<TdsStub> {
  const password = `qa-${randomBytes(12).toString('hex')}`;
  const state = mkdtempSync(join(tmpdir(), 'qa-tds-'));
  const argv = [TDS_STUB, '--password-stdin', '--mssql-catalog', '--control', '--server-name', 'localhost',
    '--state-dir', state, '--version', opts.version ?? '2022', '--profile', opts.profile ?? 'readonly',
    '--topology', opts.topology ?? 'standalone'];
  if (opts.instanceName) argv.push('--instance-name', opts.instanceName);
  const proc = spawn(PY, argv, { stdio: ['pipe', 'pipe', 'pipe'] });
  proc.stdin!.end(`${password}\n`);
  let err = '';
  proc.stderr!.on('data', (d) => (err += String(d)));
  const ready = await new Promise<any>((resolve, reject) => {
    let buf = '';
    const t = setTimeout(() => reject(new Error(`TDS stub did not start: ${err}`)), 30_000);
    proc.on('exit', (code) => {
      clearTimeout(t);
      reject(new Error(`TDS stub exited (${code}): ${err}`));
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
    port: Number(ready.port),
    proc,
    stop: () => {
      proc.kill('SIGTERM');
      setTimeout(() => rmSync(state, { recursive: true, force: true }), 2000);
    },
  };
}

async function control(s: TdsStub, method: string, path: string, body?: unknown): Promise<any> {
  const r = await fetch(s.ready.control_url + path, {
    method,
    headers: body === undefined ? {} : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (r.status !== 200) throw new Error(`tds stub ${path}: ${r.status} ${await r.text()}`);
  return r.json();
}
/** The stub's request log: `entries` (connect / prelogin / tls_done / login7 / batch …), `violations`, `catalog_query_ids`. */
export const stubLog = (s: TdsStub): Promise<{ entries: any[]; violations: any[]; catalog_query_ids: string[] }> => control(s, 'GET', '/log');
export const setTable = (s: TdsStub, name: string, rows: unknown) => control(s, 'POST', '/tables', { name, rows });

/** The plan's read-only proof: only our session batch, `USE [db];` and shipped catalog statements reached the server;
 *  every LOGIN7 inside TLS; the run's password in no log line. */
export async function expectSqlReadOnly(s: TdsStub): Promise<void> {
  const log = await stubLog(s);
  expect(log.violations, 'no statement outside the shipped catalog').toEqual([]);
  const kinds = new Set(log.entries.filter((e) => e.stage === 'batch').map((e) => e.kind));
  for (const k of kinds) expect(['session', 'use', 'catalog'], `batch kind ${k}`).toContain(k);
  expect(log.entries.filter((e) => e.stage === 'login7' && !e.encrypted), 'LOGIN7 only inside TLS').toEqual([]);
  expect(JSON.stringify(log)).not.toContain(s.password);
}

/** The `db` credential body: SQL login over TLS pinned to the stub's certificate (no port: a binding names it). */
export function dbCredentials(s: TdsStub, withPort = true): Record<string, unknown> {
  return {
    auth: 'sql',
    username: s.ready.username,
    password: s.password,
    ...(withPort ? { port: s.port } : {}),
    encrypt: 'mandatory',
    verify_tls: false,
    pinned_sha256: s.ready.cert_sha256,
  };
}

/** A server device at the stub (host `localhost`, the certificate's CN) with its `db` credential. */
export async function sqlDevice(api: Api, s: TdsStub, groupId: number, prefix = 'qa-sql'): Promise<{ id: number; name: string }> {
  const name = uid(prefix);
  const d = await api.post('/api/devices', { group_id: groupId, name, host: 'localhost', auto_sensors: [], infra_kind: 'server' });
  await api.put(`/api/devices/${d.id}/node-credentials/db`, { credentials: dbCredentials(s) });
  return { id: d.id, name };
}

/** Binds `mssql_instance` and waits for the first collection of the device's `db` source (`ok` or `blocked`). */
export async function bindSql(api: Api, deviceId: number, extra: Record<string, unknown> = {}): Promise<number> {
  const b = await api.post(`/api/devices/${deviceId}/bindings`, { template_id: 'mssql_instance', dry_run: false, ...extra });
  await expect
    .poll(
      async () => {
        const c = await api.get(`/api/devices/${deviceId}/infra/collection`);
        return (c.items ?? []).find((x: any) => x.source === 'db')?.state ?? null;
      },
      { timeout: 120_000, intervals: [2000], message: `binding ${b.id}: first SQL Server collection` },
    )
    .toMatch(/^(ok|blocked)$/);
  return b.id;
}

/** Deletes a device's bindings (and their sensors) and the device. */
export async function deleteSqlDevice(api: Api, id: number): Promise<void> {
  const bs = await api.get(`/api/devices/${id}/bindings`).catch(() => ({ items: [] }));
  for (const b of bs.items ?? bs) await api.call('DELETE', `/api/bindings/${b.id}?sensors=delete&devices=delete`, undefined, [204, 404, 409, 422]);
  await api.call('DELETE', `/api/devices/${id}`, undefined, [204, 404]);
}
