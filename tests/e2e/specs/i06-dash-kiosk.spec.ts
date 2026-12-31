// [infra QA] i06 — kiosk rotation of dashboards (architecture § IT.4.1 D1-Q4 / D1-F11 / D1-B8; api.md § [dash-D1]
// Kiosk screens). Choosing the dashboards of a screen in its form (order, seconds per dashboard, the screen's
// seconds; only dashboards the admin can see are offered, others refused by the API); the rotation (`step` modulo,
// `next_step`, the next step fetched about 5 s before the dwell ends and shown when it ends); the kiosk principal
// (only the screen's scope: a sensor outside it is `not_found` and its name never reaches the kiosk; device
// addresses null unless the screen allows them); no controls or links on the wall; `text` as plain text; a
// fixed-size widget whose content does not fit says so in a footer; he / en at 1920 px and 390 px. RC §11 D1: a copy of
// the Overview (every built-in block) in the rotation renders on the wall without a session, no error, no controls.
// Turns `noc` / `dashboards` on for the spec and restores them; deletes what it creates.
import { expect, test, type Browser, type Page } from '@playwright/test';
import { ADMIN, Api, BASE_URL, apiAs, loginViaApi, uid } from '../lib/helpers';
import {
  createUser,
  deleteDashboard,
  deleteUser,
  fixtureInventory,
  publicFeatures,
  restoreAccount,
  saveAccount,
  setFeatures,
  setLook,
  tr,
  type AccountState,
  type Fixture,
} from '../lib/dash';

test.describe.configure({ mode: 'serial' });

type Lang = 'en' | 'he';
let admin: Api;
let fx: Fixture | null = null;
let was: { noc: boolean; dashboards: boolean } = { noc: false, dashboards: false };
let state: AccountState | null = null;
let outsideDev = 0;
let outsideSensor = 0;
let dashA = 0;
let dashB = 0;
const screens: number[] = [];
const dashes: number[] = [];
const OUTSIDE = 'qa-i06 outside name';

const def = (widgets: any[]) => ({ schema: 1, variables: [], widgets, mobile: { order: null, heights: {} } });
const sel = (of: string) => ({
  selector: { of, scope: { group_id: fx!.groupId }, sensor_types: [], name_regex: null, status: [], channel: null, template: null },
});

function widgetsA(): any[] {
  return [
    { id: 'val', type: 'value', x: 0, y: 0, w: 3, h: 2, title: 'QA value', bind: { sensor: { sensor_id: fx!.up, channel: null } }, options: {} },
    { id: 'out', type: 'value', x: 3, y: 0, w: 3, h: 2, title: 'QA out of scope', bind: { sensor: { sensor_id: outsideSensor, channel: null } }, options: {} },
    { id: 'txt', type: 'text', x: 6, y: 0, w: 6, h: 3, title: 'QA notes', bind: null, options: { markdown: '**Bold** and [a link](https://example.org) <b>raw</b>' } },
    // a 1 x 1 box cannot hold the group's tiles: the footer says what is not shown (a wall cannot scroll)
    { id: 'tiny', type: 'status_grid', x: 0, y: 2, w: 1, h: 1, title: null, bind: sel('sensors'), options: {} },
    { id: 'tbl', type: 'table', x: 0, y: 3, w: 12, h: 5, title: 'QA table', bind: sel('sensors'), options: { columns: ['name', 'device', 'address', 'status'] } },
    { id: 'qa', type: 'builtin', x: 0, y: 8, w: 12, h: 2, title: null, bind: { builtin: { block: 'quick_actions', scope: null } }, options: {} },
  ];
}

