// [infra QA] i08 — all infra toggles OFF → nothing infra visible (architecture § IT.4.3 F0-Q2; api.md § [infra-F0]
// "With all five OFF nothing here is visible or active"; data-model § [infra-F0] template_bindings: a binding whose
// feature is OFF is kept, not collected, its sensors read unknown "Feature off: <feature>").
// Thin by design: the fresh-install OFF state (server page, Templates, binding-only sensor types, Settings ›
// Features) is i01's F0 test. This spec covers the state i01 cannot: OFF **after use** — a service template imported
// and bound to a device with `infra_kind`, then every infra toggle OFF — in he / en at 1280 and 390 px: the device
// page is today's (no server tabs / strips / Templates tab, also with `?tab=bindings`), the device form has no kind
// field, the Templates page lists no service template and offers no import, the binding endpoints answer 409
// feature_disabled, the binding is kept, and its sensors read unknown "Feature off: infra_applications".
// Restores every toggle; removes what it creates.
import { expect, test, type Browser } from '@playwright/test';
import { spawn, type ChildProcess } from 'node:child_process';
import { existsSync, readFileSync, readdirSync, rmSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { ADMIN, Api, BASE_URL, apiAs, loginViaApi, uid } from '../lib/helpers';
import { INFRA_FEATURES, fixtureInventory, publicFeatures, restoreAccount, saveAccount, setFeatures, setLook, tr, type AccountState, type Fixture } from '../lib/dash';

test.describe.configure({ mode: 'serial' });

const FIX = join(__dirname, '..', '..', '..', 'backend', 'tests', 'fixtures', 'templates_infra');

let admin: Api;
let fx: Fixture | null = null;
let was: Record<string, boolean> = {};
let sim: ChildProcess | null = null;
let simPort = 0;
let dev = 0;
let bindingId = 0;
let state: AccountState | null = null;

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

test.beforeAll(async () => {
  admin = await apiAs();
  const f = await publicFeatures(admin);
  was = Object.fromEntries(INFRA_FEATURES.filter((n) => n in f).map((n) => [n, !!f[n]]));
  const py = process.env.PY ?? 'python3';
  const simDir = process.env.SIM_DIR ?? join(__dirname, '..', '..', 'sim');
  sim = spawn(py, [join(simDir, 'httpapp', 'appliance.py'), '--port', '0', '--control-port', '0'], { stdio: ['ignore', 'pipe', 'inherit'] });
  sim.on('exit', (code, signal) => console.error(`[qa] appliance simulator exited: code ${code}, signal ${signal}`));
  simPort = await new Promise<number>((resolve, reject) => {
    let buf = '';
    const t = setTimeout(() => reject(new Error('appliance simulator did not start')), 15_000);
    sim!.stdout!.on('data', (d) => {
      buf += String(d);
      const m = /READY (\d+) (\d+)/.exec(buf);
      if (m) {
        clearTimeout(t);
        resolve(Number(m[1]));
      }
    });
  });
  fx = await fixtureInventory(admin, 'qa-i08');
  // use: import, bind, let it collect
  await setFeatures(admin, { infra_applications: true });
  const content = readFileSync(join(FIX, 'v1', 'qa_appliance.yaml'), 'utf8');
  const dry = await admin.post('/api/device-templates/import', { file_name: 'qa_appliance.yaml', content, dry_run: true });
  expect(dry.ok, JSON.stringify(dry.errors)).toBe(true);
  const r = await admin.ctx.post('/api/device-templates/import', { data: { file_name: 'qa_appliance.yaml', content, dry_run: false, digest: dry.digest } });
  expect(r.status(), await r.text()).toBe(201);
  const d = await admin.post('/api/devices', { group_id: fx.groupId, name: uid('qa-i08-app'), host: '127.0.0.1', auto_sensors: [], infra_kind: 'service' });
  dev = d.id;
  const b = await admin.post(`/api/devices/${dev}/bindings`, { template_id: 'qa_appliance', params: { port: simPort }, dry_run: false });
  bindingId = b.id;
  // then every infra toggle OFF
  await setFeatures(admin, Object.fromEntries(Object.keys(was).map((n) => [n, false])));
});

test.afterAll(async ({ browser }) => {
  await setFeatures(admin, { infra_applications: true }).catch(() => undefined);
  if (bindingId) await admin.call('DELETE', `/api/bindings/${bindingId}?sensors=delete`, undefined, [204, 404]).catch(() => undefined);
  if (dev) await admin.del(`/api/devices/${dev}`).catch(() => undefined);
  removeImported();
  await admin.post('/api/device-templates/reload').catch(() => undefined);
  await fx?.cleanup();
  if (state) {
    const ctx = await browser.newContext({ baseURL: BASE_URL });
    const p = await ctx.newPage();
    await loginViaApi(p, ADMIN, '/', { keepPrefs: true });
    await restoreAccount(p, state);
    await ctx.close();
  }
  await setFeatures(admin, was);
  sim?.kill();
});

test('API after use: binding endpoints 409, nothing schema-2 listed, the binding and its sensors kept', async () => {
  const f = await publicFeatures(admin);
  for (const n of Object.keys(was)) expect(f[n], `${n} OFF`).toBe(false);
  for (const [m, path] of [
    ['GET', `/api/devices/${dev}/bindings`],
    ['GET', `/api/bindings/${bindingId}/sets`],
    ['POST', `/api/devices/${dev}/bindings`],
  ] as const) {
    const r = await admin.ctx.fetch(path, { method: m, data: m === 'POST' ? { template_id: 'qa_appliance', params: {}, dry_run: true } : undefined });
    expect(r.status(), `${m} ${path}`).toBe(409);
    expect((await r.json()).error.code).toBe('feature_disabled');
  }
  const list = (await admin.get('/api/device-templates')).items as any[];
  expect(list.filter((t) => t.schema === 2).map((t) => t.id), 'no schema-2 template listed').toEqual([]);
  const types = (await admin.get('/api/sensor-types')).items as any[];
  expect(types.filter((t) => 'binding_only' in t), 'no binding-only type listed').toEqual([]);
  const sensors = ((await admin.get(`/api/sensors?device_id=${dev}&page_size=500`)).items as any[]).filter((s) => s.binding?.id === bindingId);
  expect(sensors.length, 'the binding and its sensors are kept').toBeGreaterThan(0);
});

async function adminPage(browser: Browser, width: number) {
  const ctx = await browser.newContext({ baseURL: BASE_URL, viewport: { width, height: 900 } });
  const page = await ctx.newPage();
  const errors: string[] = [];
  page.on('pageerror', (e) => errors.push(e.message));
  await loginViaApi(page, ADMIN, '/', { keepPrefs: true });
  if (!state) state = await saveAccount(page);
  return { page, errors };
}

for (const [lang, width] of [['en', 1280], ['he', 390], ['he', 1280], ['en', 390]] as const) {
  test(`UI after use: nothing infra visible — ${lang}, ${width} px`, async ({ browser }) => {
    const { page, errors } = await adminPage(browser, width);
    await setLook(page, lang, 'light');
    for (const url of [`/devices/${dev}`, `/devices/${dev}?tab=bindings`, `/devices/${dev}?tab=views`]) {
      await page.goto(url);
      await expect(page.locator('main h1')).toBeVisible();
      await page.waitForLoadState('networkidle');
      for (const id of ['server-tabs', 'server-tab-select', 'server-strips', 'bindings-tab', 'views-tab', 'bind-open'])
        await expect(page.getByTestId(id), `${url}: ${id}`).toHaveCount(0);
    }
    // the device form has no kind field
    await page.goto(`/devices/${dev}`);
    await page.locator('main').getByRole('button', { name: tr('common.edit', {}, lang), exact: true }).click();
    await expect(page.getByRole('dialog')).toBeVisible();
    await expect(page.getByTestId('device-infra-kind')).toHaveCount(0);
    await page.keyboard.press('Escape');
    // Templates: no service template, no import
    await page.goto('/templates');
    await expect(page.locator('main h1')).toBeVisible();
    await page.waitForLoadState('networkidle');
    await expect(page.getByTestId('tpl-import-open')).toHaveCount(0);
    await expect(page.getByTestId('service-template')).toHaveCount(0);
    await expect(page.locator('main')).not.toContainText('qa_appliance');
    expect(errors, 'page errors').toEqual([]);
    await page.context().close();
  });
}

// last, so that a failure here does not keep the UI checks above from running (serial file)
test('after use: the binding\'s sensors read unknown "Feature off: infra_applications" (data-model § template_bindings)', async () => {
  await expect
    .poll(async () => {
      const xs = ((await admin.get(`/api/sensors?device_id=${dev}&page_size=500`)).items as any[]).filter((s) => s.binding?.id === bindingId);
      return xs.filter((s) => !(s.status === 'unknown' && s.status_message === 'Feature off: infra_applications')).map((s) => `${s.name}: ${s.status} ${s.status_message}`);
    }, { timeout: 60_000 })
    .toEqual([]);
});
