// [infra QA] i12 — status list: problems only by default, the count in its title (owner decision 2026-12-03,
// commit 880193d; data-model § [dash-D1] Options per type `status_list.show`; api.md § Batch data `status_list`
// `problems`, live rule for items outside the shown rows).
//   API — `show: "problems"` keeps down / unreachable / warning (`total` counts them); `problems` = problem items
//     after include_acknowledged, before limit, whatever `show`; an unknown value is refused (422);
//   editor — a new status list from the palette is "Problems only" (set-show), stored as `show: "problems"`; the
//     view titles an untitled problems-only list "Problems (n)" (status-list-count, data-count, screen-reader text
//     "n problems"); switching to "All items" shows every item (an untitled "all" list stays untitled);
//   healthy — zero problems is the clear state (status-list-no-problems), "Problems (0)"; an item turning into a
//     problem appears live (no reload: every candidate is a dependency), and leaves again when it recovers;
//   saved before — a definition without the key (stored through the API, or an export file from before) shows
//     every item; the settings dialog reads "All items"; the count is in the title only when it has a title.
// he / en, 1280 / 390 px; browser console free of errors. Turns `dashboards` on and restores it; removes what it creates.
import { expect, test, type Browser, type Page } from '@playwright/test';
import { join } from 'node:path';
import { mkdirSync } from 'node:fs';
import { ADMIN, Api, BASE_URL, SCREENSHOT_DIR, apiAs, httpTarget, loginViaApi, uid } from '../lib/helpers';
import { deleteDashboard, fixtureInventory, publicFeatures, restoreAccount, saveAccount, setFeatures, setLook, tr, type AccountState, type Fixture } from '../lib/dash';

test.describe.configure({ mode: 'serial' });
test.setTimeout(180_000);

type Lang = 'en' | 'he';
const SHOTS = process.env.D1_SHOTS ?? join(SCREENSHOT_DIR, 'qa');
let admin: Api;
let fx: Fixture | null = null;
let dashWas = false;
let state: AccountState | null = null;
const dashes: number[] = [];

const def = (widgets: any[]) => ({ schema: 1, variables: [], widgets, mobile: { order: null, heights: {} } });
const selector = (scope: any) => ({ selector: { of: 'sensors', scope, sensor_types: [], name_regex: null, status: [], channel: null, template: null } });
const list = (id: string, options: Record<string, unknown>, title: any = null, scope: any = null) => ({
  id, type: 'status_list', x: 0, y: 0, w: 6, h: 4, title, bind: selector(scope ?? { group_id: fx!.groupId }), options,
});
const widget = (page: Page, id: string) => page.locator(`[data-testid=dash-widget][data-widget-id="${id}"]`);
const UP = 'QA web';
const DOWN = ['QA closed port', 'QA closed port 2'];

async function newDash(name: string, widgets: any[]): Promise<any> {
  const d = await admin.post('/api/dashboards', { name, owner: { kind: 'personal' }, definition: def(widgets) });
  dashes.push(d.id);
  return d;
}
async function data(id: number): Promise<any> {
  return (await admin.post(`/api/dashboards/${id}/data`, {})).widgets;
}

test.beforeAll(async () => {
  admin = await apiAs();
  dashWas = !!(await publicFeatures(admin)).dashboards;
  await setFeatures(admin, { dashboards: true });
  fx = await fixtureInventory(admin, 'qa-i12');
  mkdirSync(SHOTS, { recursive: true });
});

test.afterAll(async ({ browser }) => {
  await httpTarget('ok').catch(() => undefined);
  for (const id of dashes) await deleteDashboard(admin, id);
  for (const d of (await admin.get('/api/dashboards')).items as any[]) if (/qa-i12/.test(d.name)) await deleteDashboard(admin, d.id);
  if (state) {
    const p = await open(browser, 1280);
    await restoreAccount(p.page, state);
    await p.page.context().close();
  }
  await fx?.cleanup();
  await setFeatures(admin, { dashboards: dashWas });
});

async function open(browser: Browser, width: number): Promise<{ page: Page; errors: string[] }> {
  const ctx = await browser.newContext({ baseURL: BASE_URL, viewport: { width, height: width < 640 ? 844 : 900 }, locale: 'en-US', timezoneId: 'UTC' });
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

const noHScroll = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1);

