// [1.9] Owner decision 8: a settings form keeps the user's unsaved input when another admin saves.
// Admin A types in Settings → General; admin B (another browser) saves the same card; A's page learns
// about it live (`config.changed` entity `settings`), keeps the typed value, shows "Another admin saved
// a change to these settings." with "Load the change"; A's save sends only A's field, so B's change
// survives. Restores the settings it changes.
import { randomUUID } from 'node:crypto';
import { expect, test, type Browser, type Page } from '@playwright/test';
import { ADMIN, BASE_URL, apiAs, loginViaApi, type Api, lbl } from '../lib/helpers';
import { T } from '../lib/lab2b2';

test.describe.configure({ mode: 'serial' });

let admin: Api;
let before: { retention_days: number; default_interval_s: number };
const adminB = {
  username: `admin117${randomUUID().replace(/-/g, '').slice(0, 8)}`,
  password: 'Admin-pass-117',
};

async function openAs(
  browser: Browser,
  user: { username: string; password: string },
): Promise<Page> {
  const ctx = await browser.newContext({
    baseURL: BASE_URL,
    viewport: { width: 1440, height: 900 },
    locale: 'en-US',
    timezoneId: 'UTC',
  });
  const page = await ctx.newPage();
  await loginViaApi(page, user, '/settings');
  return page;
}

const general = (page: Page) => page.getByTestId('general-settings');
const retention = (page: Page) => general(page).getByLabel(lbl(T('settings.retentionDays')));
const interval = (page: Page) => general(page).getByLabel(lbl(T('settings.defaultInterval')));
const notice = (page: Page) => general(page).getByTestId('server-change-notice');

test.beforeAll(async () => {
  admin = await apiAs();
  const s = await admin.get('/api/settings');
  before = { retention_days: s.retention_days, default_interval_s: s.default_interval_s };
  await admin.post('/api/users', { ...adminB, email: null, role: 'admin', language: 'en' });
});

test.afterAll(async () => {
  await admin.put('/api/settings', before);
  for (const u of (await admin.get('/api/users?page_size=1000')).items)
    if (u.username === adminB.username) await admin.del(`/api/users/${u.id}`);
});

test('A keeps the typed value when B saves the same card; A saves only A’s field', async ({
  browser,
}) => {
  const a = await openAs(browser, ADMIN);
  const b = await openAs(browser, adminB);
  const newRetention = String(before.retention_days === 47 ? 48 : 47);
  const newInterval = String(before.default_interval_s === 90 ? 120 : 90);

  // A types (not saved)
  await retention(a).fill(newRetention);
  await expect(notice(a)).toHaveCount(0);

  // B saves another field of the same card
  await interval(b).fill(newInterval);
  await general(b)
    .getByRole('button', { name: T('common.save') })
    .click();
  await expect
    .poll(async () => (await admin.get('/api/settings')).default_interval_s)
    .toBe(Number(newInterval));

  // A: the notice appears, the typed value stays
  await expect(notice(a)).toBeVisible();
  await expect(notice(a)).toContainText(T('serverForm.changed'));
  await expect(notice(a).getByRole('button', { name: T('serverForm.load') })).toBeVisible();
  await expect(retention(a)).toHaveValue(newRetention);

  // A saves: only A's field is sent, B's interval survives
  const put = a.waitForRequest((r) => r.method() === 'PUT' && r.url().endsWith('/api/settings'));
  await general(a)
    .getByRole('button', { name: T('common.save') })
    .click();
  expect((await put).postDataJSON()).toEqual({ retention_days: Number(newRetention) });
  await expect(notice(a)).toHaveCount(0);
  const s = await admin.get('/api/settings');
  expect([s.retention_days, s.default_interval_s]).toEqual([
    Number(newRetention),
    Number(newInterval),
  ]);
  // after the save A's form shows the merged server copy
  await expect(interval(a)).toHaveValue(newInterval);

  // "Load the change" drops A's edits and shows B's saved value
  await retention(a).fill('400');
  await retention(b).fill('401');
  await general(b)
    .getByRole('button', { name: T('common.save') })
    .click();
  await expect(notice(a)).toBeVisible();
  await expect(retention(a)).toHaveValue('400');
  await notice(a)
    .getByRole('button', { name: T('serverForm.load') })
    .click();
  await expect(retention(a)).toHaveValue('401');
  await expect(notice(a)).toHaveCount(0);

  await a.context().close();
  await b.context().close();
});