test.beforeAll(async () => {
  admin = await apiAs();
  const f = await publicFeatures(admin);
  was = { noc: !!f.noc, dashboards: !!f.dashboards };
  await setFeatures(admin, { noc: true, dashboards: true });
  fx = await fixtureInventory(admin, 'qa-i06');
  // a device outside the screens' scope (root group), with a name that must never reach the wall
  const root = (await admin.get('/api/groups?parent_id=root')).items[0].id;
  const d = await admin.post('/api/devices', { group_id: root, name: uid('qa-i06-out'), host: '127.0.0.66', auto_sensors: [] });
  outsideDev = d.id;
  const s = await admin.post('/api/sensors', { device_id: d.id, type: 'http', name: OUTSIDE, interval_s: 300, config: { url: 'http://127.0.0.1:9/out', timeout_s: 3 } });
  outsideSensor = s.id;
  const a = await admin.post('/api/dashboards', { name: 'qa-i06 A', owner: { kind: 'personal' }, definition: def(widgetsA()) });
  const b = await admin.post('/api/dashboards', {
    name: 'qa-i06 B',
    owner: { kind: 'personal' },
    definition: def([{ id: 'bt', type: 'text', x: 0, y: 0, w: 6, h: 2, title: null, bind: null, options: { markdown: 'Dashboard B' } }]),
  });
  dashA = a.id;
  dashB = b.id;
  dashes.push(a.id, b.id);
});

test.afterAll(async ({ browser }) => {
  for (const id of screens) await admin.del(`/api/kiosk-screens/${id}`).catch(() => undefined);
  await setFeatures(admin, { dashboards: true }).catch(() => undefined);
  for (const id of dashes) await deleteDashboard(admin, id);
  if (state) {
    const p = await signedIn(browser, 1280);
    await restoreAccount(p, state);
    await p.context().close();
  }
  if (outsideDev) await admin.del(`/api/devices/${outsideDev}`).catch(() => undefined);
  await fx?.cleanup();
  await setFeatures(admin, { noc: was.noc, dashboards: was.dashboards });
});

async function signedIn(browser: Browser, width: number): Promise<Page> {
  const ctx = await browser.newContext({ baseURL: BASE_URL, viewport: { width, height: 900 }, locale: 'en-US', timezoneId: 'UTC' });
  const page = await ctx.newPage();
  await loginViaApi(page, ADMIN, '/', { keepPrefs: true });
  if (!state) state = await saveAccount(page);
  return page;
}

async function makeScreen(body: Record<string, unknown>): Promise<{ id: number; token: string }> {
  const out = await admin.post('/api/kiosk-screens', {
    name: uid('qa-i06 wall'),
    enabled: true,
    allowed_sources: ['127.0.0.1/32'],
    scope_group_id: fx!.groupId,
    widgets: ['summary', 'problems'],
    language: 'en',
    show_addresses: false,
    refresh_s: 10,
    ...body,
  });
  screens.push(out.item.id);
  return { id: out.item.id, token: out.token };
}

async function kioskView(token: string, step?: string | number): Promise<any> {
  const r = await admin.ctx.get(`/api/kiosk/view${step === undefined ? '' : `?step=${step}`}`, { headers: { 'X-Netmon-Kiosk': token } });
  expect(r.status(), await r.text()).toBe(200);
  return r.json();
}

async function wall(browser: Browser, token: string, width: number): Promise<Page> {
  const ctx = await browser.newContext({ baseURL: BASE_URL, viewport: { width, height: 1080 } });
  const page = await ctx.newPage();
  await page.goto(`/noc#${token}`);
  return page;
}

