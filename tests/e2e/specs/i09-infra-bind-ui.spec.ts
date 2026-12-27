// [infra QA] i09 (UI half) — the service-template dialogs in the browser (architecture § IT.4.3 F0-Q2, § IT.3.11 /
// IT.3.12; api.md § [infra-F0] Endpoints, Unbind choices; IT-X8 upgrade params and the paused binding). In he / en at
// 1280 and 390 px, for each combination:
//   Templates › Import: a refused file shows its errors and offers no save; the fixture `qa_appliance` v1 shows the
//     safety summary before anything is written, then saves;
//   device page › Templates: the bind dialog lists the parameters by name, the dry-run preview shows a result per
//     query (one denied by the simulator, with the right to grant) and per-set counts equal to the API preview's,
//     apply creates the binding;
//   the upgrade dialog of v4 (a new required parameter without a default) cannot be applied until the value is given;
//     applying it stores the value;
//   pause shows the paused note and the binding's sensors read unknown "Template binding paused"; resume;
//   the unbind dialog offers keep / pause / delete (one choice per combination, all three across the run) and the
//     API shows the result. [1.11 stage B] One Templates entry point (device › Templates › "Link a template", the
//     dialog links through POST template-links) and Unlink with a preview (keep / pause / remove, every sensor
//     listed) replace the tab's own "Bind a template" and the 1.10 unbind dialog.
// The browser console stays free of errors. Screenshots (deviceScaleFactor 2) go to $F0_SHOTS (default
// test-results/screenshots/qa). [1.11 stage D] No area toggle: infrastructure is put in use by a scratch link (lib/dash.ts
// useInfra; Templates › Import is shown once infrastructure is in use); removes what it creates.
import { expect, test, type Browser, type Page } from '@playwright/test';
import { spawn, type ChildProcess } from 'node:child_process';
import { existsSync, mkdirSync, readFileSync, readdirSync, rmSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { ADMIN, Api, BASE_URL, SCREENSHOT_DIR, apiAs, loginViaApi, openServiceBind, uid } from '../lib/helpers';
import { fixtureInventory, restoreAccount, saveAccount, setLook, tr, useInfra, type AccountState, type Fixture, type InfraUse } from '../lib/dash';

test.describe.configure({ mode: 'serial' });
test.setTimeout(240_000);

const FIX = join(__dirname, '..', '..', '..', 'backend', 'tests', 'fixtures', 'templates_infra');
const tpl = (rel: string) => readFileSync(join(FIX, rel), 'utf8');
const SHOTS = process.env.F0_SHOTS ?? join(SCREENSHOT_DIR, 'qa');

let admin: Api;
let fx: Fixture | null = null;
let inUse: InfraUse | null = null;
let sim: ChildProcess | null = null;
let simPort = 0;
let ctlPort = 0;
let state: AccountState | null = null;
const devices: number[] = [];

async function ctl(path: string, body?: unknown): Promise<any> {
  const r = await fetch(`http://127.0.0.1:${ctlPort}${path}`, {
    method: body === undefined ? 'GET' : 'POST',
    headers: { 'content-type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  return r.json();
}

async function removeImported(): Promise<void> {
  const dir = join(process.env.E2E_DATA_DIR ?? '', 'templates');
  if (process.env.E2E_DATA_DIR && existsSync(dir)) {
    const walk = (d: string) => {
      for (const n of readdirSync(d)) {
        const p = join(d, n);
        if (statSync(p).isDirectory()) walk(p);
        else if (/^qa_appliance\./.test(n)) rmSync(p);
      }
    };
    walk(dir);
  }
  await admin.post('/api/device-templates/reload').catch(() => undefined);
}

async function importApi(content: string, replace: boolean): Promise<void> {
  const dry = await admin.post('/api/device-templates/import', { file_name: 'qa_appliance.yaml', content, dry_run: true });
  expect(dry.ok, JSON.stringify(dry.errors)).toBe(true);
  const r = await admin.ctx.post('/api/device-templates/import', {
    data: { file_name: 'qa_appliance.yaml', content, dry_run: false, digest: dry.digest, replace },
  });
  expect(r.status(), await r.text()).toBe(201);
}

test.beforeAll(async () => {
  admin = await apiAs();
  mkdirSync(SHOTS, { recursive: true });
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
  fx = await fixtureInventory(admin, 'qa-i09u');
  inUse = await useInfra(admin, 'qa-i09u-inuse');
});

test.afterAll(async ({ browser }) => {
  for (const d of devices) {
    const bs = await admin.get(`/api/devices/${d}/bindings`).catch(() => ({ items: [] }));
    for (const b of bs.items as any[]) await admin.call('DELETE', `/api/bindings/${b.id}?sensors=delete`, undefined, [204, 404]).catch(() => undefined);
    await admin.del(`/api/devices/${d}`).catch(() => undefined);
  }
  await removeImported();
  await fx?.cleanup();
  if (state) {
    const ctx = await browser.newContext({ baseURL: BASE_URL });
    const p = await ctx.newPage();
    await loginViaApi(p, ADMIN, '/', { keepPrefs: true });
    await restoreAccount(p, state);
    await ctx.close();
  }
  await inUse?.cleanup();
  sim?.kill();
});

/** A signed-in admin page at the width, deviceScaleFactor 2, collecting console errors. */
async function adminPage(browser: Browser, width: number): Promise<{ page: Page; errors: string[] }> {
  const ctx = await browser.newContext({ baseURL: BASE_URL, viewport: { width, height: width < 640 ? 844 : 900 }, deviceScaleFactor: 2 });
  const page = await ctx.newPage();
  const errors: string[] = [];
  page.on('console', (m) => {
    if (m.type() === 'error') errors.push(`console: ${m.text()} @ ${m.location().url}`);
  });
  page.on('pageerror', (e) => errors.push(`pageerror: ${e.message}`));
  await loginViaApi(page, ADMIN, '/', { keepPrefs: true });
  if (!state) state = await saveAccount(page);
  return { page, errors };
}

const shot = async (page: Page, name: string, lang: string, width: number) =>
  page.screenshot({ path: join(SHOTS, `i09-${name}-${lang}-${width}.png`), fullPage: false });

/** The preview line of a set as BindPreview words it (api.md BindingPreview invariants). */
function setHead(s: any, lang: 'en' | 'he'): string[] {
  const parts: string[] = [];
  if (s.rows === 0) parts.push(tr('infra.f0.bind.nothingFound', {}, lang));
  else if (s.rows === s.instances) parts.push(tr('infra.f0.bind.items', { count: s.instances }, lang));
  else {
    parts.push(`${tr('infra.f0.bind.rows', { count: s.rows }, lang)} → ${tr('infra.f0.bind.items', { count: s.instances }, lang)}`);
    if (s.dropped.excluded) parts.push(tr('infra.f0.bind.dropExcluded', { count: s.dropped.excluded }, lang));
    if (s.dropped.missing_key) parts.push(tr('infra.f0.bind.dropMissing', { count: s.dropped.missing_key }, lang));
    if (s.dropped.duplicate_key) parts.push(tr('infra.f0.bind.dropDuplicate', { count: s.dropped.duplicate_key }, lang));
  }
  if (s.instances > 0)
    parts.push(
      s.with_sensor === s.instances
        ? tr('infra.f0.bind.eachSensor', {}, lang)
        : s.with_sensor === 0
          ? tr('infra.f0.bind.noSensor', {}, lang)
          : tr('infra.f0.bind.someSensor', { count: s.with_sensor }, lang),
    );
  return parts;
}

const COMBOS = [
  ['en', 1280, 'keep'],
  ['he', 390, 'pause'],
  ['he', 1280, 'delete'],
  ['en', 390, 'keep'],
] as const;

for (const [lang, width, choice] of COMBOS) {
  test(`import, bind, upgrade with params, pause, unbind (${choice}) in the UI — ${lang}, ${width} px`, async ({ browser }) => {
    await removeImported();
    const d = await admin.post('/api/devices', { group_id: fx!.groupId, name: uid(`qa-i09u-${lang}${width}`), host: '127.0.0.1', auto_sensors: [], infra_kind: 'service' });
    devices.push(d.id);
    const { page, errors } = await adminPage(browser, width);
    await setLook(page, lang, 'light');

    // ---------------------------------------------------------------- import: refused file, then v1
    await page.goto('/templates');
    await page.getByTestId('tpl-import-open').click();
    const imp = page.getByTestId('tpl-import');
    await expect(imp).toBeVisible();
    await imp.getByTestId('tpl-import-file').setInputFiles({ name: 'qa_param_secret.yaml', mimeType: 'text/yaml', buffer: Buffer.from(tpl('broken/qa_param_secret.yaml')) });
    await expect(imp.getByTestId('tpl-import-errors')).toBeVisible();
    await expect(imp.getByTestId('tpl-import-error').first()).toContainText('params cannot hold secrets');
    await expect(imp.getByTestId('safety-summary')).toHaveCount(0);
    await expect(imp.getByTestId('tpl-import-save'), 'a refused file offers no save').toBeDisabled();
    await shot(page, 'import-refused', lang, width);
    await imp.getByTestId('tpl-import-file').setInputFiles({ name: 'qa_appliance.yaml', mimeType: 'text/yaml', buffer: Buffer.from(tpl('v1/qa_appliance.yaml')) });
    const sum = imp.getByTestId('safety-summary');
    await expect(sum).toBeVisible();
    await expect(imp.getByTestId('tpl-import-errors')).toHaveCount(0);
    await expect(sum.getByTestId('safety-kind')).toHaveCount(1);
    await expect(sum.getByTestId('safety-kind')).toContainText('http_get');
    await expect(sum.getByTestId('safety-class')).toHaveAttribute('data-class', 'R1');
    await expect(sum.getByTestId('safety-hosts')).toHaveText(tr('infra.f0.tpl.safety.hosts', {}, lang));
    const apiDry = await admin.post('/api/device-templates/import', { file_name: 'qa_appliance.yaml', content: tpl('v1/qa_appliance.yaml'), dry_run: true });
    await expect(sum.getByTestId('safety-read')).toHaveCount(apiDry.summary.reads.length);
    for (const [i, r] of (apiDry.summary.reads as any[]).entries()) await expect(sum.getByTestId('safety-read').nth(i)).toContainText(r.what);
    // shown before anything is written
    expect((await admin.ctx.get('/api/device-templates/qa_appliance')).status(), 'nothing saved before the confirmation').toBe(404);
    await expect(imp.getByTestId('tpl-import-save')).toBeEnabled();
    await shot(page, 'import-summary', lang, width);
    await imp.getByTestId('tpl-import-save').click();
    await expect(imp).toHaveCount(0);
    expect((await admin.get('/api/device-templates/qa_appliance')).version).toBe(1);

    // ---------------------------------------------------------------- bind dialog with preview
    await page.goto(`/devices/${d.id}?tab=bindings`);
    const tab = page.getByTestId('templates-tab');
    await expect(tab).toBeVisible();
    const dlg = await openServiceBind(page, 'qa_appliance');
    const params = dlg.getByTestId('bind-params');
    await expect(params).toBeVisible();
    const full = await admin.get('/api/device-templates/qa_appliance');
    for (const p of full.params) await expect(params.locator(`[data-param="${p.key}"]`), `param ${p.key} by name`).toContainText(p.label[lang]);
    await dlg.locator('#param-port').fill(String(simPort));
    await ctl('/deny', { paths: ['/metrics'] });
    let api: any;
    try {
      await dlg.getByTestId('bind-preview-run').click();
      await expect(dlg.getByTestId('bind-preview')).toBeVisible({ timeout: 60_000 });
      api = await admin.post(`/api/devices/${d.id}/bindings`, { template_id: 'qa_appliance', params: { port: simPort }, dry_run: true });
    } finally {
      await ctl('/deny', { paths: [] });
    }
    // a result per query: four ok, `metrics` denied with the right to grant
    const qs = dlg.getByTestId('preview-query');
    await expect(qs).toHaveCount(api.queries.length);
    for (const q of api.queries) expect(q.status, q.id).toBe(q.id === 'metrics' ? 'denied' : 'ok');
    await expect(dlg.locator('[data-testid="preview-query"][data-status="ok"]')).toHaveCount(api.queries.length - 1);
    const denied = dlg.locator('[data-testid="preview-query"][data-status="denied"]');
    await expect(denied).toHaveCount(1);
    await expect(denied).toContainText('metrics');
    await expect(denied.getByTestId('preview-query-why')).toContainText(tr('infra.f0.bind.why.denied', {}, lang));
    await expect(denied.getByTestId('preview-grant')).toBeVisible();
    // the set counts the UI states are the API preview's
    await expect(dlg.getByTestId('preview-set')).toHaveCount(api.sets.length);
    for (const s of api.sets) {
      expect(s.instances, `${s.set}: instances = with_sensor + capped + rows_only`).toBe(s.with_sensor + s.capped + s.rows_only);
      const head = dlg.locator(`[data-testid="preview-set"][data-set="${s.set}"]`);
      for (const part of setHead(s, lang)) await expect(head.getByTestId('preview-set-head')).toContainText(part);
      if (s.rows_only) await expect(head.getByTestId('preview-rows-only')).toContainText(tr('infra.f0.bind.rowsOnly', { count: s.rows_only }, lang));
      else await expect(head.getByTestId('preview-rows-only')).toHaveCount(0);
    }
    const vol = api.sets.find((s: any) => s.set === 'volumes');
    const svc = api.sets.find((s: any) => s.set === 'services');
    expect([vol.rows, vol.instances, vol.with_sensor, vol.rows_only], 'volumes per cases.json').toEqual([4, 4, 3, 1]);
    expect([svc.rows, svc.instances, svc.dropped.excluded, svc.with_sensor], 'services per cases.json').toEqual([6, 5, 1, 3]);
    await shot(page, 'bind-preview', lang, width);
    await dlg.getByTestId('bind-apply').click();
    await expect(dlg).toHaveCount(0);
    const row = tab.getByTestId('binding-row');
    await expect(row).toHaveCount(1);
    const b = (await admin.get(`/api/devices/${d.id}/bindings`)).items[0];
    expect([b.template_id, b.template_version, b.state, b.params.port]).toEqual(['qa_appliance', 1, 'active', simPort]);
    await expect(row.getByTestId('binding-query')).toHaveCount(b.queries.length);

    // ---------------------------------------------------------------- Views tab (F0-06): the set rows, after the first sync
    await expect.poll(async () => (await admin.get(`/api/bindings/${b.id}/views/volumes?limit=25`)).total, { timeout: 60_000 }).toBe(4);
    await expect.poll(async () => (await admin.get(`/api/bindings/${b.id}/views/services?limit=25`)).total, { timeout: 60_000 }).toBe(5);
    await page.goto(`/devices/${d.id}?tab=views`);
    const unit = width < 640 ? 'view-card' : 'view-row';
    const vt = page.locator('[data-testid="view-table"][data-view="volumes"]');
    await expect(vt.getByTestId(unit)).toHaveCount(4);
    await expect(page.locator('[data-testid="view-table"][data-view="services"]').getByTestId(unit)).toHaveCount(5);
    await expect(vt.getByTestId(unit).first()).toContainText(d.name);
    await expect(vt).toContainText(tr('infra.f0.views.rows', { count: 4 }, lang));
    await shot(page, 'views', lang, width);
    await page.goto(`/devices/${d.id}?tab=bindings`);

    // ---------------------------------------------------------------- upgrade dialog with a new required param
    await importApi(tpl('v4_params/qa_appliance.yaml'), true);
    await expect.poll(async () => (await admin.get(`/api/devices/${d.id}/bindings`)).items[0].upgrade_available).toBe(4);
    await page.reload();
    await row.getByTestId('upgrade-open').click();
    const up = page.getByTestId('upgrade-dialog');
    await expect(up.getByTestId('upgrade-preview')).toBeVisible();
    await expect(up.getByTestId('upgrade-preview')).toContainText(tr('infra.f0.upg.from', { from: 1, to: 4 }, lang));
    const fields = up.getByTestId('upgrade-params');
    await expect(fields).toBeVisible();
    await expect(fields.locator('[data-param="volume_prefix_excluded"]')).toContainText(lang === 'he' ? 'התעלם מכרכים שמתחילים ב' : 'Ignore volumes starting with');
    await expect(up.getByTestId('upgrade-apply'), 'a needed value is missing').toBeDisabled();
    await shot(page, 'upgrade-params', lang, width);
    await fields.locator('#param-volume_prefix_excluded').fill('zz_');
    await expect(up.getByTestId('upgrade-apply')).toBeEnabled();
    await up.getByTestId('upgrade-apply').click();
    await expect(up).toHaveCount(0);
    const b4 = (await admin.get(`/api/devices/${d.id}/bindings`)).items[0];
    expect([b4.template_version, b4.params.volume_prefix_excluded, b4.upgrade_available]).toEqual([4, 'zz_', null]);
    await expect(row.getByTestId('upgrade-open')).toHaveCount(0);

    // ---------------------------------------------------------------- paused binding
    await row.getByRole('button', { name: tr('infra.f0.bind.pause', {}, lang), exact: true }).click();
    await expect(row.getByTestId('binding-paused-note')).toHaveText(tr('infra.f0.bind.pausedNote', {}, lang));
    await expect(row).toContainText(tr('infra.f0.bind.state.paused', {}, lang));
    expect((await admin.get(`/api/devices/${d.id}/bindings`)).items[0].state).toBe('paused');
    const bound = async () => ((await admin.get(`/api/sensors?device_id=${d.id}&page_size=500`)).items as any[]).filter((s) => s.binding?.id === b.id);
    await expect
      .poll(async () => (await bound()).filter((s) => s.status !== 'unknown').map((s) => `${s.name}: ${s.status}`), { timeout: 30_000 })
      .toEqual([]);
    for (const s of await bound()) expect(`${s.name}: ${s.status_message}`).toContain('Template binding paused');
    await shot(page, 'binding-paused', lang, width);
    await row.getByRole('button', { name: tr('infra.f0.bind.resume', {}, lang), exact: true }).click();
    await expect(row.getByTestId('binding-paused-note')).toHaveCount(0);
    expect((await admin.get(`/api/devices/${d.id}/bindings`)).items[0].state).toBe('active');

    // ---------------------------------------------------------------- unbind with the combination's choice
    const ids = (await bound()).map((s) => s.id);
    expect(ids.length).toBeGreaterThan(0);
    // [1.11 stage B] Unlink on the link's card: the preview lists every sensor and what happens to it
    const card = tab.getByTestId('template-link').filter({ has: page.getByTestId('binding-row') });
    await card.getByTestId('unlink-open').click();
    const un = page.getByTestId('unlink-dialog');
    const unlinkChoice = choice === 'delete' ? 'remove' : choice;
    for (const c of ['keep', 'pause', 'remove']) await expect(un.locator(`input[data-choice="${c}"]`)).toBeVisible();
    await expect(un.locator('input[data-choice="keep"]'), 'keep is the default').toBeChecked();
    await un.locator(`input[data-choice="${unlinkChoice}"]`).check();
    await expect(un.getByTestId('unlink-preview')).toHaveAttribute('data-choice', unlinkChoice);
    const want = unlinkChoice === 'remove' ? 'delete' : unlinkChoice === 'pause' ? 'standalone_paused' : 'standalone';
    for (const id of ids) await expect(un.locator(`[data-testid="unlink-sensor"][data-action="${want}"] a[href="/sensors/${id}"]`)).toHaveCount(1);
    await shot(page, `unbind-${choice}`, lang, width);
    await un.getByTestId('unlink-confirm').click();
    await expect(un).toHaveCount(0);
    await expect(tab.getByTestId('binding-row')).toHaveCount(0);
    expect((await admin.get(`/api/devices/${d.id}/bindings`)).items).toEqual([]);
    const left = ((await admin.get(`/api/sensors?device_id=${d.id}&page_size=500`)).items as any[]).filter((s) => ids.includes(s.id));
    if (choice === 'delete') expect(left, 'sensors deleted').toEqual([]);
    else {
      expect(left.length, 'sensors kept').toBe(ids.length);
      for (const s of left) {
        expect(s.binding ?? null, `${s.name} detached`).toBeNull();
        expect(s.enabled, `${s.name} ${choice === 'pause' ? 'paused' : 'still collecting'}`).toBe(choice !== 'pause');
      }
    }

    expect(errors, 'browser console').toEqual([]);
    await page.context().close();
  });
}
