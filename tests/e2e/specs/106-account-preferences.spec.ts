import { expect, test, type Browser, type Page } from '@playwright/test';
import { apiAs, defaultGroupId, getPrefs, loginViaApi, uid, type Api } from '../lib/helpers';
import { publicFeatures, setFeatures } from '../lib/lab2b3';
import { T } from '../lib/lab2b2';

// [prefs] The UI preferences follow the account (docs/api.md [prefs]): a viewer sets the
// topology options, the theme, the logs live tail and a table preference in one browser; a second,
// fresh browser context (empty localStorage) signed in as the same user shows the same; another user
// keeps the defaults.
test.describe.configure({ mode: 'serial' });

let admin: Api;
let groupId = 0;
let deviceId = 0;
let syslogWas: boolean | null = null;
const userA = { username: uid('prefs106a'), password: 'Prefs-pass-106' };
const userB = { username: uid('prefs106b'), password: 'Prefs-pass-106' };

const box = (page: Page, key: string) => page.locator('main').getByRole('checkbox', { name: T(key) });
const sensorHeads = (page: Page) =>
  page.getByTestId('sensor-table').locator('thead th').evaluateAll((ths) => ths.map((th) => th.getAttribute('data-col')));
const liveButton = (page: Page) => page.locator('main').getByRole('button', { name: T('logs.live'), exact: true });

/** A fresh browser context (empty localStorage) signed in as `user`, keeping the account's preferences. */
async function freshPage(browser: Browser, user: { username: string; password: string }, path: string) {
  const ctx = await browser.newContext({ baseURL: process.env.BASE_URL ?? 'http://localhost:8080', viewport: { width: 1440, height: 900 }, locale: 'en-US', timezoneId: 'UTC' });
  const page = await ctx.newPage();
  await loginViaApi(page, user, path, { keepPrefs: true });
  return page;
}

test.beforeAll(async () => {
  admin = await apiAs();
  // the live tail needs the syslog feature; put it back afterwards (spec 38 checks a fresh install)
  syslogWas = (await publicFeatures(admin)).syslog;
  if (!syslogWas) await setFeatures(admin, { syslog: true });
  for (const u of [userA, userB]) await admin.post('/api/users', { ...u, email: null, role: 'viewer', language: 'en' });
  const root = await defaultGroupId(admin);
  const g = await admin.post('/api/groups', { name: uid('prefs106-group'), parent_id: root });
  groupId = g.id;
  const d = await admin.post('/api/devices', { group_id: groupId, name: uid('prefs106-dev'), host: '127.0.0.1', auto_sensors: [] });
  deviceId = d.id;
  await admin.post('/api/sensors', { device_id: deviceId, type: 'ping', name: 'prefs106 ping', interval_s: 60, config: { count: 1 } });
});

test.afterAll(async () => {
  if (syslogWas === false) await setFeatures(admin, { syslog: false });
  for (const u of (await admin.get('/api/users?page_size=1000')).items)
    if (u.username === userA.username || u.username === userB.username) await admin.del(`/api/users/${u.id}`);
  await admin.del(`/api/devices/${deviceId}`).catch(() => undefined);
  await admin.del(`/api/groups/${groupId}`).catch(() => undefined);
});

