// [infra QA] i09 — bind a service template to the HTTP appliance simulator (architecture § IT.4.3 F0-Q2; api.md
// § [infra-F0] Endpoints, Bindings, Unbind choices, upgrades; data-model § Service template file format). The fixture
// template `qa_appliance` (backend/tests/fixtures/templates_infra) is imported (dry run with the safety summary and
// digest first; nothing written by a dry run; hostile file names and a refused template write nothing), bound to a
// device on the simulator (dry-run preview: ok / denied per query; apply creates exactly the previewed sensors),
// upgraded with a preview after importing the next fixture version, and unbound with each choice (keep / pause /
// delete). Template params are never secrets. Instance sets (F0-05, data-model § Sync) with the fixture `qa_sets`:
// preview and sync agree on the counts, the per-set cap bites (API and the preview in the bind dialog), an
// attributes-only set creates no per-row sensor, a rollup over it has its value, and a disappeared instance is kept
// with present = false and its sensor down "Instance no longer present". [1.11 stage D] No area toggle any more
// (api.md § [1.11 stage D] "What is removed"): the binding endpoints are always available. Removes the imported files
// and everything it creates.
import { expect, test } from '@playwright/test';
import { spawn, type ChildProcess } from 'node:child_process';
import { existsSync, readFileSync, readdirSync, rmSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { ADMIN, Api, BASE_URL, apiAs, loginViaApi, uid, openServiceBind } from '../lib/helpers';
import { fixtureInventory, restoreAccount, saveAccount, setLook, tr, type Fixture } from '../lib/dash';

test.describe.configure({ mode: 'serial' });

const FIX = join(__dirname, '..', '..', '..', 'backend', 'tests', 'fixtures', 'templates_infra');
const tpl = (rel: string) => readFileSync(join(FIX, rel), 'utf8');

let admin: Api;
let fx: Fixture | null = null;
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
      else if (/^qa_(appliance|sets)\./.test(n)) rmSync(p);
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
  const py = process.env.PY ?? 'python3';
  const simDir = process.env.SIM_DIR ?? join(__dirname, '..', '..', 'sim');
  sim = spawn(py, [join(simDir, 'httpapp', 'appliance.py'), '--port', '0', '--control-port', '0', '--version', '2.4.1'], { stdio: ['ignore', 'pipe', 'inherit'] });
  sim.on('exit', (code, signal) => console.error(`[qa] appliance simulator exited: code ${code}, signal ${signal}`));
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
  for (const id of bindings) await admin.call('DELETE', `/api/bindings/${id}?sensors=delete`, undefined, [204, 404]).catch(() => undefined);
  if (dev) await admin.del(`/api/devices/${dev}`).catch(() => undefined);
  removeImported();
  await admin.post('/api/device-templates/reload').catch(() => undefined);
  await fx?.cleanup();
  sim?.kill();
});

test('[1.11 stage D] no area toggle: the retired switch is ignored, the binding endpoint never answers feature_disabled', async () => {
  // PUT /api/settings ignores the retired key (api.md § [1.11 stage D] "What is removed")
  await admin.put('/api/settings', { feature_infra_applications_enabled: false });
  const s = await admin.get('/api/settings');
  expect(s, 'no area key in the settings').not.toHaveProperty('feature_infra_applications_enabled');
  const r = await admin.ctx.post(`/api/devices/${dev}/bindings`, { data: { template_id: 'qa_appliance', params: {}, dry_run: true } });
  const body = await r.text();
  expect(r.status(), body).not.toBe(409);
  expect(body).not.toContain('feature_disabled');
});

