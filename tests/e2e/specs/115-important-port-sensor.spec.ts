import { expect, test, type Browser, type Page } from '@playwright/test';
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { Api, apiAs, BASE_URL, loginViaApi, SCREENSHOT_DIR } from '../lib/helpers';
import { raw } from '../lib/lab';
import { IP, T, openPorts } from '../lib/lab2b2';
import { freshSwitch, ifSensors } from '../lib/lab13';

// [1.8.1] 115 — marking a port important creates its interface sensor; removing the mark deletes it
// (api.md "[1.8.1] Important port: automatic interface sensor"). Own switch on the ArubaOS port sim:
// mark -> sensor with impact critical + toast + link, the port card updates without a reload; an existing sensor
// -> impact raised, no duplicate; un-mark -> confirmation from the preview -> sensor gone; back to automatic
// (kept when the criteria make the port important, deleted with the confirmation otherwise); a template re-apply
// does not duplicate; switch OFF -> 1.8.0 behaviour. Hebrew RTL at 390 px. Restores the setting and deletes the
// device it creates.
test.describe.configure({ mode: 'serial' });

const SHOT_DIR = process.env.PORT_SENSOR_SHOT_DIR ?? join(SCREENSHOT_DIR, 'port-sensor');
const TPL = 'hpe_arubaos_switch';

let api: Api;
let sw: any;
let accessA: any; // not important by the criteria
let accessB: any; // not important by the criteria (gets a sensor before the mark)
let crit: any; // important by the criteria
let other: any; // a third port that is not important (template apply target)
let savedSwitch: boolean | undefined;

const portsOf = async () => (await api.get(`/api/devices/${sw.id}/ports`)).ports as any[];
const sensorsOf = async (idx: number) => (await ifSensors(api, sw.id)).filter((s) => s.config.if_index === idx);

async function card(page: Page, idx: number) {
  await openPorts(page, sw.id, 'list', idx);
  const modal = page.getByTestId('port-modal');
  const chooser = modal.getByTestId('importance-chooser');
  await expect(chooser).toBeVisible({ timeout: 30_000 });
  return { modal, chooser };
}
const radio = (chooser: ReturnType<Page['locator']>, key: string, lang: 'en' | 'he' = 'en') =>
  chooser.getByRole('radio', { name: T(key, {}, lang), exact: true });

async function shot(page: Page, name: string) {
  mkdirSync(SHOT_DIR, { recursive: true });
  await page.waitForTimeout(300);
  await page.screenshot({ path: join(SHOT_DIR, `${name}.png`) });
}

async function phone(browser: Browser, lang: 'en' | 'he'): Promise<Page> {
  const ctx = await browser.newContext({
    baseURL: BASE_URL,
    viewport: { width: 390, height: 844 },
    locale: lang === 'he' ? 'he-IL' : 'en-US',
    timezoneId: 'UTC',
  });
  const page = await ctx.newPage();
  await loginViaApi(page, undefined, '/');
  expect((await page.request.patch('/api/auth/me', { data: { language: lang } })).status()).toBe(200);
  return page;
}
async function noHorizontalScroll(page: Page) {
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth),
  ).toBeLessThanOrEqual(0);
}

test.beforeAll(async () => {
  api = await apiAs();
  savedSwitch = (await api.get('/api/settings')).important_port_auto_sensor;
  expect(savedSwitch, 'ON by default').toBe(true);
  sw = await freshSwitch(api, IP.aos, 'qa115-sw');
  const ports = await portsOf();
  const plain = ports.filter((p) => p.kind === 'physical' && !p.important && p.importance_override == null);
  expect(plain.length, 'three ports that are not important').toBeGreaterThanOrEqual(3);
  [accessA, accessB, other] = plain;
  crit = ports.find((p) => p.important && p.importance_override == null);
  expect(crit, 'a port important by the criteria').toBeTruthy();
  expect(await ifSensors(api, sw.id)).toEqual([]);
});

// the Hebrew steps switch the admin's account language: every test starts in English
test.beforeEach(async () => {
  await api.patch('/api/auth/me', { language: 'en' });
});

test.afterAll(async () => {
  await api.put('/api/settings', { important_port_auto_sensor: savedSwitch ?? true }).catch(() => undefined);
  await api.patch('/api/auth/me', { language: 'en' }).catch(() => undefined);
  if (sw) await raw(api, 'DELETE', `/api/devices/${sw.id}`);
});

