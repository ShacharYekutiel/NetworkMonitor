// [infra QA] i08 — network-only after use → nothing infra visible (architecture § IT.4.3 F0-Q2; [1.11 stage D]
// api.md § [1.11 stage D] "What is removed": no area toggle any more; "infrastructure in use" — a schema-2 link or a
// detached sensor in the collector's plan — replaces "an area is ON" where a network-only install must see 1.10).
// Thin by design: the fresh-install state (server page, Templates, binding-only sensor types, Settings › Features) is
// i01's F0 test. This spec covers the state i01 cannot: network-only **after use** — a service template imported and
// linked to a device with `infra_kind`, collected, then the link removed with its sensors (1.10: every infra toggle
// OFF) — in he / en at 1280 and 390 px: the binding-only sensor types are no longer listed, the device page is today's
// (no server tabs / strips / Templates tab, also with `?tab=bindings`), the device form has no kind field, the
// Templates page offers no import. Removed with stage D (behaviour that no longer exists by decision): "the binding
// endpoints answer 409 feature_disabled" and "the binding is kept, its sensors read unknown 'Feature off:
// infra_applications'" (an area can no longer be OFF while a link exists). Removes what it creates.
import { expect, test, type Browser } from '@playwright/test';
import { spawn, type ChildProcess } from 'node:child_process';
import { existsSync, readFileSync, readdirSync, rmSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { ADMIN, Api, BASE_URL, apiAs, loginViaApi, uid } from '../lib/helpers';
import { fixtureInventory, infraInUse, restoreAccount, saveAccount, setLook, tr, type AccountState, type Fixture } from '../lib/dash';

test.describe.configure({ mode: 'serial' });

const FIX = join(__dirname, '..', '..', '..', 'backend', 'tests', 'fixtures', 'templates_infra');

let admin: Api;
let fx: Fixture | null = null;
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
  expect(await infraInUse(admin), 'precondition: network-only (no schema-2 link left by another spec)').toBe(false);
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
  // use: import, link, let it collect
  const content = readFileSync(join(FIX, 'v1', 'qa_appliance.yaml'), 'utf8');
  const dry = await admin.post('/api/device-templates/import', { file_name: 'qa_appliance.yaml', content, dry_run: true });
  expect(dry.ok, JSON.stringify(dry.errors)).toBe(true);
  const r = await admin.ctx.post('/api/device-templates/import', { data: { file_name: 'qa_appliance.yaml', content, dry_run: false, digest: dry.digest } });
  expect(r.status(), await r.text()).toBe(201);
  const d = await admin.post('/api/devices', { group_id: fx.groupId, name: uid('qa-i08-app'), host: '127.0.0.1', auto_sensors: [], infra_kind: 'service' });
  dev = d.id;
  const b = await admin.post(`/api/devices/${dev}/bindings`, { template_id: 'qa_appliance', params: { port: simPort }, dry_run: false });
  bindingId = b.id;
  await expect.poll(() => infraInUse(admin), { timeout: 30_000, message: 'in use while linked' }).toBe(true);
  await expect
    .poll(async () => ((await admin.get(`/api/sensors?device_id=${dev}&page_size=500`)).items as any[]).filter((s) => s.binding?.id === bindingId && s.status !== 'unknown').length, {
      timeout: 120_000,
      message: 'the link collected',
    })
    .toBeGreaterThan(0);
  // then network-only again: the link removed with its sensors (the device and its infra_kind kept)
  await admin.call('DELETE', `/api/bindings/${bindingId}?sensors=delete`, undefined, [204]);
  bindingId = 0;
});

test.afterAll(async ({ browser }) => {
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
  sim?.kill();
});

test('API after use: not in use any more — no binding-only type listed, no link, no infra sensor left', async () => {
  await expect.poll(() => infraInUse(admin), { timeout: 30_000, message: 'network-only once the link is gone' }).toBe(false);
  const types = (await admin.get('/api/sensor-types')).items as any[];
  expect(types.filter((t) => 'binding_only' in t || 'source' in t), 'no binding-only type listed').toEqual([]);
  expect(((await admin.get(`/api/devices/${dev}/bindings`)).items as any[]).length, 'no link left').toBe(0);
  const sensors = ((await admin.get(`/api/sensors?device_id=${dev}&page_size=500`)).items as any[]).filter((s) => s.binding);
  expect(sensors, 'no sensor of the removed link').toEqual([]);
  // the sections answer of the device: no tab / card of the infrastructure line
  const sec = await admin.get(`/api/devices/${dev}/sections`);
  expect(sec.cards).toEqual([]);
  expect(sec.holds).toEqual([]);
  expect(sec.tabs.templates || sec.tabs.views || sec.tabs.winlogs, 'no Templates / Views / Windows event log tab').toBe(false);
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
    // Templates: no import ([1.11 stage D] the service templates are listed on every install — i01's
    // STAGE_D_ADDITIONS templates-service — so their read-only cards are no longer asserted absent)
    await page.goto('/templates');
    await expect(page.locator('main h1')).toBeVisible();
    await page.waitForLoadState('networkidle');
    await expect(page.getByTestId('tpl-import-open')).toHaveCount(0);
    expect(errors, 'page errors').toEqual([]);
    await page.context().close();
  });
}

// [1.11 stage D] removed: 'after use: the binding's sensors read unknown "Feature off: infra_applications"' — a link
// can no longer be kept while its area is OFF (no area toggle); after unlinking its sensors are gone (checked above).