// ---------------------------------------------------------------- the screen form
for (const [lang, width] of [['en', 1280], ['he', 390]] as const) {
  test(`screen form: choose dashboards, order, seconds; only visible dashboards offered — ${lang}, ${width} px`, async ({ browser }) => {
    const viewer = await createUser(admin, 'viewer', 'qai06');
    let viewerDash = 0;
    try {
      // a viewer's personal dashboard: invisible to the admin, so not offered and refused by the API
      const vctx = await browser.newContext({ baseURL: BASE_URL });
      const vpage = await vctx.newPage();
      await loginViaApi(vpage, viewer, '/');
      const vr = await vpage.request.post('/api/dashboards', { data: { name: 'qa-i06 viewer private', owner: { kind: 'personal' } } });
      expect(vr.status(), await vr.text()).toBe(201);
      viewerDash = (await vr.json()).id;
      await vctx.close();

      const page = await signedIn(browser, width);
      await setLook(page, lang, 'light');
      await page.goto('/settings?tab=noc');
      await page.getByRole('button', { name: tr('kiosk.add', {}, lang) }).click();
      const dlg = page.getByRole('dialog');
      await expect(dlg.getByTestId('kiosk-rotation')).toBeVisible();
      const add = dlg.getByTestId('rotation-add');
      // the dashboards list loads after the dialog opens: wait for it before reading the options
      await expect(add.locator('option', { hasText: 'qa-i06 B' })).toBeAttached();
      const offered = await add.locator('option').allTextContents();
      expect(offered).toContain('qa-i06 A');
      expect(offered).toContain('qa-i06 B');
      expect(offered, 'a dashboard the admin cannot see is not offered').not.toContain('qa-i06 viewer private');
      const name = `qa-i06 form ${lang}`;
      await dlg.getByRole('textbox').first().fill(name); // Name (label carries the required mark)
      await dlg.getByRole('textbox').nth(1).fill('127.0.0.1/32');
      await add.selectOption(String(dashA));
      await add.selectOption(String(dashB));
      const rows = dlg.getByTestId('rotation-row');
      await expect(rows).toHaveCount(2);
      await rows.nth(1).getByRole('spinbutton').fill('15');
      await rows.nth(1).getByRole('button', { name: tr('infra.dash.kiosk.up', { name: 'qa-i06 B' }, lang) }).click();
      await expect(rows.nth(0)).toContainText('qa-i06 B');
      await dlg.getByTestId('rotation-seconds').fill('20');
      const req = page.waitForRequest((r) => r.url().endsWith('/api/kiosk-screens') && r.method() === 'POST');
      await dlg.getByRole('button', { name: tr('common.save', {}, lang) }).click();
      const body = (await req).postDataJSON();
      expect(body.dashboards).toEqual([
        { dashboard_id: dashB, dwell_s: 15 },
        { dashboard_id: dashA, dwell_s: null },
      ]);
      expect(body.rotation_s).toBe(20);
      await expect.poll(async () => ((await admin.get('/api/kiosk-screens')).items as any[]).some((x) => x.name === name)).toBe(true);
      const item = ((await admin.get('/api/kiosk-screens')).items as any[]).find((x) => x.name === name);
      screens.push(item.id);
      expect(item.dashboards.map((d: any) => [d.dashboard_id, d.name, d.dwell_s])).toEqual([
        [dashB, 'qa-i06 B', 15],
        [dashA, 'qa-i06 A', null],
      ]);
      expect(item.rotation_s).toBe(20);
      // the API refuses a dashboard the acting admin cannot see
      const r = await admin.ctx.fetch(`/api/kiosk-screens/${item.id}`, { method: 'PATCH', data: { dashboards: [{ dashboard_id: viewerDash }] } });
      expect(r.status(), 'invisible dashboard refused').toBe(422);
      expect(((await admin.get('/api/kiosk-screens')).items as any[]).find((x) => x.id === item.id).dashboards).toHaveLength(2);
      await page.context().close();
    } finally {
      await deleteUser(admin, viewer.id); // the user-delete default for personal dashboards removes viewerDash
      if (viewerDash) await deleteDashboard(admin, viewerDash);
    }
  });
}