test('mark important -> the sensor appears with impact critical (toast, link, no reload)', async ({ page }) => {
  await loginViaApi(page, undefined, '/');
  const { modal, chooser } = await card(page, accessA.if_index);
  await expect(modal.getByRole('button', { name: T('ports.startMonitoring') })).toBeVisible();
  await radio(chooser, 'portImportance.important').click();
  await expect(
    page.getByRole('status').filter({ hasText: T('portSensor.created', { port: accessA.name }) }),
  ).toBeVisible();
  const link = chooser.getByTestId('port-sensor-created').getByRole('link');
  await expect(link).toHaveText(accessA.name);
  // the port card follows without a reload: the "Start monitoring" offer is gone
  await expect(modal.getByRole('button', { name: T('ports.startMonitoring') })).toHaveCount(0);
  const [s] = await sensorsOf(accessA.if_index);
  expect(s).toMatchObject({ impact: 'critical', name: accessA.name });
  expect(await sensorsOf(accessA.if_index)).toHaveLength(1);
  await expect(link).toHaveAttribute('href', `/sensors/${s.id}`);
  await shot(page, '115-marked-en');
});

test('existing sensor -> impact raised to critical, no duplicate', async ({ page }) => {
  const pre = await api.post('/api/sensors', {
    device_id: sw.id,
    type: 'snmp_interface',
    name: 'qa115 existing',
    interval_s: 60,
    config: { if_index: accessB.if_index, if_name: accessB.name },
  });
  expect(pre.impact).toBe('warning');
  await loginViaApi(page, undefined, '/');
  const { chooser } = await card(page, accessB.if_index);
  await radio(chooser, 'portImportance.important').click();
  await expect(
    page.getByRole('status').filter({ hasText: T('portSensor.raised', { port: accessB.name }) }),
  ).toBeVisible();
  const list = await sensorsOf(accessB.if_index);
  expect(list.map((s) => [s.id, s.impact])).toEqual([[pre.id, 'critical']]);
});

test('template re-apply does not duplicate the sensors of marked ports', async () => {
  const r = await api.post(`/api/devices/${sw.id}/apply-template`, {
    template_id: TPL,
    interfaces: [accessA.if_index, accessB.if_index, other.if_index],
  });
  const names = r.created.filter((c: any) => c.type === 'snmp_interface').map((c: any) => c.name);
  expect(names).not.toContain(accessA.name);
  expect(names).not.toContain(accessB.name);
  for (const p of [accessA, accessB]) {
    const list = await sensorsOf(p.if_index);
    expect(list.map((s) => s.impact)).toEqual(['critical']);
  }
  // "remove unselected" choosing another port keeps the marked ports' sensors
  const r2 = await api.post(`/api/devices/${sw.id}/apply-template`, {
    template_id: TPL,
    interfaces: [other.if_index],
    remove_unselected_interfaces: true,
  });
  expect(r2.removed).toEqual([]);
  expect(r2.kept_important.map((k: any) => k.name).sort()).toEqual(['qa115 existing', accessA.name].sort());
  expect(await sensorsOf(accessA.if_index)).toHaveLength(1);
  expect(await sensorsOf(accessB.if_index)).toHaveLength(1);
});

test('un-mark -> the confirmation says the sensor and its history go -> sensor gone (he, RTL, 390 px)', async ({
  browser,
}) => {
  const [s] = await sensorsOf(accessA.if_index);
  const page = await phone(browser, 'he');
  const { modal, chooser } = await card(page, accessA.if_index);
  await expect(page.locator('html')).toHaveAttribute('dir', 'rtl');
  await radio(chooser, 'portImportance.not', 'he').click();
  const confirm = page.getByTestId('port-sensor-confirm');
  await expect(confirm).toHaveText(T('portSensor.confirmOne', { name: s.name, port: accessA.name }, 'he'));
  await noHorizontalScroll(page);
  await shot(page, '115-unmark-confirm-he-390');
  // cancel keeps everything
  await page.getByRole('button', { name: T('common.cancel', {}, 'he') }).click();
  await expect(confirm).toHaveCount(0);
  expect(await sensorsOf(accessA.if_index)).toHaveLength(1);
  await expect(radio(chooser, 'portImportance.important', 'he')).toHaveAttribute('aria-checked', 'true');
  // again, and confirm
  await radio(chooser, 'portImportance.not', 'he').click();
  await page.getByRole('button', { name: T('portSensor.confirmButton', {}, 'he') }).click();
  await expect(
    page.getByRole('status').filter({
      hasText: T('portSensor.deleted', { port: accessA.name }, 'he'),
    }),
  ).toBeVisible();
  await expect(modal.getByRole('button', { name: T('ports.startMonitoring', {}, 'he') })).toBeVisible();
  expect(await sensorsOf(accessA.if_index)).toEqual([]);
  expect((await raw(api, 'GET', `/api/sensors/${s.id}`)).status).toBe(404);
  const audit = await raw(api, 'GET', `/api/audit?action=sensor.delete&page_size=20`);
  if (audit.status === 200) expect(audit.text).toContain('port_mark_removed');
  await page.context().close();
});