// ---------------------------------------------------------------- API
test('API: show=problems keeps down/unreachable/warning; problems counted after include_acknowledged, before limit; bad value refused', async () => {
  const d = await newDash(uid('qa-i12 api'), [
    list('p', { show: 'problems' }),
    { ...list('a', { show: 'all' }), x: 6 },
    { ...list('pna', { show: 'problems', include_acknowledged: false }), y: 4 },
    { ...list('lim', { show: 'all', limit: 1 }), x: 6, y: 4 },
    { ...list('ok', { show: 'problems' }, null, { device_id: fx!.deviceIds[0] }), y: 8 },
  ]);
  const w = await data(d.id);
  const names = (x: any) => (x.data.rows as any[]).map((r) => r.name).sort();
  expect(w.p.state, JSON.stringify(w.p)).toBe('ok');
  expect(names(w.p)).toEqual(DOWN);
  expect([w.p.data.total, w.p.data.problems]).toEqual([2, 2]);
  expect(names(w.a)).toEqual([...DOWN, UP].sort());
  expect([w.a.data.total, w.a.data.problems], 'show=all: total = every item, problems still counted').toEqual([3, 2]);
  expect(names(w.pna), 'acknowledged left out first').toEqual(['QA closed port']);
  expect([w.pna.data.total, w.pna.data.problems]).toEqual([1, 1]);
  expect(w.lim.data.rows).toHaveLength(1);
  expect([w.lim.data.total, w.lim.data.problems], 'problems before limit').toEqual([3, 2]);
  expect([w.ok.data.rows.length, w.ok.data.total, w.ok.data.problems], 'a healthy list').toEqual([0, 0, 0]);
  // every candidate is a dependency (an up sensor outside the shown rows still refetches the list)
  const deps = w.ok.deps ?? w.ok;
  expect(JSON.stringify(deps.sensor_ids ?? deps), 'the up sensor is a dependency of the problems-only list').toContain(String(fx!.up));
  // an unknown value → 422 at the option's location
  const bad = await admin.ctx.put(`/api/dashboards/${d.id}`, {
    data: { name: d.name, definition: def([list('p', { show: 'bogus' })]) },
    headers: { 'If-Match': `"${(await admin.get(`/api/dashboards/${d.id}`)).revision}"` },
  });
  expect(bad.status(), await bad.text()).toBe(422);
  expect(JSON.stringify((await bad.json()).error)).toContain('"show"');
});

// ---------------------------------------------------------------- editor: a new list → problems only → all
for (const [lang, width] of [['en', 1280], ['he', 390], ['he', 1280], ['en', 390]] as const) {
  test(`editor: a new status list is problems-only with the count in its title; switch to all — ${lang}, ${width} px`, async ({ browser }) => {
    const d = await newDash(uid(`qa-i12 new ${lang} ${width}`), []);
    const { page, errors } = await open(browser, width);
    await setLook(page, lang, 'light');
    await page.goto(`/dashboards/${d.id}/edit`);
    await expect(page.getByTestId('dash-editor')).toBeVisible();
    await page.getByTestId('dash-add').click();
    await page.getByTestId('dash-palette').locator('button[data-type="status_list"]').click();
    const dlg = page.getByTestId('widget-settings');
    await expect(dlg).toBeVisible();
    await expect(dlg.getByTestId('set-show'), 'a new list: problems only').toHaveValue('problems');
    await expect(dlg.getByTestId('set-show').locator('option')).toHaveText([tr('infra.dash.set.showProblems', {}, lang), tr('infra.dash.set.showAll', {}, lang)]);
    await dlg.getByTestId('sel-scope').selectOption('group');
    await dlg.getByTestId('sel-scope-group').selectOption(String(fx!.groupId));
    await dlg.getByTestId('settings-apply').click();
    await expect(dlg).toBeHidden();
    await page.getByTestId('dash-done').click();
    await expect(page.getByTestId('dash-view')).toBeVisible();
    const stored = (await admin.get(`/api/dashboards/${d.id}`)).definition.widgets;
    expect(stored).toHaveLength(1);
    expect(stored[0].options.show, 'stored as problems').toBe('problems');
    const wid = stored[0].id;
    const w = widget(page, wid);
    await expect(w).toHaveAttribute('data-state', 'ok', { timeout: 30_000 });
    // untitled problems-only list: "Problems (2)"; the count readable for screen readers
    const h = w.getByRole('heading');
    await expect(h).toContainText(tr('infra.dash.w.problemsTitle', {}, lang));
    const count = w.getByTestId('status-list-count');
    await expect(count).toHaveAttribute('data-count', '2');
    await expect(count).toHaveText('(2)');
    await expect(h.locator('.sr-only')).toContainText(tr('infra.dash.w.problemsCount', { count: 2 }, lang));
    await expect(w, 'aria-label names the list').toHaveAttribute('aria-label', tr('infra.dash.w.problemsTitle', {}, lang));
    const rows = w.getByTestId('list-row');
    await expect(rows).toHaveCount(2);
    for (const n of DOWN) await expect(rows.filter({ hasText: new RegExp(`${n}(?! 2)`) })).toHaveCount(1);
    await expect(w).not.toContainText(UP);
    expect(await noHScroll(page), 'no horizontal scroll').toBe(true);
    await page.screenshot({ path: join(SHOTS, `i12-problems-${lang}-${width}.png`) });
    // switch to "All items"
    await page.goto(`/dashboards/${d.id}/edit?widget=${wid}`);
    await expect(dlg.getByTestId('set-show')).toHaveValue('problems');
    await dlg.getByTestId('set-show').selectOption('all');
    await dlg.getByTestId('settings-apply').click();
    await page.getByTestId('dash-done').click();
    await expect(page.getByTestId('dash-view')).toBeVisible();
    expect((await admin.get(`/api/dashboards/${d.id}`)).definition.widgets[0].options.show).toBe('all');
    await expect(w.getByTestId('list-row')).toHaveCount(3, { timeout: 30_000 });
    await expect(w.getByTestId('list-row').filter({ hasText: UP })).toHaveCount(1);
    // the problems come first
    await expect(w.getByTestId('list-row').last()).toContainText(UP);
    // documented reading: an untitled "all" list stays untitled (no heading, no count)
    await expect(w.getByRole('heading')).toHaveCount(0);
    await expect(w.getByTestId('status-list-count')).toHaveCount(0);
    expect(errors, 'browser console').toEqual([]);
    await page.context().close();
  });
}

