// [scope] 110 — one alert rule over a chosen set of sensors (release 1.8.0, docs/api.md § [scope]).
// Three killable lab devices (Ping, HTTP, TCP each; tests/sim/grouping_lab.py, outages with iptables):
//   A in "Site", B in "Access" (a group nested under "Site"), C in "Other".
// Alert grouping is turned off for the spec, so every matched sensor sends its own webhook and the assertions
// compare the exact set of notified sensor ids per rule (each rule has its own webhook path).
// Covered: a rule by sensor type (made in the UI) fires for two devices' HTTP sensors and not for their Ping / TCP;
// a group scope includes the nested group and nothing outside; type + group; specific sensors (picked in the
// UI); a legacy one-sensor rule still fires and opens as "Selected" with that sensor; the empty-scope warning,
// the save confirmation and the list warning (also for a scope emptied by a deletion); Hebrew RTL at 390 px.
// Screenshots for review (deviceScaleFactor 2) go to SCOPE_SHOT_DIR.
import { expect, test, type Browser, type Locator, type Page } from '@playwright/test';
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { BASE_URL, apiAs, defaultGroupId, loginViaApi, uid, webhookRecords, type Api } from '../lib/helpers';
import { raw } from '../lib/lab';
import { T } from '../lib/lab2b2';
import {
  IP,
  haveIptables,
  horizontalOverflowOf,
  kill,
  revive,
  sleep,
  suiteDevice,
  suiteSetup,
  suiteTeardown,
  waitStatuses,
  webhookChannel,
  type LabDevice,
  type Suite,
} from '../lib/labGrouping';

test.skip(!haveIptables(), 'iptables (root) needed for the killable lab target');
test.describe.configure({ mode: 'serial' });

const SHOTS =
  process.env.SCOPE_SHOT_DIR ?? join(__dirname, '..', 'test-results', 'screenshots', 'qa-scope');
const tag = Date.now().toString(36);
let api: Api;
let s: Suite;
let A: LabDevice;
let B: LabDevice;
let C: LabDevice;
const G = { site: 0, access: 0, other: 0, empty: 0 };
const names = {
  site: `qa110-Site-${tag}`,
  access: `qa110-Access-${tag}`,
  other: `qa110-Other-${tag}`,
  empty: `qa110-Empty-${tag}`,
};
const extraDevices: number[] = [];

type Scope = { mode: 'all' | 'selected'; sensor_ids?: number[]; sensor_types?: string[]; group_ids?: number[]; device_ids?: number[] };

/** A webhook channel on its own path; returns the id, the path and the channel's checkbox label. */
async function channel(name: string): Promise<{ id: number; path: string; label: string }> {
  const path = `/scope-${tag}-${name}`;
  const id = await webhookChannel(api, path);
  const ch = await api.get(`/api/notification-channels/${id}`);
  return { id, path, label: `${ch.name} (${T('channels.webhook')})` };
}
async function ruleApi(name: string, ch: number, body: Record<string, unknown>): Promise<any> {
  const r = await api.post('/api/alert-rules', { name, on_statuses: ['down', 'up'], delay_s: 0, enabled: true, channel_ids: [ch], ...body });
  s.rules.push(r);
  return r;
}
async function ruleByName(name: string): Promise<any> {
  const r = (await api.get('/api/alert-rules?page_size=1000')).items.find((x: any) => x.name === name);
  expect(r, `rule ${name}`).toBeTruthy();
  if (!s.rules.some((x) => x.id === r.id)) s.rules.push(r);
  return r;
}
/**
 * This suite's sensors among those that got a "problem" webhook on the path. A rule scoped by type or by
 * group can also match a device another spec left on the same lab IP (CI run 47380606690: a device of 108
 * was notified here); the cleanup now fails loudly for such a leftover, and this spec only judges its own
 * sensors. Every one of A, B and C's sensors still counts, so "and not the others" is still asserted.
 */
