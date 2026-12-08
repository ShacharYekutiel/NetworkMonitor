// [infra QA] i11 — views, cell marks, units, kiosks, load banner and dashboard import with binding references
// (architecture § IT.4.3 F0-06 / F0-09 / F0-F3, IT-X12 / IT-X13 / IT-X14 / IT-X18; api.md § [infra-F0] Types
// `ViewPage` (rows `present`, `cell_status`; columns `unit`), Endpoints "Readings confirmed" (kiosk blanking of
// `address` columns), § [dash-D1] Import / export "[infra-F0] Binding references").
// The fixture `qa_appliance` v1 bound to a device on the HTTP appliance simulator:
//   views — a volume that vanishes (no sensor: the offline one) is kept with `present: false` and the Views tab
//     says "No longer exists" (`view-row-gone`); cell statuses are
//     keyed only by `channel.<k>` columns and carried only for rows with an up / warning / down instance sensor; the
//     Views tab marks exactly the non-up cells (`[data-cell-status]`) with a glyph and words, never colour alone;
//     the `%` unit of `channel.used_pct` is shown (columns[].unit), on the device page and on a kiosk wall;
//   kiosk — a dashboard table over the view on a kiosk screen: the `address` column (device) is blank without
//     `show_addresses` (no value, no status, the device name never reaches the wall) and shown with it;
//   load banner — `GET /api/infra/load` is admin-only; while the state is ok (no write failure) no `load-banner`;
//   import — a dashboard whose widgets and variable reference the binding is exported (natural references only) and
//     imported: matched to the binding; `no_device`; `not_bound` and then mapped through the binding finder
//     (`import-binding-find`, bindings listed directly); warnings in the session's language (`import-warning`); a
//     mapping to a foreign id is refused; after apply every widget shows its state (ok / not_found /
//     misconfigured variable_unset). he / en, 1280 / 390 px; browser console free of errors.
// Turns `infra_applications`, `dashboards` and `noc` on and restores them; removes what it creates.
import { expect, test, type Browser, type Page } from '@playwright/test';
import { spawn, type ChildProcess } from 'node:child_process';
import { existsSync, mkdirSync, readFileSync, readdirSync, rmSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { ADMIN, Api, BASE_URL, SCREENSHOT_DIR, apiAs, loginViaApi, uid } from '../lib/helpers';
import { createUser, deleteDashboard, deleteUser, fixtureInventory, publicFeatures, restoreAccount, saveAccount, setFeatures, setLook, tr, type AccountState, type Fixture } from '../lib/dash';

test.describe.configure({ mode: 'serial' });
test.setTimeout(300_000);

const FIX = join(__dirname, '..', '..', '..', 'backend', 'tests', 'fixtures', 'templates_infra');
const SHOTS = process.env.F0_SHOTS ?? join(SCREENSHOT_DIR, 'qa');
type Lang = 'en' | 'he';

let admin: Api;
let fx: Fixture | null = null;
let was: Record<string, boolean> = {};
let sim: ChildProcess | null = null;
let simPort = 0;
let ctlPort = 0;
let state: AccountState | null = null;
let dev = 0;
let devName = '';
let plain = 0;
let plainName = '';
let binding = 0;
const dashes: number[] = [];
const screens: number[] = [];
let viewer: { id: number; username: string; password: string } | null = null;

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

const view = (qs = '') => admin.get(`/api/bindings/${binding}/views/volumes?limit=25${qs}`);
const rowOf = (p: any, label: string) => (p.rows as any[]).find((r) => r.cells.label === label);
const def = (widgets: any[], variables: any[] = []) => ({ schema: 1, variables, widgets, mobile: { order: null, heights: {} } });
const viewTable = (id: string, scope: any, title: any = null) => ({
  id, type: 'table', x: 0, y: 0, w: 12, h: 5, title, bind: { view: { template: 'qa_appliance', view: 'volumes', scope } }, options: {},
});

async function saveDef(d: any, definition: any): Promise<void> {
  const u = await admin.ctx.put(`/api/dashboards/${d.id}`, { data: { name: d.name, definition }, headers: { 'If-Match': `"${d.revision}"` } });
  expect(u.status(), await u.text()).toBe(200);
}

test.beforeAll(async () => {
  admin = await apiAs();
  const f = await publicFeatures(admin);
  was = { infra_applications: !!f.infra_applications, dashboards: !!f.dashboards, noc: !!f.noc };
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
  fx = await fixtureInventory(admin, 'qa-i11');
  await setFeatures(admin, { infra_applications: true, dashboards: true, noc: true });
  const content = readFileSync(join(FIX, 'v1', 'qa_appliance.yaml'), 'utf8');
  const dry = await admin.post('/api/device-templates/import', { file_name: 'qa_appliance.yaml', content, dry_run: true });
  expect(dry.ok, JSON.stringify(dry.errors)).toBe(true);
  const r = await admin.ctx.post('/api/device-templates/import', { data: { file_name: 'qa_appliance.yaml', content, dry_run: false, digest: dry.digest } });
  expect(r.status(), await r.text()).toBe(201);
  devName = uid('qa-i11-app');
  dev = (await admin.post('/api/devices', { group_id: fx.groupId, name: devName, host: '127.0.0.1', auto_sensors: [], infra_kind: 'service' })).id;
  plainName = uid('qa-i11-plain');
  plain = (await admin.post('/api/devices', { group_id: fx.groupId, name: plainName, host: '127.0.0.2', auto_sensors: [] })).id;
  // the "archive" volume nearly full (down), "data" at 87.5 % (warning, the simulator's start state)
  await ctl('/volumes', { patch: { id: 'vol-0003', free_bytes: 40 * 2 ** 30 } });
  binding = (await admin.post(`/api/devices/${dev}/bindings`, { template_id: 'qa_appliance', params: { port: simPort }, dry_run: false })).id;
  await expect.poll(async () => (await view()).total, { timeout: 60_000 }).toBe(4);
  expect((await admin.ctx.post(`/api/bindings/${binding}/sync`)).status()).toBe(202);
  await expect.poll(async () => (await view()).rows.filter((r: any) => r.cells['channel.used_pct'] !== null).length, { timeout: 90_000 }).toBe(3);
  viewer = await createUser(admin, 'viewer', 'qai11');
});

test.afterAll(async ({ browser }) => {
  for (const id of screens) await admin.del(`/api/kiosk-screens/${id}`).catch(() => undefined);
  for (const id of dashes) await deleteDashboard(admin, id);
  for (const d of (await admin.get('/api/dashboards')).items as any[]) if (/qa-i11/.test(d.name)) await deleteDashboard(admin, d.id);
  if (binding) await admin.call('DELETE', `/api/bindings/${binding}?sensors=delete`, undefined, [204, 404, 409]).catch(() => undefined);
  for (const d of [dev, plain]) if (d) await admin.del(`/api/devices/${d}`).catch(() => undefined);
  if (viewer) await deleteUser(admin, viewer.id);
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

// ---------------------------------------------------------------- views: present, cell_status, unit (API)
test('view API: units on channel columns, cell statuses only where the contract says, a vanished row kept with present = false', async () => {
  const p = await view();
  expect(p.columns.map((c: any) => [c.field, c.unit ?? null]), 'columns[].unit').toEqual([
    ['label', null], ['status', null], ['channel.used_pct', '%'], ['attr.mounted_on', null], ['device', null],
  ]);
  // a new instance's first `down` is stored unknown "confirming at the next collection" (data-model § Sync rule 2):
  // "sync now" collects again
  expect((await admin.ctx.post(`/api/bindings/${binding}/sync`)).status()).toBe(202);
  await expect
    .poll(async () => {
      const r = rowOf(await view(), 'archive');
      return { status: r?.status, cell_status: r?.cell_status, used: r?.cells['channel.used_pct'] };
    }, { timeout: 90_000, message: 'archive (99 % used): row down, cell down' })
    .toEqual({ status: 'down', cell_status: { 'channel.used_pct': 'down' }, used: expect.any(Number) });
  const q = await view();
  for (const r of q.rows) {
    expect(Object.keys(r.cell_status).filter((k) => k !== 'channel.used_pct'), `${r.cells.label}: only channel columns`).toEqual([]);
    expect(r.present, `${r.cells.label} present`).toBe(true);
    if (r.status === null) expect(r.cell_status, `${r.cells.label}: no sensor, no cell status`).toEqual({});
  }
  expect(rowOf(q, 'data').cell_status).toEqual({ 'channel.used_pct': 'warning' });
  expect(rowOf(q, 'archive').status, 'the row status is the worst channel').toBe('down');
  expect(rowOf(q, 'scratch').status, 'the offline volume has no sensor').toBeNull();
  // the offline volume (no sensor) vanishes from the appliance: kept, present = false
  await ctl('/volumes', { remove: 'vol-0004' });
  expect((await admin.ctx.post(`/api/bindings/${binding}/sync`)).status()).toBe(202);
  await expect.poll(async () => rowOf(await view(), 'scratch')?.present, { timeout: 60_000 }).toBe(false);
  const g = rowOf(await view(), 'scratch');
  expect([g.status, g.since, g.cell_status]).toEqual([null, null, {}]);
  expect((await view()).rows.filter((r: any) => r.cells.label !== 'scratch').every((r: any) => r.present)).toBe(true);
  // the group aggregate carries the same fields
  const agg = await admin.get(`/api/views?template=qa_appliance&view=volumes&group_id=${fx!.groupId}&limit=25`);
  expect(rowOf(agg, 'scratch').present).toBe(false);
  expect(rowOf(agg, 'archive').cell_status).toEqual({ 'channel.used_pct': 'down' });
  expect(agg.columns.find((c: any) => c.field === 'channel.used_pct').unit).toBe('%');
});

// ---------------------------------------------------------------- views tab (UI)
for (const [lang, width] of [['en', 1280], ['he', 390], ['he', 1280], ['en', 390]] as const) {
  test(`Views tab: cell marks only on non-up cells, with glyph and words; units shown — ${lang}, ${width} px`, async ({ browser }) => {
    const api = await view();
    const nonUp = (api.rows as any[]).flatMap((r) => Object.entries(r.cell_status).filter(([, s]) => s !== 'up').map(([, s]) => s as string));
    expect(nonUp.sort()).toEqual(['down', 'warning']);
    const { page, errors } = await adminPage(browser, width);
    await setLook(page, lang, 'light');
    await page.goto(`/devices/${dev}?tab=views`);
    const unit = width < 640 ? 'view-card' : 'view-row';
    const vt = page.locator('[data-testid="view-table"][data-view="volumes"]');
    await expect(vt.getByTestId(unit)).toHaveCount(4);
    const marks = vt.locator('[data-cell-status]');
    await expect(marks).toHaveCount(nonUp.length);
    for (const s of nonUp) {
      const m = vt.locator(`[data-cell-status="${s}"]`);
      await expect(m).toHaveCount(1);
      // not colour alone: a glyph and the status word (title and screen-reader text)
      await expect(m.locator('svg')).toHaveCount(1);
      await expect(m).toHaveAttribute('title', `${lang === 'he' ? 'בשימוש' : 'Used'}: ${tr(`status.${s}`, {}, lang)}`);
      await expect(m.locator('.sr-only')).toContainText(tr(`status.${s}`, {}, lang));
      await expect(m).toContainText('%');
    }
    await expect(vt.locator('[data-cell-status="up"]')).toHaveCount(0);
    // the vanished volume (present = false, no sensor) says so in words with an icon, on that row only
    const gone = vt.getByTestId('view-row-gone');
    await expect(gone).toHaveCount(1);
    await expect(gone).toHaveText(tr('infra.f0.views.gone', {}, lang));
    await expect(gone.locator('svg')).toHaveCount(1);
    await expect(vt.getByTestId(unit).filter({ hasText: 'scratch' }).getByTestId('view-row-gone')).toHaveCount(1);
    // the unit on every value of the used column
    const arch = vt.getByTestId(unit).filter({ hasText: 'archive' });
    await expect(arch).toContainText(/9\d(\.\d+)?\s?%/);
    // the row status is a badge, not the raw word
    await expect(arch).toContainText(tr('status.down', {}, lang));
    await page.screenshot({ path: join(SHOTS, `i11-views-marks-${lang}-${width}.png`) });
    expect(errors, 'browser console').toEqual([]);
    await page.context().close();
  });
}

// ---------------------------------------------------------------- load banner
test('load banner: admin-only endpoint; hidden while the load is ok (he / en, 1280 / 390)', async ({ browser }) => {
  const l = await admin.get('/api/infra/load');
  expect(l.state).toBe('ok');
  expect(l.write_failures).toBe(0);
  const vApi = await apiAs({ username: viewer!.username, password: viewer!.password });
  expect((await vApi.ctx.get('/api/infra/load')).status(), 'viewer: admin only').toBe(403);
  for (const [lang, width] of [['en', 1280], ['he', 390]] as const) {
    const { page, errors } = await adminPage(browser, width);
    await setLook(page, lang, 'light');
    const loads: number[] = [];
    page.on('response', (r) => {
      if (new URL(r.url()).pathname === '/api/infra/load') loads.push(r.status());
    });
    for (const url of ['/', `/devices/${dev}`]) {
      await page.goto(url);
      await expect(page.locator('main')).toBeVisible();
      await page.waitForLoadState('networkidle');
      await expect(page.getByTestId('load-banner')).toHaveCount(0);
    }
    expect(loads.length, 'the admin page asked for the load').toBeGreaterThan(0);
    expect(loads.every((s) => s === 200)).toBe(true);
    expect(errors, 'browser console').toEqual([]);
    await page.context().close();
  }
});

// ---------------------------------------------------------------- dashboard export → import with binding refs
let exported: any = null;
const WIDGETS = ['vt', 'hv', 'vv'];

test('export: binding references are natural (template, device name / host, instance key), never ids', async () => {
  const d = await admin.post('/api/dashboards', { name: uid('qa-i11 export'), owner: { kind: 'personal' } });
  dashes.push(d.id);
  const definition = def(
    [
      viewTable('vt', { binding_id: binding }, 'QA volumes'),
      { id: 'hv', type: 'value', x: 0, y: 5, w: 3, h: 2, title: 'QA health', bind: { template_sensor: { template: 'qa_appliance', sensor: 'health', channel: null, scope: { binding_id: binding } } }, options: {} },
      { ...viewTable('vv', { var: 'app' }, 'QA by variable'), y: 7 },
    ],
    [{ key: 'app', type: 'binding', label: { en: 'Appliance', he: 'מכשיר' }, default: binding, filter: { template: 'qa_appliance' } }],
  );
  await saveDef(d, definition);
  const data = await admin.post(`/api/dashboards/${d.id}/data`, {});
  for (const w of WIDGETS) expect(data.widgets[w].state, `${w}: ${JSON.stringify(data.widgets[w])}`).toBe('ok');
  const r = await admin.ctx.get(`/api/dashboards/${d.id}/export`);
  expect(r.status()).toBe(200);
  exported = await r.json();
  const refs = Object.entries(exported.refs as Record<string, any>).filter(([, v]) => v.kind === 'binding');
  expect(refs.length, JSON.stringify(exported.refs)).toBe(1);
  expect(refs[0][1]).toEqual({ kind: 'binding', template: 'qa_appliance', device: { name: devName, host: '127.0.0.1' }, instance_key: '' });
  expect(JSON.stringify(exported.definition)).not.toContain(`"binding_id":${binding}`);
  expect(exported.definition.variables[0].default).toEqual({ ref: refs[0][0] });
});

const bindingRef = (file: any) => Object.entries(file.refs as Record<string, any>).find(([, v]) => v.kind === 'binding')![0];
function variant(device: { name: string; host: string | null }): any {
  const f = JSON.parse(JSON.stringify(exported));
  f.refs[bindingRef(f)].device = device;
  return f;
}
const dryRun = (file: any) => admin.post('/api/dashboards/import', { file_name: 'qa.json', file, owner: { kind: 'personal' }, name: uid('qa-i11 import'), dry_run: true });

test('import preview: matched / no_device / not_bound, used_by and templates; a mapping to a foreign id is refused', async () => {
  const ok = await dryRun(exported);
  const ref = bindingRef(exported);
  const m = (ok.refs as any[]).find((r) => r.ref === ref);
  expect([m.status, m.match?.id, m.reason]).toEqual(['matched', binding, null]);
  // "<device name> / <template name in the caller's language>"
  const lang: Lang = (await admin.get('/api/auth/me')).user.language === 'he' ? 'he' : 'en';
  expect(m.match.label).toBe(`${devName} / ${{ en: 'QA appliance', he: 'מכשיר בדיקה' }[lang]}`);
  expect([...m.used_by].sort(), 'the widgets holding the ref, the variable, and the widget using the variable').toEqual(['hv', 'var:app', 'vt', 'vv']);
  expect(ok.templates).toEqual([{ template: 'qa_appliance', name: { en: 'QA appliance', he: 'מכשיר בדיקה' }, state: 'available', widgets: expect.arrayContaining(WIDGETS) }]);
  const nd = (await dryRun(variant({ name: 'qa-i11 no such device', host: '192.0.2.77' }))).refs.find((r: any) => r.ref === ref);
  expect([nd.status, nd.reason, nd.match]).toEqual(['unresolved', 'no_device', null]);
  const nbPrev = await dryRun(variant({ name: plainName, host: '127.0.0.2' }));
  const nb = nbPrev.refs.find((r: any) => r.ref === ref);
  expect([nb.status, nb.reason, nb.match]).toEqual(['unresolved', 'not_bound', null]);
  expect(nbPrev.warnings.join(' | ')).toMatch(/could not be matched/);
  // a mapping id that is not a binding of the ref's template → 422 at the mapping's location
  const bad = await admin.ctx.post('/api/dashboards/import', {
    data: { file_name: 'qa.json', file: exported, owner: { kind: 'personal' }, name: uid('qa-i11 import'), dry_run: false, digest: ok.digest, mapping: { [ref]: plain } },
  });
  expect(bad.status()).toBe(422);
  expect(JSON.stringify((await bad.json()).error)).toContain(JSON.stringify(['body', 'mapping', ref]));
});

for (const [lang, width] of [['en', 1280], ['he', 390]] as const) {
  test(`import wizard: not_bound mapped through the finder → every widget ok; no_device left → per-widget state — ${lang}, ${width} px`, async ({ browser }) => {
    const { page, errors } = await adminPage(browser, width);
    await setLook(page, lang, 'light');
    const ref = bindingRef(exported);
    const wizard = async (file: any, name: string) => {
      await page.goto('/dashboards/import');
      await page.getByTestId('import-file').setInputFiles({ name: 'qa.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(file)) });
      await page.getByTestId('import-name').fill(name);
      await page.getByTestId('import-preview').click();
      const row = page.locator('[data-testid="import-ref"]').filter({ has: page.getByTestId(`import-map-${ref}`) });
      await expect(row).toHaveAttribute('data-status', 'unresolved');
      return row;
    };
    // ---- not_bound, then the finder
    const nameA = uid(`qa-i11 mapped ${lang}`);
    let row = await wizard(variant({ name: plainName, host: '127.0.0.2' }), nameA);
    await expect(row.getByTestId('import-reason')).toHaveText(tr('infra.dash.imp.reason.not_bound', {}, lang));
    await expect(row.getByTestId('import-used-by')).toContainText('QA volumes');
    await expect(row.getByTestId('import-used-by')).toContainText('QA health');
    for (const w of WIDGETS) await expect(page.locator(`[data-testid="import-after-widget"][data-widget="${w}"]`), `${w} listed before apply`).toHaveCount(1);
    await expect(page.locator('[data-testid="import-after-widget"][data-widget="vv"]')).toContainText(tr('infra.dash.imp.after.variable_unset', { label: lang === 'he' ? 'מכשיר' : 'Appliance' }, lang));
    await page.screenshot({ path: join(SHOTS, `i11-import-not-bound-${lang}-${width}.png`) });
    // one line per problem class, in the session's language (IT-X25 warnings_l10n)
    const warn = page.getByTestId('import-warning');
    await expect(warn.first()).toBeVisible();
    const pv = await dryRun(variant({ name: plainName, host: '127.0.0.2' }));
    await expect(warn).toHaveCount(pv.warnings.length);
    for (const [i, w] of (pv.warnings_l10n ?? pv.warnings.map((x: string) => ({ en: x, he: x }))).entries()) await expect(warn.nth(i)).toHaveText(w[lang]);
    // the finder lists the template's bindings directly (IT-X21 / IT-X20 GET /api/bindings); the device-first
    // finder is only for an older server
    await expect(row.getByTestId('import-binding-device')).toHaveCount(0);
    const find = row.getByTestId('import-binding-find');
    await expect(find.locator('option', { hasText: devName })).toHaveCount(1);
    await expect(row.getByTestId('import-binding-find-none')).toHaveCount(0);
    await find.selectOption(String(binding));
    await expect(row.getByTestId(`import-map-${ref}`)).toHaveValue(String(binding));
    await expect(page.getByTestId('import-after-widget')).toHaveCount(0);
    await page.screenshot({ path: join(SHOTS, `i11-import-mapped-${lang}-${width}.png`) });
    await page.getByTestId('import-apply').click();
    await expect(page).toHaveURL(/\/dashboards\/\d+$/);
    const idA = Number(/\/dashboards\/(\d+)$/.exec(page.url())![1]);
    dashes.push(idA);
    for (const w of WIDGETS) await expect(page.locator(`[data-testid="dash-widget"][data-widget-id="${w}"]`), w).toHaveAttribute('data-state', 'ok', { timeout: 30_000 });
    const stored = await admin.get(`/api/dashboards/${idA}`);
    expect(JSON.stringify(stored.definition)).toContain(`"binding_id":${binding}`);
    // ---- no_device, left unresolved: nothing hidden after apply
    const nameB = uid(`qa-i11 unresolved ${lang}`);
    row = await wizard(variant({ name: 'qa-i11 no such device', host: '192.0.2.77' }), nameB);
    await expect(row.getByTestId('import-reason')).toHaveText(tr('infra.dash.imp.reason.no_device', {}, lang));
    await page.getByTestId('import-apply').click();
    await expect(page).toHaveURL(/\/dashboards\/\d+$/);
    const idB = Number(/\/dashboards\/(\d+)$/.exec(page.url())![1]);
    dashes.push(idB);
    const st = (w: string) => page.locator(`[data-testid="dash-widget"][data-widget-id="${w}"]`);
    await expect(st('vt')).toHaveAttribute('data-state', 'not_found', { timeout: 30_000 });
    await expect(st('hv')).toHaveAttribute('data-state', 'not_found');
    await expect(st('vv')).toHaveAttribute('data-state', 'misconfigured');
    const data = await admin.post(`/api/dashboards/${idB}/data`, {});
    expect(data.widgets.vv.reason ?? data.widgets.vv.reason_detail ?? JSON.stringify(data.widgets.vv)).toMatch(/variable_unset/);
    await page.screenshot({ path: join(SHOTS, `i11-import-unresolved-${lang}-${width}.png`) });
    expect(errors, 'browser console').toEqual([]);
    await page.context().close();
  });
}

// ---------------------------------------------------------------- kiosk: address blanking and units (last: serial file)
test('kiosk: a view table blanks the address column without show_addresses and shows it with; units on the wall (en 1920 / he 390)', async ({ browser }) => {
  const d = await admin.post('/api/dashboards', { name: uid('qa-i11 kiosk'), owner: { kind: 'personal' } });
  dashes.push(d.id);
  await saveDef(d, def([viewTable('vt', { group_id: fx!.groupId }, { en: 'Volumes', he: 'כרכים' })]));
  const admData = await admin.post(`/api/dashboards/${d.id}/data`, {});
  const ap = admData.widgets.vt;
  expect(ap.state, JSON.stringify(ap)).toBe('ok');
  expect(rowOf(ap.data, 'archive').cells.device, 'admin: the device name').toBe(devName);
  for (const [lang, width] of [['en', 1920], ['he', 390]] as const) {
    const sc = await admin.post('/api/kiosk-screens', {
      name: uid('qa-i11 wall'), enabled: true, allowed_sources: ['127.0.0.1/32'], scope_group_id: fx!.groupId,
      widgets: ['summary'], language: lang, show_addresses: false, refresh_s: 10, dashboards: [{ dashboard_id: d.id }],
    });
    screens.push(sc.item.id);
    const kv = async () => {
      const r = await admin.ctx.get('/api/kiosk/view', { headers: { 'X-Netmon-Kiosk': sc.token } });
      expect(r.status(), await r.text()).toBe(200);
      return r.json();
    };
    const v = await kv();
    const w = v.dashboard.data.widgets.vt;
    expect(w.state, JSON.stringify(w)).toBe('ok');
    const col = (w.data.columns as any[]).find((c) => c.field === 'device');
    expect(col.address).toBe(true);
    for (const r of w.data.rows) {
      expect(r.cells.device, `${r.cells.label}: blank on the kiosk`).toBeNull();
      expect(Object.keys(r.cell_status)).not.toContain('device');
    }
    expect(JSON.stringify(v), 'the device name never reaches the wall').not.toContain(devName);
    expect((w.data.columns as any[]).find((c) => c.field === 'channel.used_pct').unit).toBe('%');
    // searching or sorting by the blanked column is not possible for the kiosk (the data equals the admin's otherwise)
    expect(rowOf(w.data, 'archive').cells['channel.used_pct']).toBe(rowOf(ap.data, 'archive').cells['channel.used_pct']);
    const ctx = await browser.newContext({ baseURL: BASE_URL, viewport: { width, height: 1080 } });
    const page = await ctx.newPage();
    const errors: string[] = [];
    page.on('pageerror', (e) => errors.push(e.message));
    page.on('console', (m) => {
      if (m.type() === 'error') errors.push(`console: ${m.text()}`);
    });
    await page.goto(`/noc#${sc.token}`);
    const unit = width < 640 ? 'view-card' : 'view-row';
    const wall = page.locator('[data-widget-id="vt"]');
    await expect(wall.getByTestId(unit)).toHaveCount(4, { timeout: 30_000 });
    await expect(page.locator('body')).not.toContainText(devName);
    await page.screenshot({ path: join(SHOTS, `i11-kiosk-blank-${lang}-${width}.png`) });
    // units on the wall (columns[].unit; the kiosk has no session for the template endpoint)
    await expect.soft(wall.getByTestId(unit).filter({ hasText: 'archive' }), 'the % unit on the kiosk').toContainText(/9\d(\.\d+)?\s?%/);
    // with show_addresses the column is shown
    await admin.patch(`/api/kiosk-screens/${sc.item.id}`, { show_addresses: true });
    const v2 = await kv();
    expect(rowOf(v2.dashboard.data.widgets.vt.data, 'archive').cells.device).toBe(devName);
    await page.reload();
    await expect(wall.getByTestId(unit).filter({ hasText: 'archive' })).toContainText(devName, { timeout: 30_000 });
    await page.screenshot({ path: join(SHOTS, `i11-kiosk-shown-${lang}-${width}.png`) });
    expect(errors, 'browser console').toEqual([]);
    await ctx.close();
  }
});