// ---------------------------------------------------------------- healthy list, live
for (const [lang, width] of [['en', 1280], ['he', 390]] as const) {
  test(`healthy: "no problems" state and "Problems (0)"; an item turning into a problem appears live and leaves on recovery — ${lang}, ${width} px`, async ({ browser }) => {
    test.setTimeout(240_000);
    const d = await newDash(uid(`qa-i12 healthy ${lang}`), [
      list('ok', { show: 'problems' }, null, { device_id: fx!.deviceIds[0] }),
      { ...list('okt', { show: 'problems' }, { en: 'Web', he: 'אתר' }, { device_id: fx!.deviceIds[0] }), x: 6 },
    ]);
    const { page, errors } = await open(browser, width);
    await setLook(page, lang, 'light');
    await page.goto(`/dashboards/${d.id}`);
    const w = widget(page, 'ok');
    await expect(w).toHaveAttribute('data-state', 'ok', { timeout: 30_000 });
    const clear = w.getByTestId('status-list-no-problems');
    await expect(clear).toBeVisible();
    await expect(clear).toHaveAttribute('role', 'status');
    await expect(clear).toContainText(tr('infra.dash.w.noProblems', {}, lang));
    await expect(clear).toContainText(tr('infra.dash.w.noProblemsHint', {}, lang));
    await expect(w.getByRole('heading')).toContainText(tr('infra.dash.w.problemsTitle', {}, lang));
    await expect(w.getByTestId('status-list-count')).toHaveAttribute('data-count', '0');
    await expect(w.getByTestId('list-row')).toHaveCount(0);
    // the box is not empty: the clear state fills a visible area
    const box = await clear.boundingBox();
    expect(box!.height, 'the clear state is visible').toBeGreaterThanOrEqual(40);
    // a titled list: its own title with the count
    const wt = widget(page, 'okt');
    await expect(wt.getByRole('heading')).toContainText(lang === 'he' ? 'אתר' : 'Web');
    // its own title, not "Problems" (visible text only: the screen-reader count says "n problems")
    expect((await wt.getByRole('heading').evaluate((h) => h.firstChild?.textContent ?? '')).trim()).toBe(lang === 'he' ? 'אתר' : 'Web');
    await expect(wt.getByTestId('status-list-count')).toHaveAttribute('data-count', '0');
    await page.screenshot({ path: join(SHOTS, `i12-healthy-${lang}-${width}.png`) });
    // live: the up sensor fails (no reload)
    await page.evaluate(() => ((window as any).__i12NoReload = true));
    try {
      await httpTarget('fail');
      await admin.post(`/api/sensors/${fx!.up}/run`);
      await expect.poll(async () => (await admin.get(`/api/sensors/${fx!.up}`)).status, { timeout: 60_000 }).toBe('down');
      await expect(w.getByTestId('list-row').filter({ hasText: UP }), 'appears live').toHaveCount(1, { timeout: 30_000 });
      await expect(w.getByTestId('status-list-count')).toHaveAttribute('data-count', '1');
      await expect(w.getByRole('heading').locator('.sr-only')).toContainText(tr('infra.dash.w.problemsCount', { count: 1 }, lang));
      await expect(clear).toHaveCount(0);
      await expect(wt.getByTestId('status-list-count')).toHaveAttribute('data-count', '1');
      await page.screenshot({ path: join(SHOTS, `i12-live-problem-${lang}-${width}.png`) });
    } finally {
      await httpTarget('ok');
    }
    await admin.post(`/api/sensors/${fx!.up}/run`);
    await expect.poll(async () => (await admin.get(`/api/sensors/${fx!.up}`)).status, { timeout: 60_000 }).toBe('up');
    await expect(w.getByTestId('status-list-no-problems'), 'back to the clear state').toBeVisible({ timeout: 30_000 });
    await expect(w.getByTestId('status-list-count')).toHaveAttribute('data-count', '0');
    expect(await page.evaluate(() => (window as any).__i12NoReload === true), 'no reload').toBe(true);
    expect(await noHScroll(page)).toBe(true);
    expect(errors, 'browser console').toEqual([]);
    await page.context().close();
  });
}