const foreignNoted = new Set<string>();
async function notified(path: string): Promise<number[]> {
  const own = new Set([A, B, C].flatMap((d) => d.ids));
  const ids = (await webhookRecords())
    .filter((r) => r.path === path && r.body?.stage === 'problem' && r.body?.sensor?.id)
    .map((r) => r.body.sensor.id as number);
  for (const id of new Set(ids.filter((x) => !own.has(x)))) {
    const note = `${path}: sensor ${id}`;
    if (!foreignNoted.has(note)) {
      foreignNoted.add(note);
      test.info().annotations.push({ type: 'foreign-sensor-ignored', description: note });
    }
  }
  return [...new Set(ids.filter((id) => own.has(id)))].sort((a, b) => a - b);
}
const sorted = (a: number[]) => [...a].sort((x, y) => x - y);
/** Waits for exactly `want` (of this suite's sensors) on the path, then a quiet period in which no other of
 * them arrives. */
async function expectNotified(path: string, want: number[]) {
  await expect.poll(() => notified(path), { timeout: 45_000, intervals: [500, 1000] }).toEqual(sorted(want));
  await sleep(6000);
  expect(await notified(path)).toEqual(sorted(want));
}
async function outage(devs: LabDevice[]) {
  for (const d of devs) await kill(s, d);
  await waitStatuses(api, devs.flatMap((d) => d.ids), 'down');
}
async function recover(devs: LabDevice[]) {
  for (const d of devs) await revive(s, d);
  await waitStatuses(api, devs.flatMap((d) => d.ids), 'up');
}
async function preview(scope: Scope): Promise<any> {
  return api.post('/api/alert-rules/scope-preview', { scope });
}

async function openNewRule(page: Page, name: string, chLabel: string): Promise<Locator> {
  await page.goto('/notifications?tab=rules');
  await expect(page.getByTestId('rules')).toBeVisible();
  await page.getByRole('button', { name: T('rules.add') }).first().click();
  const dlg = page.getByRole('dialog');
  await dlg.getByLabel(new RegExp(`^${T('common.name')}`)).fill(name);
  await dlg.getByLabel(chLabel, { exact: true }).check();
  return dlg;
}
async function selectMode(dlg: Locator) {
  await dlg.getByRole('radio', { name: T('ruleScope.modeSelected'), exact: true }).check();
  await expect(dlg.getByTestId('scope-explain')).toHaveText(T('ruleScope.explain'));
}
const typeChip = (dlg: Locator, type: string, lang: 'en' | 'he' = 'en') =>
  dlg.getByTestId('scope-types').getByRole('checkbox', { name: T(`sensorType.${type}`, {}, lang), exact: true });
/** a covered group's name ends with "(included)" */
const groupBox = (dlg: Locator, name: string) =>
  dlg.getByTestId('scope-groups').getByRole('checkbox', { name: new RegExp(`^${name}(\\s|$)`) });
const ruleRow = (page: Page, name: string) => page.getByTestId('rule-row').filter({ hasText: name });

async function ctxPage(browser: Browser, o: { lang: 'en' | 'he'; width?: number; dark?: boolean }): Promise<Page> {
  const ctx = await browser.newContext({
    baseURL: BASE_URL,
    viewport: { width: o.width ?? 1440, height: o.width ? 844 : 900 },
    deviceScaleFactor: 2,
    colorScheme: o.dark ? 'dark' : 'light',
    locale: o.lang === 'he' ? 'he-IL' : 'en-US',
    timezoneId: 'UTC',
  });
  const page = await ctx.newPage();
  await page.addInitScript((sch) => localStorage.setItem('netmon.theme', sch), o.dark ? 'dark' : 'light');
  await loginViaApi(page, undefined, '/');
  const r = await page.request.patch('/api/auth/me', { data: { language: o.lang } });
  expect(r.status(), await r.text()).toBe(200);
  return page;
}
async function noHScroll(page: Page, what: string) {
  await page.waitForTimeout(400);
  const o = await horizontalOverflowOf(page);
  expect(o.scrollWidth, `${what}: horizontal scroll (${o.scrollWidth} > ${o.clientWidth}) ${o.offenders.join(', ')}`).toBeLessThanOrEqual(o.clientWidth);
}
async function shot(page: Page, name: string) {
  mkdirSync(SHOTS, { recursive: true });
  await page.screenshot({ path: join(SHOTS, `${name}.png`) });
}