// ---------------------------------------------------------------- rotation and prefetch
test('rotation: step modulo, next_step; the next step is fetched ~5 s before the dwell ends and shown at its end', async ({ browser }) => {
  test.setTimeout(120_000);
  const sc = await makeScreen({ dashboards: [{ dashboard_id: dashA, dwell_s: 10 }, { dashboard_id: dashB, dwell_s: 12 }], rotation_s: 30 });
  // API: steps
  const v0 = await kioskView(sc.token);
  expect(v0.rotation).toEqual({ count: 2, step: 0, dwell_s: 10, next_step: 1, display: 'fit' }); // display: [dash-D1] 2026-12-03
  expect(v0.dashboard.id).toBe(dashA);
  for (const k of ['summary', 'problems', 'down_devices', 'recent_alerts']) if (k in v0) expect(v0[k], `fixed widget ${k} null with rotation`).toBeNull();
  const v1 = await kioskView(sc.token, 1);
  expect(v1.rotation).toEqual({ count: 2, step: 1, dwell_s: 12, next_step: 0, display: 'fit' });
  expect(v1.dashboard.id).toBe(dashB);
  expect((await kioskView(sc.token, 5)).rotation.step, 'modulo').toBe(1);
  expect((await kioskView(sc.token, 'x')).rotation.step, 'not an integer → 0').toBe(0);

  // the page
  const page = await (async () => {
    const ctx = await browser.newContext({ baseURL: BASE_URL, viewport: { width: 1920, height: 1080 } });
    return ctx.newPage();
  })();
  const fetches: { step: string | null; at: number }[] = [];
  page.on('request', (r) => {
    const u = new URL(r.url());
    if (u.pathname === '/api/kiosk/view') fetches.push({ step: u.searchParams.get('step'), at: Date.now() });
  });
  await page.goto(`/noc#${sc.token}`);
  const shown = page.getByTestId('kiosk-dashboard');
  await expect(shown).toHaveAttribute('data-dashboard-id', String(dashA), { timeout: 20_000 });
  const t0 = Date.now();
  await expect(shown).toHaveAttribute('data-dashboard-id', String(dashB), { timeout: 20_000 });
  const t1 = Date.now();
  const pre = fetches.filter((f) => f.step === '1' && f.at <= t1);
  expect(pre.length, 'step 1 fetched before it was shown').toBeGreaterThan(0);
  const lead = (t1 - pre[0].at) / 1000;
  expect(lead, `prefetch lead ${lead}s (contract: about 5 s before the dwell ends)`).toBeGreaterThan(2.5);
  expect(lead).toBeLessThan(8);
  const dwell = (t1 - t0) / 1000;
  expect(dwell, `first dwell ${dwell}s (10 s)`).toBeGreaterThan(7);
  expect(dwell).toBeLessThan(14);
  await expect(shown).toContainText('Dashboard B');
  // and back to step 0 after B's 12 s
  await expect(shown).toHaveAttribute('data-dashboard-id', String(dashA), { timeout: 20_000 });
  const t2 = Date.now();
  expect((t2 - t1) / 1000, 'second dwell (12 s)').toBeGreaterThan(9);
  await page.context().close();
});