test('back to automatic: kept when the criteria make the port important; deleted (with confirmation) otherwise', async ({
  page,
}) => {
  await loginViaApi(page, undefined, '/');
  // criteria port: mark (creates), back to automatic -> no dialog, the sensor stays
  let c = await card(page, crit.if_index);
  await radio(c.chooser, 'portImportance.important').click();
  await expect(
    page.getByRole('status').filter({ hasText: T('portSensor.created', { port: crit.name }) }),
  ).toBeVisible();
  const [kept] = await sensorsOf(crit.if_index);
  await radio(c.chooser, 'portImportance.auto').click();
  await expect(radio(c.chooser, 'portImportance.auto')).toHaveAttribute('aria-checked', 'true');
  await expect(page.getByTestId('port-sensor-confirm')).toHaveCount(0);
  expect((await sensorsOf(crit.if_index)).map((s) => s.id)).toEqual([kept.id]);
  // accessB (marked, not important by the criteria): back to automatic deletes after the confirmation
  c = await card(page, accessB.if_index);
  await radio(c.chooser, 'portImportance.auto').click();
  await expect(page.getByTestId('port-sensor-confirm')).toContainText(T('portSensor.confirmAuto'));
  await shot(page, '115-auto-confirm-en');
  await page.getByRole('button', { name: T('portSensor.confirmButton') }).click();
  await expect(radio(c.chooser, 'portImportance.auto')).toHaveAttribute('aria-checked', 'true');
  expect(await sensorsOf(accessB.if_index)).toEqual([]);
});

test('switch OFF (Settings) -> marking behaves as in 1.8.0; the switch in Hebrew at 390 px', async ({
  page,
  browser,
}) => {
  const he = await phone(browser, 'he');
  await he.goto('/settings');
  const box = he.getByTestId('important-auto-sensor');
  await box.scrollIntoViewIfNeeded();
  await expect(box.getByRole('checkbox')).toBeChecked();
  await expect(box).toContainText(T('importantPorts.autoSensor', {}, 'he'));
  await noHorizontalScroll(he);
  await shot(he, '115-settings-switch-he-390');
  await he.context().close();
  await api.patch('/api/auth/me', { language: 'en' });

  await loginViaApi(page, undefined, '/settings');
  const imp = page.getByTestId('important-ports-settings');
  await imp.getByTestId('important-auto-sensor').getByRole('checkbox').uncheck();
  await imp.getByRole('button', { name: T('common.save') }).click();
  await expect.poll(async () => (await api.get('/api/settings')).important_port_auto_sensor).toBe(false);
  const { chooser } = await card(page, accessA.if_index);
  await radio(chooser, 'portImportance.important').click();
  await expect(page.getByRole('status').filter({ hasText: T('portImportance.saved') })).toBeVisible();
  expect(await sensorsOf(accessA.if_index)).toEqual([]);
  // with a sensor (made by hand), un-marking asks nothing and deletes nothing
  const own = await api.post('/api/sensors', {
    device_id: sw.id,
    type: 'snmp_interface',
    name: 'qa115 manual',
    interval_s: 60,
    config: { if_index: accessA.if_index, if_name: accessA.name },
  });
  await radio(chooser, 'portImportance.not').click();
  await expect(radio(chooser, 'portImportance.not')).toHaveAttribute('aria-checked', 'true');
  await expect(page.getByTestId('port-sensor-confirm')).toHaveCount(0);
  expect((await sensorsOf(accessA.if_index)).map((s) => s.id)).toEqual([own.id]);
  // restore
  await api.put('/api/settings', { important_port_auto_sensor: true });
  await api.put(`/api/devices/${sw.id}/ports/${accessA.if_index}/importance`, {
    important: null,
  });
});