test.beforeAll(async () => {
  test.setTimeout(240_000);
  api = await apiAs();
  s = await suiteSetup(api, 'scope110', await defaultGroupId(api));
  // every matched sensor sends its own message (the grouping has its own specs)
  await api.put('/api/settings', { alert_grouping_enabled: false });
  G.site = (await api.post('/api/groups', { name: names.site, parent_id: null })).id;
  G.access = (await api.post('/api/groups', { name: names.access, parent_id: G.site })).id;
  G.other = (await api.post('/api/groups', { name: names.other, parent_id: null })).id;
  G.empty = (await api.post('/api/groups', { name: names.empty, parent_id: null })).id;
  const sensors = ['ping', 'http', 'tcp'] as const;
  A = await suiteDevice(s, { ip: IP.sw, group_id: G.site, sensors: [...sensors], name: `qa110-a-${tag}` });
  B = await suiteDevice(s, { ip: IP.two, group_id: G.access, sensors: [...sensors], name: `qa110-b-${tag}` });
  C = await suiteDevice(s, { ip: IP.parent, group_id: G.other, sensors: [...sensors], name: `qa110-c-${tag}` });
});

test.afterAll(async () => {
  await raw(api, 'PATCH', '/api/auth/me', { language: 'en' });
  for (const id of extraDevices) await raw(api, 'DELETE', `/api/devices/${id}`);
  await suiteTeardown(s);
  for (const id of [G.access, G.site, G.other, G.empty]) if (id) await raw(api, 'DELETE', `/api/groups/${id}`);
});

test('a rule by sensor type (made in the UI) fires for two devices and not for the other types', async ({ page }) => {
  const ch = await channel('type');
  const name = `qa110-type-${tag}`;
  await loginViaApi(page, undefined, '/notifications?tab=rules');
  const dlg = await openNewRule(page, name, ch.label);
  // All sensors is the default; the preview counts every sensor
  await expect(dlg.getByRole('radio', { name: T('ruleScope.modeAll'), exact: true })).toBeChecked();
  await selectMode(dlg);
  await expect(dlg.getByTestId('scope-empty')).toContainText(T('ruleScope.emptyTitle'));
  await typeChip(dlg, 'http').check();
  const p = await preview({ mode: 'selected', sensor_types: ['http'] });
  expect(p.matched_sensor_count).toBeGreaterThanOrEqual(3);
  await expect(dlg.getByTestId('scope-count')).toHaveText(T('ruleScope.appliesTo', { count: p.matched_sensor_count }));
  await dlg.getByRole('button', { name: T('ruleScope.showList') }).click();
  await expect(dlg.getByTestId('scope-preview-list').getByText(`${A.name} / HTTP`, { exact: true })).toBeVisible();
  await dlg.getByRole('button', { name: T('common.save'), exact: true }).click();
  await expect(page.getByRole('dialog')).toHaveCount(0);
  const r = await ruleByName(name);
  expect(r.scope).toEqual({ mode: 'selected', sensor_ids: [], sensor_types: ['http'], group_ids: [], device_ids: [] });
  expect(r.sensor_id).toBeNull();
  expect(r.matched_sensor_count).toBe(p.matched_sensor_count);
  // the list: a readable summary with the count
  await expect(ruleRow(page, name).getByTestId('rule-scope')).toHaveText(
    `${T('ruleScope.summary.types', { types: T('sensorType.http') })}(${T('ruleScope.count', { count: p.matched_sensor_count })})`,
  );

  await outage([A, B]);
  await expectNotified(ch.path, [A.s.http.id, B.s.http.id]);
  await recover([A, B]);
});