// ---------------------------------------------------------------- the kiosk principal on the wall
for (const [lang, width] of [['en', 1920], ['he', 1920], ['en', 390], ['he', 390]] as const) {
  test(`wall: scope, addresses, no controls or links, plain text, "not shown" footer — ${lang}, ${width} px`, async ({ browser }) => {
    test.setTimeout(120_000);
    const sc = await makeScreen({ dashboards: [{ dashboard_id: dashA }], language: lang });
    try {
      // API (what the wall receives)
      const v = await kioskView(sc.token);
      const w = v.dashboard.data.widgets;
      expect(w.val.state).toBe('ok');
      expect(w.out.state, 'a sensor outside the scope').toBe('not_found');
      expect(JSON.stringify(v), 'nothing of the outside device reaches the wall').not.toContain(OUTSIDE);
      expect(JSON.stringify(v)).not.toContain('127.0.0.66');
      expect(w.qa.state === 'ok' ? w.qa.data : null, 'quick_actions renders nothing on a kiosk').toBeFalsy();
      const rows = w.tbl.data.rows as any[];
      expect(rows.length).toBeGreaterThan(0);
      for (const r of rows) expect(r.address ?? r.cells?.address ?? null, 'address hidden').toBeNull();

      const page = await wall(browser, sc.token, width);
      const dash = page.getByTestId('kiosk-dashboard');
      await expect(dash).toBeVisible({ timeout: 20_000 });
      await expect(page.locator('html')).toHaveAttribute('dir', lang === 'he' ? 'rtl' : 'ltr');
      const widget = (id: string) => dash.locator(`[data-testid=dash-widget][data-widget-id="${id}"]`);
      await expect(widget('val')).toHaveAttribute('data-state', 'ok');
      await expect(widget('out')).toHaveAttribute('data-state', 'not_found');
      // no controls or links anywhere on the dashboard
      await expect(dash.locator('a, button, input, select, textarea, [role=button], [role=link], [tabindex]:not([tabindex="-1"])')).toHaveCount(0);
      await expect(dash).not.toContainText(OUTSIDE);
      // text: plain (no markup elements), the words still there
      const txt = widget('txt').getByTestId('text-widget');
      await expect(txt).toContainText('Bold');
      await expect(txt).toContainText('a link');
      await expect(txt.locator('*')).toHaveCount(0);
      await expect(txt).not.toContainText('https://example.org');
      // the quick-actions block: nothing on the wall
      await expect(widget('qa')).toBeHidden();
      // the tiny status grid: a footer says what is not shown (a wall cannot scroll)
      const more = widget('tiny').getByTestId('widget-more');
      await expect(more).toBeVisible();
      const moreText = (await more.textContent())!.trim();
      const kioskTexts = [tr('infra.dash.w.taller', {}, lang)];
      for (let n = 1; n <= 10; n++) kioskTexts.push(tr('infra.dash.w.moreHidden', { count: n }, lang));
      expect(kioskTexts, `kiosk footer "${moreText}"`).toContain(moreText);
      // addresses hidden in the table
      await expect(widget('tbl')).toBeVisible();
      await expect(widget('tbl')).not.toContainText('127.0.0.1');
      // phone width: no horizontal scroll
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1), 'no horizontal scroll').toBe(true);
      await page.context().close();

      // the screen allows addresses: the table shows them (API and wall)
      await admin.patch(`/api/kiosk-screens/${sc.id}`, { show_addresses: true });
      const v2 = await kioskView(sc.token);
      for (const r of v2.dashboard.data.widgets.tbl.data.rows as any[]) expect(r.address ?? r.cells?.address).toBe('127.0.0.1');
      const p2 = await wall(browser, sc.token, width);
      await expect(p2.getByTestId('kiosk-dashboard').locator('[data-widget-id="tbl"]')).toContainText('127.0.0.1', { timeout: 20_000 });
      await p2.context().close();
    } finally {
      await admin.del(`/api/kiosk-screens/${sc.id}`).catch(() => undefined);
    }
  });
}

