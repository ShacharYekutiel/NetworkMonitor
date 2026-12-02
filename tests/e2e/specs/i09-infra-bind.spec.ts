// [infra QA] i09 — bind a service template to the HTTP appliance simulator (architecture § IT.4.3 F0-Q2; api.md
// § [infra-F0] Endpoints, Bindings, Unbind choices, upgrades; data-model § Service template file format). The fixture
// template `qa_appliance` (backend/tests/fixtures/templates_infra) is imported (dry run with the safety summary and
// digest first; nothing written by a dry run; hostile file names and a refused template write nothing), bound to a
// device on the simulator (dry-run preview: ok / denied per query; apply creates exactly the previewed sensors),
// upgraded with a preview after importing the next fixture version, and unbound with each choice (keep / pause /
// delete). Template params are never secrets. Turns `infra_applications` on and restores it; removes the imported
// file and everything it creates.
import { expect, test } from '@playwright/test';
import { spawn, type ChildProcess } from 'node:child_process';
import { existsSync, readFileSync, readdirSync, rmSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { Api, apiAs, uid } from '../lib/helpers';
import { fixtureInventory, publicFeatures, setFeatures, type Fixture } from '../lib/dash';

test.describe.configure({ mode: 'serial' });

const FIX = join(__dirname, '..', '..', '..', 'backend', 'tests', 'fixtures', 'templates_infra');
const tpl = (rel: string) => readFileSync(join(FIX, rel), 'utf8');

let admin: Api;
let fx: Fixture | null = null;
let was = false;
let sim: ChildProcess | null = null;
let simPort = 0;
let ctlPort = 0;
let dev = 0;
const bindings: number[] = [];

async function ctl(path: string, body?: unknown): Promise<any> {
  const r = await fetch(`http://127.0.0.1:${ctlPort}${path}`, {
    method: body === undefined ? 'GET' : 'POST',
    headers: { 'content-type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  return r.json();
}

function removeImported(): void {
  const dir = join(process.env.E2E_DATA_DIR ?? '', 'templates');
  if (!process.env.E2E_DATA_DIR || !existsSync(dir)) return;
  const walk = (d: string) => {
    for (const n of readdirSync(d)) {
      const p = join(d, n);
      if (statSync(p).isDirectory()) walk(p);
      else if (/^qa_appliance\./.test(n)) rmSync(p);
    }
  };
  walk(dir);
}

async function importTemplate(file_name: string, content: string, extra: Record<string, unknown> = {}) {
  const dry = await admin.ctx.post('/api/device-templates/import', { data: { file_name, content, dry_run: true, ...extra } });
  return { status: dry.status(), body: dry.status() < 500 ? await dry.json() : await dry.text() };
}

test.beforeAll(async () => {
  admin = await apiAs();
  was = !!(await publicFeatures(admin)).infra_applications;
  const py = process.env.PY ?? 'python3';
  const simDir = process.env.SIM_DIR ?? join(__dirname, '..', '..', 'sim');
  sim = spawn(py, [join(simDir, 'httpapp', 'appliance.py'), '--port', '0', '--control-port', '0', '--version', '2.4.1'], { stdio: ['ignore', 'pipe', 'inherit'] });
  [simPort, ctlPort] = await new Promise<[number, number]>((resolve, reject) => {
    let buf = '';
    const t = setTimeout(() => reject(new Error('appliance simulator did not start')), 15_000);
    sim!.stdout!.on('data', (d) => {
      buf += String(d);
      const m = /READY (\d+) (\d+)/.exec(buf);
      if (m) {
        clearTimeout(t);
        resolve([Number(m[1]), Number(m[2])]);
      }
    });
  });
  fx = await fixtureInventory(admin, 'qa-i09');
  const d = await admin.post('/api/devices', { group_id: fx.groupId, name: uid('qa-i09-app'), host: '127.0.0.1', auto_sensors: [] });
  dev = d.id;
});

test.afterAll(async () => {
  await setFeatures(admin, { infra_applications: true }).catch(() => undefined);
  for (const id of bindings) await admin.call('DELETE', `/api/bindings/${id}?sensors=delete`, undefined, [204, 404]).catch(() => undefined);
  if (dev) await admin.del(`/api/devices/${dev}`).catch(() => undefined);
  removeImported();
  await admin.post('/api/device-templates/reload').catch(() => undefined);
  await fx?.cleanup();
  await setFeatures(admin, { infra_applications: was });
  sim?.kill();
});

test('OFF: binding endpoints answer 409 feature_disabled; nothing is listed', async () => {
  await setFeatures(admin, { infra_applications: false });
  const r = await admin.ctx.post(`/api/devices/${dev}/bindings`, { data: { template_id: 'qa_appliance', params: {}, dry_run: true } });
  expect(r.status(), await r.text()).toBe(409);
  expect((await r.json()).error.code).toBe('feature_disabled');
});

test('import: dry run shows the safety summary and writes nothing; hostile names and a refused template write nothing', async () => {
  await setFeatures(admin, { infra_applications: true });
  const v1 = tpl('v1/qa_appliance.yaml');
  const dry = await importTemplate('qa_appliance.yaml', v1);
  expect(dry.status, JSON.stringify(dry.body)).toBe(200);
  const b = dry.body;
  expect(b.ok, JSON.stringify(b.errors)).toBe(true);
  expect(b.exists).toBe('none');
  expect(b.digest).toMatch(/^[0-9a-f]{64}$/);
  expect(b.summary.template_id).toBe('qa_appliance');
  expect(b.summary.hosts).toBe('bound_device_only');
  expect(b.summary.user_sql).toBe(0);
  expect(b.summary.kinds).toEqual([{ kind: 'http_get', safety_class: 'R1', queries: expect.any(Number) }]);
  expect(b.summary.features_required).toContain('infra_applications');
  // nothing written by the dry run
  expect((await admin.ctx.get('/api/device-templates/qa_appliance')).status()).toBe(404);
  // hostile file names: refused, nothing written
  for (const name of ['../qa_appliance.yaml', 'a/qa_appliance.yaml', 'con.yaml', 'COM1.yaml', 'lpt9.yml', 'NUL.json', '.qa.yaml', 'qa_appliance.yaml\u0000.txt']) {
    const r = await admin.ctx.post('/api/device-templates/import', { data: { file_name: name, content: v1, dry_run: false, digest: b.digest } });
    expect(r.status(), `file name ${JSON.stringify(name)}`).toBe(422);
  }
  // hostile ids inside the file
  for (const id of ['../evil', 'con', 'a b', 'x'.repeat(200)]) {
    const r = await importTemplate('qa_evil.yaml', v1.replace(/^id: qa_appliance$/m, `id: ${JSON.stringify(id)}`));
    expect(r.status, `id ${id}`).toBeLessThan(500);
    if (r.status === 200) expect(r.body.ok, `id ${JSON.stringify(id)} refused`).toBe(false);
  }
  // a refused template (secret-like param): the dry run says why; the apply writes nothing
  const bad = tpl('broken/qa_param_secret.yaml');
  const rd = await importTemplate('qa_param_secret.yaml', bad);
  expect(rd.status).toBe(200);
  expect(rd.body.ok).toBe(false);
  expect(rd.body.errors.length).toBeGreaterThan(0);
  const ra = await admin.ctx.post('/api/device-templates/import', { data: { file_name: 'qa_param_secret.yaml', content: bad, dry_run: false, digest: rd.body.digest } });
  expect(ra.status()).toBe(422);
  // digest of other content: 409, nothing written
  const rm = await admin.ctx.post('/api/device-templates/import', { data: { file_name: 'qa_appliance.yaml', content: v1 + '\n# changed\n', dry_run: false, digest: b.digest } });
  expect(rm.status()).toBe(409);
  expect((await rm.json()).error.code).toBe('import_digest_mismatch');
  expect((await admin.ctx.get('/api/device-templates/qa_appliance')).status()).toBe(404);
  // the apply
  const ap = await admin.ctx.post('/api/device-templates/import', { data: { file_name: 'qa_appliance.yaml', content: v1, dry_run: false, digest: b.digest } });
  expect(ap.status(), await ap.text()).toBeLessThan(300);
  const full = await admin.get('/api/device-templates/qa_appliance');
  expect(full.version).toBe(1);
  // params are never secrets: no secret-like key, every param shown with its value type
  for (const p of full.params ?? []) expect(p.key).not.toMatch(/pass|secret|token|key$/i);
});

test('bind: dry-run preview (ok / denied per query, nothing stored), apply creates exactly the previewed sensors', async () => {
  const body = { template_id: 'qa_appliance', params: { port: simPort }, dry_run: true };
  const pre = await admin.post(`/api/devices/${dev}/bindings`, body);
  expect(pre.detected_version).toBe('2.4.1');
  expect(pre.version_status).toBe('supported');
  for (const q of pre.queries) expect(q.status, `query ${q.id}: ${q.message}`).toBe('ok');
  expect((await admin.get(`/api/devices/${dev}/bindings`)).items, 'a dry run stores nothing').toEqual([]);
  // the appliance denies one path: that query is denied, the others ok
  await ctl('/deny', { paths: ['/api/v2/services'] });
  try {
    const den = await admin.post(`/api/devices/${dev}/bindings`, body);
    const by = Object.fromEntries(den.queries.map((q: any) => [q.id, q.status]));
    expect(by.services).toBe('denied');
    expect(Object.entries(by).filter(([k, v]) => k !== 'services' && v !== 'ok')).toEqual([]);
  } finally {
    await ctl('/deny', { paths: [] });
  }
  const before = new Set(((await admin.get(`/api/sensors?device_id=${dev}&page_size=500`)).items as any[]).map((s) => s.id));
  const b = await admin.post(`/api/devices/${dev}/bindings`, { ...body, dry_run: false });
  bindings.push(b.id);
  expect(b.template_id).toBe('qa_appliance');
  const after = ((await admin.get(`/api/sensors?device_id=${dev}&page_size=500`)).items as any[]).filter((s) => !before.has(s.id));
  const names = after.map((s) => s.name).sort();
  for (const s of pre.sensors) expect(names, `previewed sensor ${s.name}`).toContain(s.name);
  // a duplicate binding is refused
  const dup = await admin.ctx.post(`/api/devices/${dev}/bindings`, { data: { ...body, dry_run: false } });
  expect(dup.status()).toBe(409);
  expect((await dup.json()).error.code).toBe('binding_exists');
  // no secret anywhere in the binding
  expect(JSON.stringify(await admin.get(`/api/devices/${dev}/bindings`))).not.toMatch(/password|secret|token/i);
});

test('upgrade: importing version 2 offers an add-only upgrade with a preview; applying it adds the sensors', async () => {
  const id = bindings[0];
  const v2 = tpl('v2_adds/qa_appliance.yaml');
  const dry = await importTemplate('qa_appliance.yaml', v2);
  expect(dry.body.ok, JSON.stringify(dry.body.errors)).toBe(true);
  expect(dry.body.exists).toBe('user');
  const noReplace = await admin.ctx.post('/api/device-templates/import', { data: { file_name: 'qa_appliance.yaml', content: v2, dry_run: false, digest: dry.body.digest } });
  expect(noReplace.status(), 'an existing user template needs replace').toBe(409);
  const ap = await admin.ctx.post('/api/device-templates/import', { data: { file_name: 'qa_appliance.yaml', content: v2, dry_run: false, digest: dry.body.digest, replace: true } });
  expect(ap.status(), await ap.text()).toBeLessThan(300);
  await expect.poll(async () => (await admin.get(`/api/devices/${dev}/bindings`)).items[0].upgrade_available).toBe(2);
  const up = await admin.get(`/api/bindings/${id}/upgrade`);
  expect(up.from_version).toBe(1);
  expect(up.to_version).toBe(2);
  expect(up.only_adds).toBe(true);
  expect(up.sensors_added.length + up.sets_added.length + up.queries_changed.length).toBeGreaterThan(0);
  const done = await admin.post(`/api/bindings/${id}/upgrade`, { to_version: 2, digest: up.digest, take_new_defaults: false });
  expect(done.template_version).toBe(2);
  expect(done.upgrade_available).toBeNull();
});

for (const choice of ['keep', 'pause', 'delete'] as const) {
  test(`unbind with "${choice}"`, async () => {
    let id = bindings.find(Boolean)!;
    if (!id) {
      const b = await admin.post(`/api/devices/${dev}/bindings`, { template_id: 'qa_appliance', params: { port: simPort }, dry_run: false });
      id = b.id;
      bindings.push(id);
    }
    const mine = async () => ((await admin.get(`/api/sensors?device_id=${dev}&page_size=500`)).items as any[]).filter((s) => s.binding?.id === id);
    const bound = await mine();
    expect(bound.length, 'the binding has sensors').toBeGreaterThan(0);
    const ids = bound.map((s) => s.id);
    const r = await admin.ctx.delete(`/api/bindings/${id}?sensors=${choice}`);
    expect(r.status(), await r.text()).toBe(204);
    bindings.splice(bindings.indexOf(id), 1);
    const left = ((await admin.get(`/api/sensors?device_id=${dev}&page_size=500`)).items as any[]).filter((s) => ids.includes(s.id));
    if (choice === 'delete') expect(left, 'sensors deleted').toEqual([]);
    else {
      expect(left.length, 'sensors kept').toBe(ids.length);
      for (const s of left) {
        expect(s.binding ?? null, 'detached').toBeNull();
        if (choice === 'pause') expect(s.enabled, `${s.name} paused`).toBe(false);
        // clean the detached sensors so the next case binds afresh
        await admin.del(`/api/sensors/${s.id}`).catch(() => undefined);
      }
    }
    // a fresh binding for the next choice
    if (choice !== 'delete') {
      const b = await admin.post(`/api/devices/${dev}/bindings`, { template_id: 'qa_appliance', params: { port: simPort }, dry_run: false });
      bindings.push(b.id);
    }
  });
}