test('a group scope includes the nested group and nothing outside it', async () => {
  const ch = await channel('group');
  const r = await ruleApi(`qa110-group-${tag}`, ch.id, { scope: { mode: 'selected', group_ids: [G.site] } });
  expect(r.matched_sensor_count).toBe(6);
  expect(r.scope_empty).toBe(false);
  await outage([B, C]);
  await expectNotified(ch.path, B.ids);
  await recover([B, C]);
});

test('type + group: only that type inside the group (nested included)', async () => {
  const ch = await channel('mix');
  const scope = { mode: 'selected', sensor_types: ['tcp_port'], group_ids: [G.site] };
  expect((await preview(scope as Scope)).matched_sensor_count).toBe(2);
  await ruleApi(`qa110-mix-${tag}`, ch.id, { scope });
  await outage([A, B, C]);
  await expectNotified(ch.path, [A.s.tcp.id, B.s.tcp.id]);
  await recover([A, B, C]);
});

test('specific sensors picked in the UI (searchable picker), added to nothing else', async ({ page }) => {
  const ch = await channel('specific');
  const name = `qa110-specific-${tag}`;
  await loginViaApi(page, undefined, '/notifications?tab=rules');
  const dlg = await openNewRule(page, name, ch.label);
  await selectMode(dlg);
  const box = dlg.getByRole('combobox', { name: T('ruleScope.specificSensors'), exact: true });
  for (const [d, sensor] of [
    [A, 'Ping'],
    [C, 'HTTP'],
  ] as const) {
    await box.fill(`${d.name} ${sensor}`);
    await dlg.getByRole('option', { name: new RegExp(`^${d.name} / ${sensor}\\b`) }).click();
    await expect(dlg.getByTestId('scope-sensors-chip').filter({ hasText: `${d.name} / ${sensor}` })).toBeVisible();
  }
  await box.press('Escape');
  await expect(page.getByRole('dialog')).toBeVisible(); // Escape closed the list, not the dialog
  await expect(dlg.getByTestId('scope-count')).toHaveText(T('ruleScope.appliesTo', { count: 2 }));
  await dlg.getByRole('button', { name: T('common.save'), exact: true }).click();
  await expect(page.getByRole('dialog')).toHaveCount(0);
  const r = await ruleByName(name);
  expect(r.scope.sensor_ids).toEqual(sorted([A.s.ping.id, C.s.http.id]));
  expect(r.matched_sensor_count).toBe(2);
  await expect(ruleRow(page, name).getByTestId('rule-scope')).toHaveText(
    `${T('ruleScope.summary.specific', { count: 2 })}(${T('ruleScope.count', { count: 2 })})`,
  );
  await outage([A, C]);
  await expectNotified(ch.path, [A.s.ping.id, C.s.http.id]);
  await recover([A, C]);
});

test('a legacy one-sensor rule (sensor_id) still fires and opens as Selected with that sensor', async ({ page }) => {
  const ch = await channel('legacy');
  const name = `qa110-legacy-${tag}`;
  const r = await ruleApi(name, ch.id, { sensor_id: B.s.tcp.id });
  expect(r.scope).toEqual({ mode: 'selected', sensor_ids: [B.s.tcp.id], sensor_types: [], group_ids: [], device_ids: [] });
  expect(r.sensor_id).toBe(B.s.tcp.id);
  expect(r.matched_sensor_count).toBe(1);
  await loginViaApi(page, undefined, '/notifications?tab=rules');
  await expect(ruleRow(page, name).getByTestId('rule-scope')).toHaveText(`${B.name} / TCP(${T('ruleScope.count', { count: 1 })})`);
  await ruleRow(page, name).getByRole('button', { name: T('common.edit'), exact: true }).click();
  const dlg = page.getByRole('dialog');
  await expect(dlg.getByRole('radio', { name: T('ruleScope.modeSelected'), exact: true })).toBeChecked();
  await expect(dlg.getByTestId('scope-sensors-chip')).toHaveText(`${B.name} / TCP`);
  await expect(dlg.getByTestId('scope-count')).toHaveText(T('ruleScope.appliesTo', { count: 1 }));
  await dlg.getByRole('button', { name: T('common.cancel'), exact: true }).click();
  await outage([B]);
  await expectNotified(ch.path, [B.s.tcp.id]);
  await recover([B]);
});