// ---------------------------------------------------------------- saved before the change
test('saved before the change: no `show` key = every item (API store and an older export file); settings read "All items"; count only with a title', async ({ browser }) => {
  const legacy = [
    { ...list('lt', { limit: 50, include_acknowledged: true, sort: 'problems_first' }, 'QA legacy'), x: 0 },
    { ...list('lu', {}), x: 6 },
  ];
  const d = await newDash(uid('qa-i12 legacy'), legacy);
  const stored = (await admin.get(`/api/dashboards/${d.id}`)).definition.widgets;
  // what the server keeps for the stored list (documented: absent = all; either absent or "all" is the contract)
  for (const s of stored) expect([undefined, 'all'], `${s.id}: stored show ${s.options.show}`).toContain(s.options.show);
  const w = await data(d.id);
  for (const id of ['lt', 'lu']) {
    expect(w[id].data.rows.map((r: any) => r.name).sort(), `${id}: every item`).toEqual([...DOWN, UP].sort());
    expect([w[id].data.total, w[id].data.problems]).toEqual([3, 2]);
  }
  // an export file from before the key: the import keeps every item
  const exp = await (await admin.ctx.get(`/api/dashboards/${d.id}/export`)).json();
  for (const x of exp.definition.widgets) delete x.options.show;
  const name = uid('qa-i12 legacy import');
  const dry = await admin.post('/api/dashboards/import', { file_name: 'old.json', file: exp, owner: { kind: 'personal' }, name, dry_run: true });
  const imp = await admin.ctx.post('/api/dashboards/import', { data: { file_name: 'old.json', file: exp, owner: { kind: 'personal' }, name, dry_run: false, digest: dry.digest } });
  expect(imp.status(), await imp.text()).toBe(201);
  const impId = (await imp.json()).id ?? (await imp.json()).item?.id;
  dashes.push(impId);
  const wi = await data(impId);
  for (const id of ['lt', 'lu']) expect(wi[id].data.rows, `imported ${id}: every item`).toHaveLength(3);

  for (const [lang, width] of [['en', 1280], ['he', 390]] as const) {
    const { page, errors } = await open(browser, width);
    await setLook(page, lang, 'light');
    for (const id of [d.id, impId]) {
      await page.goto(`/dashboards/${id}`);
      const lt = widget(page, 'lt');
      const lu = widget(page, 'lu');
      await expect(lt).toHaveAttribute('data-state', 'ok', { timeout: 30_000 });
      await expect(lt.getByTestId('list-row')).toHaveCount(3);
      await expect(lu.getByTestId('list-row')).toHaveCount(3);
      await expect(lt.getByRole('heading')).toContainText('QA legacy');
      await expect(lt.getByTestId('status-list-count'), 'titled: count in the title').toHaveAttribute('data-count', '2');
      await expect(lu.getByRole('heading'), 'untitled "all": stays untitled').toHaveCount(0);
      await expect(lu.getByTestId('status-list-no-problems')).toHaveCount(0);
    }
    await page.screenshot({ path: join(SHOTS, `i12-legacy-${lang}-${width}.png`) });
    await page.goto(`/dashboards/${d.id}/edit?widget=lu`);
    await expect(page.getByTestId('widget-settings').getByTestId('set-show'), 'stored without the key: "All items"').toHaveValue('all');
    expect(errors, 'browser console').toEqual([]);
    await page.context().close();
  }
});