// ---------------------------------------------------------------- RC §11 D1: a copy of the Overview on the wall
// The wall has no session (no AuthProvider): a "Duplicate the Overview" dashboard holds every built-in home block,
// whose app components read the session's auth. The wall showed "Error: useAuth outside AuthProvider" instead of
// the rotation. Now: every block renders its payload, no error panel, no controls or links, through the rotation.
for (const [lang, width] of [['en', 1920], ['he', 1280]] as const) {
  test(`wall: a "Duplicate the Overview" dashboard in the rotation renders its blocks, no error — ${lang}, ${width} px`, async ({ browser }) => {
    test.setTimeout(120_000);
    const overview = ((await admin.get('/api/dashboards')).items as any[]).find((d) => d.owner?.kind === 'builtin');
    expect(overview, 'the built-in Overview is listed').toBeTruthy();
    const copy = await admin.post(`/api/dashboards/${overview.id}/duplicate`, { name: `qa-i06 Overview copy ${lang}`, owner: { kind: 'personal' } });
    dashes.push(copy.id);
    expect(copy.source?.kind).toBe('duplicate');
    const sc = await makeScreen({ dashboards: [{ dashboard_id: copy.id, dwell_s: 10 }, { dashboard_id: dashB, dwell_s: 10 }], language: lang });
    try {
      // API: the copy holds the Overview's blocks; the ones that broke the wall carry data in this scope
      const v = await kioskView(sc.token);
      expect(v.dashboard.id).toBe(copy.id);
      const blockOf = new Map<string, string>(
        (v.dashboard.definition.widgets as any[]).filter((w) => w.type === 'builtin').map((w) => [w.bind.builtin.block, w.id]),
      );
      for (const b of ['home_header', 'problems', 'acknowledged', 'recent_events', 'status_counts']) expect(blockOf.has(b), `block ${b} in the copy`).toBe(true);
      const data = (b: string) => v.dashboard.data.widgets[blockOf.get(b)!];
      expect(data('problems').state).toBe('ok');
      expect(data('problems').data.problem_sensors.length, 'a problem in the scope').toBeGreaterThan(0);
      expect(data('acknowledged').data.acknowledged_sensors.length, 'an acknowledged sensor in the scope').toBeGreaterThan(0);
      expect(data('recent_events').data.recent_events.length, 'events in the scope').toBeGreaterThan(0);

      const page = await wall(browser, sc.token, width);
      const errors: string[] = [];
      page.on('pageerror', (e) => errors.push(String(e)));
      page.on('console', (m) => {
        if (m.type() === 'error' && /Provider|useAuth|useTheme/.test(m.text())) errors.push(m.text());
      });
      const dash = page.getByTestId('kiosk-dashboard');
      await expect(dash).toHaveAttribute('data-dashboard-id', String(copy.id), { timeout: 20_000 });
      await expect(page.getByTestId('app-error-message')).toHaveCount(0);
      await expect(page.locator('body')).not.toContainText('useAuth');
      await expect(page.locator('body')).not.toContainText('AuthProvider');
      // the blocks render their payload
      await expect(dash.getByTestId('kiosk-headline')).toBeVisible();
      await expect(dash.locator(`[data-widget-id="${blockOf.get('problems')}"]`)).toContainText('QA closed port');
      await expect(dash.locator(`[data-widget-id="${blockOf.get('acknowledged')}"]`)).toContainText('QA closed port 2');
      await expect(dash.getByTestId('kiosk-event').first()).toBeVisible();
      // no controls or links on the wall (acknowledge, explain, context menus, column resizers, links to app pages)
      await expect(dash.locator('a, button, input, select, textarea, [role=button], [role=link], [tabindex]:not([tabindex="-1"])')).toHaveCount(0);
      // through the rotation and back: still no error
      await expect(dash).toHaveAttribute('data-dashboard-id', String(dashB), { timeout: 20_000 });
      await expect(dash).toHaveAttribute('data-dashboard-id', String(copy.id), { timeout: 20_000 });
      await expect(dash.getByTestId('kiosk-headline')).toBeVisible();
      await expect(page.getByTestId('app-error-message')).toHaveCount(0);
      expect(errors, errors.join('\n')).toEqual([]);
      await page.context().close();
    } finally {
      await admin.del(`/api/kiosk-screens/${sc.id}`).catch(() => undefined);
    }
  });
}

// ---------------------------------------------------------------- OFF: the rows are kept, the wall shows fixed widgets
test('feature OFF: the rotation rows are kept, the wall shows the fixed widgets; ON again: the rotation', async ({ browser }) => {
  const sc = await makeScreen({ dashboards: [{ dashboard_id: dashA }, { dashboard_id: dashB }], name: 'qa-i06 off wall' });
  try {
    await setFeatures(admin, { dashboards: false });
    const v = await kioskView(sc.token);
    expect(v.rotation).toBeNull();
    expect(v.dashboard).toBeNull();
    expect(v.summary).not.toBeNull();
    const item = ((await admin.get('/api/kiosk-screens')).items as any[]).find((x) => x.id === sc.id);
    expect(item.dashboards.map((d: any) => d.dashboard_id), 'rows kept while OFF').toEqual([dashA, dashB]);
    const page = await wall(browser, sc.token, 1920);
    await expect(page.getByTestId('kiosk-kpis')).toBeVisible({ timeout: 20_000 });
    await expect(page.getByTestId('kiosk-dashboard')).toHaveCount(0);
    // turning the feature on sends kiosk.refresh: the open wall switches to the rotation without a reload
    await page.evaluate(() => ((window as any).__i06NoReload = true));
    await setFeatures(admin, { dashboards: true });
    await expect(page.getByTestId('kiosk-dashboard')).toBeVisible({ timeout: 30_000 });
    expect(await page.evaluate(() => (window as any).__i06NoReload === true), 'no reload').toBe(true);
    await page.context().close();
  } finally {
    await setFeatures(admin, { dashboards: true });
    await admin.del(`/api/kiosk-screens/${sc.id}`).catch(() => undefined);
  }
});