test('empty scope: warning, nothing chosen is refused, saving a scope that matches nothing asks first', async ({ page }) => {
  const ch = await channel('empty');
  const name = `qa110-empty-${tag}`;
  await loginViaApi(page, undefined, '/notifications?tab=rules');
  const dlg = await openNewRule(page, name, ch.label);
  await selectMode(dlg);
  // nothing chosen: the warning, and Save says what to choose (the server refuses it)
  await expect(dlg.getByTestId('scope-empty')).toContainText(T('ruleScope.emptyTitle'));
  await dlg.getByRole('button', { name: T('common.save'), exact: true }).click();
  await expect(dlg.getByTestId('scope-no-choice')).toHaveText(T('ruleScope.noChoice'));
  // a type in a group without devices: matches nothing
  await typeChip(dlg, 'ping').check();
  await groupBox(dlg, names.empty).check();
  await expect(dlg.getByTestId('scope-empty')).toContainText(T('ruleScope.emptyHint'));
  await dlg.getByRole('button', { name: T('common.save'), exact: true }).click();
  const confirm = page.getByTestId('scope-confirm');
  await expect(confirm).toContainText(T('ruleScope.confirmText'));
  await confirm.getByRole('button', { name: T('ruleScope.confirmBack'), exact: true }).click();
  await expect(confirm).toHaveCount(0);
  await dlg.getByRole('button', { name: T('common.save'), exact: true }).click();
  await page.getByTestId('scope-confirm').getByRole('button', { name: T('ruleScope.confirmSave'), exact: true }).click();
  await expect(page.getByRole('dialog')).toHaveCount(0);
  const r = await ruleByName(name);
  expect(r.matched_sensor_count).toBe(0);
  expect(r.scope_empty).toBe(false);
  await expect(ruleRow(page, name).getByTestId('rule-scope-empty')).toHaveText(T('ruleScope.matchesNothing'));

  // a scope emptied by a deletion: the rule stays, reads scope_empty, the list warns
  const dev = await api.post('/api/devices', { group_id: G.other, name: `qa110-gone-${tag}`, host: '127.0.0.1', auto_sensors: [] });
  extraDevices.push(dev.id);
  const gone = `qa110-gone-rule-${tag}`;
  await ruleApi(gone, ch.id, { scope: { mode: 'selected', device_ids: [dev.id] } });
  await api.del(`/api/devices/${dev.id}`);
  const after = await ruleByName(gone);
  expect(after.scope_empty).toBe(true);
  expect(after.scope.device_ids).toEqual([]);
  await page.reload();
  await expect(ruleRow(page, gone).getByTestId('rule-scope-empty')).toHaveText(T('ruleScope.matchesNothing'));
  await expect(ruleRow(page, gone).getByTestId('rule-scope')).toContainText(T('ruleScope.summary.nothing'));
});