test('a viewer sets the options in one browser; a fresh browser shows the same; another user is unaffected', async ({ page, browser }) => {
  // --- browser 1: user A (viewer) chooses
  await loginViaApi(page, userA, '/topology');
  expect(await getPrefs(page)).toEqual({});
  // defaults: neighbours off, stale on, traffic off
  await expect(box(page, 'topology.includeStale')).toBeChecked();
  await expect(box(page, 'topology.showNeighbors')).not.toBeChecked();
  await expect(box(page, 'topology.showTraffic')).not.toBeChecked();
  await box(page, 'topology.showNeighbors').check();
  await box(page, 'topology.includeStale').uncheck();
  await box(page, 'topology.showTraffic').check();
  await page.locator('main').getByRole('combobox').first().selectOption(String(groupId));

  // theme: dark (Account page)
  await page.goto('/account');
  await page.getByRole('tablist', { name: T('theme.label') }).getByRole('tab', { name: T('theme.dark') }).click();
  await expect(page.locator('html')).toHaveClass(/dark/);

  // logs: live tail on
  await page.goto('/logs');
  await expect(liveButton(page)).toBeVisible();
  if ((await liveButton(page).getAttribute('aria-pressed')) !== 'true') await liveButton(page).click();
  await expect(liveButton(page)).toHaveAttribute('aria-pressed', 'true');

  // a table preference: the sensor table's column order (the Columns popover)
  await page.goto(`/devices/${deviceId}?tab=sensors`);
  await expect(page.getByTestId('sensor-table')).toBeVisible();
  const before = await sensorHeads(page);
  await page.getByRole('button', { name: T('tableCols.columns') }).click();
  await page.getByTestId('sensor-columns').getByRole('button', { name: T('tableCols.moveDown', { name: T('sensors.status') }) }).click();
  await page.keyboard.press('Escape');
  const moved = await sensorHeads(page);
  expect(moved).not.toEqual(before);

  // everything reached the account
  await expect
    .poll(async () => getPrefs(page), { timeout: 10_000 })
    .toMatchObject({
      'topology.neighbors': true,
      'topology.stale': false,
      'topology.traffic': true,
      'topology.group': groupId,
      theme: 'dark',
      'logs.live': true,
      'table.sensors': expect.objectContaining({ order: expect.any(Array) }),
    });

  // --- browser 2: a fresh context, same user
  const p2 = await freshPage(browser, userA, '/topology');
  await expect(p2.locator('html')).toHaveClass(/dark/);
  await expect(box(p2, 'topology.showNeighbors')).toBeChecked();
  await expect(box(p2, 'topology.includeStale')).not.toBeChecked();
  await expect(box(p2, 'topology.showTraffic')).toBeChecked();
  await expect(p2.locator('main').getByRole('combobox').first()).toHaveValue(String(groupId));
  await p2.goto('/logs');
  await expect(liveButton(p2)).toHaveAttribute('aria-pressed', 'true');
  await p2.goto(`/devices/${deviceId}?tab=sensors`);
  await expect(p2.getByTestId('sensor-table')).toBeVisible();
  expect(await sensorHeads(p2)).toEqual(moved);
  // a change made there shows in browser 1 on its next load
  await p2.goto('/topology');
  await box(p2, 'topology.showTraffic').uncheck();
  await expect.poll(async () => (await getPrefs(p2))['topology.traffic']).toBe(false);
  await p2.context().close();

  await page.goto('/topology');
  await expect(box(page, 'topology.showTraffic')).not.toBeChecked();

  // --- another user: defaults, nothing inherited
  const p3 = await freshPage(browser, userB, '/topology');
  expect(await getPrefs(p3)).toEqual({});
  await expect(box(p3, 'topology.includeStale')).toBeChecked();
  await expect(box(p3, 'topology.showNeighbors')).not.toBeChecked();
  await expect(box(p3, 'topology.showTraffic')).not.toBeChecked();
  await expect(p3.locator('main').getByRole('combobox').first()).toHaveValue('');
  await expect(p3.locator('html')).not.toHaveClass(/dark/);
  await p3.goto('/logs');
  await expect(liveButton(p3)).toHaveAttribute('aria-pressed', 'false');
  await p3.goto(`/devices/${deviceId}?tab=sensors`);
  await expect(p3.getByTestId('sensor-table')).toBeVisible();
  expect(await sensorHeads(p3)).toEqual(before);
  await p3.context().close();
});

test('a stored group that no longer exists falls back to all groups without an error', async ({ page }) => {
  const g = await admin.post('/api/groups', { name: uid('prefs106-gone'), parent_id: await defaultGroupId(admin) });
  await loginViaApi(page, userA, '/', { prefs: { 'topology.group': g.id } });
  await admin.del(`/api/groups/${g.id}`);
  await page.goto('/topology');
  await expect(page.locator('main').getByRole('combobox').first()).toHaveValue('');
  await expect(page.locator('main').getByRole('alert')).toHaveCount(0);
  await expect.poll(async () => (await getPrefs(page))['topology.group']).toBeUndefined();
});