test('import: dry run shows the safety summary and writes nothing; hostile names and a refused template write nothing', async () => {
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
  // [1.11 stage D] the retired area toggles are not required any more (always available)
  expect(b.summary.features_required).toEqual([]);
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

test('views (F0-06): the views of the binding list the set rows with the device name; sort, search, group aggregation (the vanished-instance case is in the sets test)', async () => {
  const id = bindings[0];
  const sets = async () => Object.fromEntries(((await admin.get(`/api/bindings/${id}/sets`)).items as any[]).map((s) => [s.set_key, s]));
  await expect.poll(async () => Object.values(await sets()).filter((s: any) => !s.last_sync_at).length, { timeout: 60_000 }).toBe(0);
  const b = (await admin.get(`/api/devices/${dev}/bindings`)).items.find((x: any) => x.id === id);
  expect([...b.view_ids].sort()).toEqual(['services', 'volumes']);
  const devName = (await admin.get(`/api/devices/${dev}`)).name;
  const view = (v: string, qs = '') => admin.get(`/api/bindings/${id}/views/${v}?limit=25${qs}`);
  const vol = await view('volumes');
  expect(vol.binding_id).toBe(id);
  expect(vol.columns.map((c: any) => [c.field, c.address])).toEqual([
    ['label', false], ['status', false], ['channel.used_pct', false], ['attr.mounted_on', false], ['device', true],
  ]);
  const ss = await sets();
  expect(vol.total, 'one row per stored instance').toBe(ss.volumes.counts.present + ss.volumes.counts.missing);
  expect(vol.total).toBe(4);
  expect(vol.capped).toBe(false);
  for (const r of vol.rows) {
    expect(r.device_id).toBe(dev);
    expect(r.cells.device, 'the device column is the name, never the host').toBe(devName);
  }
  // default sort: channel.used_pct desc, rows without a value last. The volumes query runs every 300 s: "sync now"
  // re-plans with the new instance sensors and collects at once
  expect((await admin.ctx.post(`/api/bindings/${id}/sync`)).status()).toBe(202);
  await expect.poll(async () => (await view('volumes')).rows.filter((r: any) => r.cells['channel.used_pct'] !== null).length, { timeout: 90_000 }).toBe(3);
  const sorted = (await view('volumes')).rows.map((r: any) => r.cells['channel.used_pct']);
  const vals = sorted.filter((x: any) => x !== null);
  expect(vals, 'desc').toEqual([...vals].sort((a: number, z: number) => z - a));
  expect(sorted[sorted.length - 1], 'the row without a sensor sorts last').toBeNull();
  expect((await view('volumes', '&sort=label&dir=asc')).rows.map((r: any) => r.cells.label)).toEqual(['archive', 'data', 'scratch', 'system']);
  expect((await view('volumes', '&q=arch')).rows.map((r: any) => r.cells.label)).toEqual(['archive']);
  const svc = await view('services');
  expect(svc.total, 'excluded rows are not stored').toBe(5);
  expect(svc.rows.map((r: any) => r.cells.label)).not.toContain('test_probe');
  const agg = await admin.get(`/api/views?template=qa_appliance&view=volumes&group_id=${fx!.groupId}&limit=25`);
  expect(agg.binding_id).toBeNull();
  expect(agg.total).toBe(4);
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

test('sets: preview and sync agree; the cap bites; attributes-only rows get no sensor; the rollup has a value; a vanished instance is kept', async ({ browser }) => {
  test.setTimeout(180_000);
  await ctl('/reset', {});
  const content = tpl('sets/qa_sets.yaml');
  const dry = await importTemplate('qa_sets.yaml', content);
  expect(dry.body.ok, JSON.stringify(dry.body.errors)).toBe(true);
  const ap = await admin.ctx.post('/api/device-templates/import', { data: { file_name: 'qa_sets.yaml', content, dry_run: false, digest: dry.body.digest } });
  expect(ap.status(), await ap.text()).toBe(201);
  const body = { template_id: 'qa_sets', params: { port: simPort } };
  const pre = await admin.post(`/api/devices/${dev}/bindings`, { ...body, dry_run: true });
  const ps = Object.fromEntries((pre.sets as any[]).map((s) => [s.set, s]));
  for (const s of pre.sets) {
    expect(s.instances, `${s.set}: instances = with_sensor + capped + rows_only`).toBe(s.with_sensor + s.capped + s.rows_only);
    expect(s.rows, `${s.set}: rows = instances + dropped`).toBe(s.instances + s.dropped.duplicate_key + s.dropped.missing_key + s.dropped.excluded);
  }
  // the fixture's expectation: 3 online volumes over a max of 2; the services set is attributes-only
  expect([ps.volumes.rows, ps.volumes.instances, ps.volumes.with_sensor, ps.volumes.capped, ps.volumes.rows_only, ps.volumes.max]).toEqual([4, 4, 2, 1, 1, 2]);
  expect([ps.services.rows, ps.services.instances, ps.services.with_sensor, ps.services.capped, ps.services.rows_only]).toEqual([6, 6, 0, 0, 6]);

  // the cap is visible in the bind dialog's preview
  await admin.patch(`/api/devices/${dev}`, { infra_kind: 'service' });
  const ctx = await browser.newContext({ baseURL: BASE_URL, viewport: { width: 1280, height: 900 } });
  const page = await ctx.newPage();
  await loginViaApi(page, ADMIN, '/', { keepPrefs: true });
  const acct = await saveAccount(page);
  try {
    await setLook(page, 'en', 'light');
    await page.goto(`/devices/${dev}?tab=bindings`);
    await openServiceBind(page, 'qa_sets'); // [1.11 stage B] the one Templates entry point
    const dlg = page.getByTestId('bind-dialog');
    await dlg.getByTestId('bind-template').selectOption('qa_sets');
    await dlg.locator('#param-port').fill(String(simPort));
    await dlg.getByTestId('bind-preview-run').click();
    const vol = dlg.locator('[data-testid="preview-set"][data-set="volumes"]');
    await expect(vol.getByTestId('preview-capped')).toHaveText(tr('infra.f0.bind.capped', { count: 1, max: 2 }), { timeout: 60_000 });
    await expect(dlg.locator('[data-testid="preview-set"][data-set="services"]').getByTestId('preview-set-head')).toContainText(tr('infra.f0.bind.noSensor'));
  } finally {
    await restoreAccount(page, acct);
    await ctx.close();
  }

  const before = new Set(((await admin.get(`/api/sensors?device_id=${dev}&page_size=500`)).items as any[]).map((s) => s.id));
  const b = await admin.post(`/api/devices/${dev}/bindings`, { ...body, dry_run: false });
  bindings.push(b.id);
  // the first sync runs at bind
  const sets = async () => Object.fromEntries(((await admin.get(`/api/bindings/${b.id}/sets`)).items as any[]).map((s) => [s.set_key, s]));
  await expect.poll(async () => Object.values(await sets()).filter((s: any) => !s.last_sync_at).length, { timeout: 60_000 }).toBe(0);
  const ss = await sets();
  // preview and sync agree
  expect(ss.volumes.counts.present, 'volumes: present = previewed instances').toBe(ps.volumes.instances);
  expect(ss.volumes.counts.monitored, 'volumes: monitored = previewed with_sensor').toBe(ps.volumes.with_sensor);
  expect(ss.services.counts.present, 'services: present = previewed instances').toBe(ps.services.instances);
  expect(ss.services.counts.monitored, 'services: attributes-only').toBe(0);
  // the cap bites visibly
  expect(ss.volumes.max_instances).toBe(2);
  expect(ss.volumes.capped, 'volumes set capped').toBe(true);
  expect(ss.volumes.last_sync_result?.capped, JSON.stringify(ss.volumes.last_sync_result)).toBe(ps.volumes.capped);
  expect(ss.services.capped).toBe(false);
  const inst = async (set: any, present = 'all') => (await admin.get(`/api/infra/sets/${set.id}/instances?present=${present}&limit=500`)).items as any[];
  const vols = await inst(ss.volumes);
  expect(vols.filter((i) => i.sensor_id !== null).length).toBe(2);
  expect((await inst(ss.services)).filter((i) => i.sensor_id !== null), 'no per-row sensor in an attributes-only set').toEqual([]);
  const mine = async () => ((await admin.get(`/api/sensors?device_id=${dev}&page_size=500`)).items as any[]).filter((s) => !before.has(s.id) && s.binding?.id === b.id);
  const created = await mine();
  const names = created.map((s) => s.name).sort();
  expect(names.filter((n) => n.startsWith('Volume ')).length, names.join(', ')).toBe(2);
  expect(names.filter((n) => n.startsWith('Service ')), 'no service sensors').toEqual([]);
  for (const s of pre.sensors) expect(names, `previewed sensor ${s.name}`).toContain(s.name);
  // the rollup over the attributes-only set has its value
  const rollup = created.find((s) => s.name === 'Stopped services');
  expect(rollup, names.join(', ')).toBeTruthy();
  expect((await admin.ctx.post(`/api/bindings/${b.id}/sync`)).status()).toBe(202);
  await expect
    .poll(async () => ((await admin.get(`/api/sensors/${rollup!.id}`)).channels as any[]).find((c) => c.key === 'stopped')?.last_value ?? null, { timeout: 90_000 })
    .toBe(3);

  // a monitored volume disappears: kept, present = false, its sensor down "Instance no longer present"
  const gone = vols.find((i) => i.sensor_id !== null)!;
  await ctl('/volumes', { remove: gone.key });
  const sy = await admin.ctx.post(`/api/bindings/${b.id}/sync`);
  expect(sy.status(), await sy.text()).toBe(202);
  const setBefore = (await sets()).volumes;
  await expect
    .poll(async () => (await inst(ss.volumes, 'false')).map((i) => i.key), {
      timeout: 60_000,
      message: `the vanished volume marked missing after "sync now" (set before: ${JSON.stringify({ at: setBefore.last_sync_at, r: setBefore.last_sync_result })})`,
    })
    .toEqual([gone.key])
    .catch(async (e) => {
      const v = (await sets()).volumes;
      const log = ((await ctl('/log')) as any[]).slice(-8).map((r) => `${r.t} ${r.path} ${r.status}`);
      throw new Error(`${e.message}\nset now: ${JSON.stringify({ at: v.last_sync_at, r: v.last_sync_result, counts: v.counts })}\nappliance log: ${log.join(' | ')}`);
    });
  const g = (await inst(ss.volumes)).find((i) => i.key === gone.key)!;
  expect(g.present).toBe(false);
  expect(g.missing_since).not.toBeNull();
  expect(g.sensor_id, 'the instance keeps its sensor').toBe(gone.sensor_id);
  await expect
    .poll(async () => {
      const s = await admin.get(`/api/sensors/${gone.sensor_id}`);
      return `${s.status}: ${s.status_message}`;
    }, { timeout: 60_000 })
    .toBe('down: Instance no longer present');
  expect((await sets()).volumes.counts.missing).toBe(1);
  await ctl('/reset', {});
});