test('Hebrew RTL at 390 px: the scope section reads in Hebrew, no horizontal scroll, Save stays in view', async ({ browser }) => {
  const page = await ctxPage(browser, { lang: 'he', width: 390 });
  await page.goto('/notifications?tab=rules');
  await expect(page.locator('html')).toHaveAttribute('dir', 'rtl');
  await page.getByRole('button', { name: T('rules.add', {}, 'he') }).first().click();
  const dlg = page.getByRole('dialog');
  await dlg.getByRole('radio', { name: T('ruleScope.modeSelected', {}, 'he'), exact: true }).check();
  await expect(dlg.getByTestId('scope-explain')).toHaveText(T('ruleScope.explain', {}, 'he'));
  await expect(dlg.getByRole('group', { name: T('ruleScope.types', {}, 'he'), exact: true })).toBeVisible();
  await typeChip(dlg, 'tcp_port', 'he').check();
  await groupBox(dlg, names.site).check();
  // the nested group is shown as covered
  await expect(groupBox(dlg, names.access)).toBeDisabled();
  await expect(groupBox(dlg, names.access)).toBeChecked();
  await expect(dlg.getByTestId('scope-count')).toHaveText(T('ruleScope.appliesTo', { count: 2 }, 'he'));
  const devices = dlg.getByRole('combobox', { name: T('ruleScope.devices', {}, 'he'), exact: true });
  await devices.fill(C.name);
  await dlg.getByRole('option', { name: new RegExp(`^${C.name}`) }).click();
  await devices.press('Escape');
  await expect(dlg.getByTestId('scope-count')).toHaveText(T('ruleScope.appliesTo', { count: 3 }, 'he'));
  await noHScroll(page, 'rule dialog he 390');
  await dlg.getByTestId('scope-sensors').scrollIntoViewIfNeeded();
  await expect(dlg.getByRole('button', { name: T('common.save', {}, 'he'), exact: true })).toBeInViewport();
  await expect(dlg.getByRole('button', { name: T('common.cancel', {}, 'he'), exact: true })).toBeInViewport();
  await page.context().close();
});

test('screenshots for review: dialog en/he, light/dark, desktop/390; preview; empty warning; the list', async ({ browser }) => {
  test.setTimeout(240_000);
  for (const lang of ['en', 'he'] as const)
    for (const dark of [false, true])
      for (const width of [undefined, 390]) {
        const page = await ctxPage(browser, { lang, dark, width });
        const suffix = `${lang}-${dark ? 'dark' : 'light'}-${width ?? 'desktop'}`;
        await page.goto('/notifications?tab=rules');
        await expect(page.getByTestId('rules')).toBeVisible();
        if (!dark) {
          await expect(ruleRow(page, `qa110-type-${tag}`).getByTestId('rule-scope')).toBeVisible();
          await page.getByTestId('rules').scrollIntoViewIfNeeded();
          await shot(page, `list-${suffix}`);
        }
        await page.getByRole('button', { name: T('rules.add', {}, lang) }).first().click();
        const dlg = page.getByRole('dialog');
        await dlg.getByLabel(new RegExp(`^${T('common.name', {}, lang)}`)).fill(lang === 'he' ? 'גיבוי תצורה נכשל' : 'Config backup failed');
        await dlg.getByRole('radio', { name: T('ruleScope.modeSelected', {}, lang), exact: true }).check();
        await shot(page, `dialog-empty-warning-${suffix}`);
        await typeChip(dlg, 'tcp_port', lang).check();
        await groupBox(dlg, names.site).check();
        await expect(dlg.getByTestId('scope-count')).toHaveText(T('ruleScope.appliesTo', { count: 2 }, lang));
        await dlg.getByTestId('rule-scope-field').scrollIntoViewIfNeeded();
        await shot(page, `dialog-${suffix}`);
        await dlg.getByRole('button', { name: T('ruleScope.showList', {}, lang) }).click();
        await dlg.getByTestId('scope-preview-list').scrollIntoViewIfNeeded();
        await shot(page, `dialog-preview-${suffix}`);
        const sensorsBox = dlg.getByRole('combobox', { name: T('ruleScope.specificSensors', {}, lang), exact: true });
        await sensorsBox.fill('qa110');
        await expect(dlg.getByRole('listbox')).toBeVisible();
        await shot(page, `dialog-picker-${suffix}`);
        await page.context().close();
      }
});
