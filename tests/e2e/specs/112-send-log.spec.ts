// [notif-log] 112 — the notification send log (release 1.8.0, docs/api.md § [notif-log]) on the Send log tab of
// the notifications page. One HTTP sensor (made down by pointing it at a closed port, up again by pointing it
// back), two webhook channels — one to the e2e receiver, one to a refused port whose URL carries a token — an
// enabled rule on both channels and a disabled rule on the same sensor.
// Covered: the problem → a "Sent" row (right channel / rule / device / sensor) and a "Failed" row with the error in
// plain words and no token anywhere on the page; the disabled rule → a "Not sent" row with its reason; a channel
// test → a row (live, without reload); the channel's "Log" button and last-result line; filters (outcome, text,
// channel); the four tabs in en + he; Hebrew RTL at 390 px (cards, no horizontal scroll); dark theme.
// Screenshots (deviceScaleFactor 2) go to SENDLOG_SHOT_DIR. Nothing global is changed except the account's
// preferences / language, which are restored.
import { expect, test, type Browser, type Page } from '@playwright/test';
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import {
  apiAs,
  defaultGroupId,
  expectSameDocument,
  HTTP_TARGET_URL,
  loginViaApi,
  markDocument,
  uid,
  WEBHOOK_URL,
  type Api,
} from '../lib/helpers';
import { horizontalOverflow } from '../lib/lab';
import { T } from '../lib/lab2b2';

test.describe.configure({ mode: 'serial' });

const SHOTS = process.env.SENDLOG_SHOT_DIR ?? join(__dirname, '..', 'test-results', 'screenshots', 'sendlog');
const tag = Date.now().toString(36);
const SECRET = `S3cr3tTok${tag}`;
const BAD_URL = `http://127.0.0.1:9/hook/${SECRET}?token=${SECRET}`;
const CLOSED = 'http://127.0.0.1:9/';

let api: Api;
let deviceId = 0;
let sensorId = 0;
const deviceName = `qa112-dev-${tag}`;
const sensorName = `qa112-http-${tag}`;
const ch = { ok: 0, bad: 0 };
const chName = { ok: `qa112 hook ${tag}`, bad: `qa112 broken ${tag}` };
const rule = { on: 0, off: 0 };
const ruleName = { on: `qa112 rule ${tag}`, off: `qa112 off ${tag}` };
let langBefore = 'en';

async function waitSensor(status: string) {
  await expect
    .poll(async () => (await api.get(`/api/sensors/${sensorId}`)).status, { timeout: 60_000, intervals: [1000] })
    .toBe(status);
}
async function setUrl(url: string) {
  await api.patch(`/api/sensors/${sensorId}`, { config: { url, timeout_s: 3 } });
  await api.post(`/api/sensors/${sensorId}/run`).catch(() => undefined);
}
async function logRows(q: string): Promise<any[]> {
  return (await api.get(`/api/notification-log?sensor_id=${sensorId}&page_size=200${q}`)).items;
}

async function ctxPage(
  browser: Browser,
  o: { lang?: 'en' | 'he'; width?: number; dark?: boolean; path: string },
): Promise<Page> {
  const ctx = await browser.newContext({
    viewport: { width: o.width ?? 1440, height: o.width ? 844 : 900 },
    deviceScaleFactor: 2,
    colorScheme: o.dark ? 'dark' : 'light',
    locale: o.lang === 'he' ? 'he-IL' : 'en-US',
    timezoneId: 'UTC',
  });
  const page = await ctx.newPage();
  await loginViaApi(page, undefined, '/');
  const r = await page.request.patch('/api/auth/me', { data: { language: o.lang ?? 'en' } });
  expect(r.status(), await r.text()).toBe(200);
  await page.goto(o.path);
  await expect(page.locator('html')).toHaveAttribute('dir', o.lang === 'he' ? 'rtl' : 'ltr');
  return page;
}
/** The log's entries: table rows, or cards when the container is narrower than the table. */
const logItems = (page: Page) => page.locator('[data-testid="sendlog-row"], [data-testid="sendlog-card"]');

async function shot(page: Page, name: string) {
  mkdirSync(SHOTS, { recursive: true });
  await page.waitForTimeout(700); // the details panel slides in (0.5 s)
  await page.screenshot({ path: join(SHOTS, `${name}.png`), fullPage: true });
}
/** The token of the broken channel must not be anywhere on the page (text, attributes, dialogs). */
async function noSecret(page: Page, where: string) {
  const html = await page.content();
  expect(html.includes(SECRET), `${where}: the channel token is on the page`).toBe(false);
}

test.beforeAll(async () => {
  api = await apiAs();
  langBefore = (await api.get('/api/auth/me')).user.language ?? 'en';
  const gid = await defaultGroupId(api);
  const dev = await api.post('/api/devices', { name: deviceName, host: '127.0.0.1', group_id: gid });
  deviceId = dev.id;
  const s = await api.post('/api/sensors', {
    device_id: deviceId,
    type: 'http',
    name: sensorName,
    interval_s: 10,
    config: { url: `${HTTP_TARGET_URL}/`, timeout_s: 3 },
  });
  sensorId = s.id;
  ch.ok = (await api.post('/api/notification-channels', {
    name: chName.ok, type: 'webhook', enabled: true, config: { url: `${WEBHOOK_URL}/sendlog-${tag}` },
  })).id;
  ch.bad = (await api.post('/api/notification-channels', {
    name: chName.bad, type: 'webhook', enabled: true, config: { url: BAD_URL, timeout_s: 3 },
  })).id;
  const scope = { mode: 'selected', sensor_ids: [sensorId], sensor_types: [], group_ids: [], device_ids: [] };
  rule.on = (await api.post('/api/alert-rules', {
    name: ruleName.on, scope, on_statuses: ['down', 'up'], delay_s: 0, enabled: true, channel_ids: [ch.ok, ch.bad],
  })).id;
  rule.off = (await api.post('/api/alert-rules', {
    name: ruleName.off, scope, on_statuses: ['down', 'up'], delay_s: 0, enabled: false, channel_ids: [ch.ok],
  })).id;
  await api.post(`/api/sensors/${sensorId}/run`).catch(() => undefined);
  await waitSensor('up');
});

test.afterAll(async () => {
  if (!api) return;
  for (const id of [rule.on, rule.off]) if (id) await api.del(`/api/alert-rules/${id}`).catch(() => undefined);
  for (const id of [ch.ok, ch.bad]) if (id) await api.del(`/api/notification-channels/${id}`).catch(() => undefined);
  if (deviceId) await api.del(`/api/devices/${deviceId}`).catch(() => undefined);
  await api.patch('/api/auth/me', {
    language: langBefore,
    preferences: { 'notifications.tab': null, 'notification_log.view': null, 'table.notification-log': null },
  }).catch(() => undefined);
});

test('1 the rule fires: Sent and Failed rows per channel, the disabled rule is Not sent with its reason', async ({ page }) => {
  test.setTimeout(150_000);
  await setUrl(CLOSED);
  await waitSensor('down');
  // the API rows (the engine writes skipped rows with its next pass)
  await expect
    .poll(async () => {
      const rows = await logRows('&stage=problem');
      const sent = rows.find((r) => r.outcome === 'sent' && r.channel?.id === ch.ok && r.rule?.id === rule.on);
      const failed = rows.find((r) => r.outcome === 'failed' && r.channel?.id === ch.bad);
      const skipped = rows.find((r) => r.outcome === 'skipped' && r.rule?.id === rule.off);
      return [!!sent, !!failed, skipped?.reason ?? null];
    }, { timeout: 60_000, intervals: [1000] })
    .toEqual([true, true, 'rule_disabled']);
  const failedRow = (await logRows('&outcome=failed')).find((r) => r.channel?.id === ch.bad);
  expect(failedRow.error_class).toBe('connection_refused');
  expect(JSON.stringify(failedRow)).not.toContain(SECRET);

  await loginViaApi(page, undefined, `/notifications?tab=log&log_sensor=${sensorId}`);
  const tab = page.getByRole('tab', { name: 'Send log', exact: true });
  await expect(tab).toHaveAttribute('aria-selected', 'true');
  await expect(page.getByTestId('sendlog-intro')).toHaveText(T('sendLog.intro'));
  await expect(page.getByTestId('sendlog-filter-sensor')).toContainText(sensorName);
  const rows = logItems(page);
  const sent = rows.filter({ hasText: chName.ok }).filter({ has: page.locator('[data-outcome="sent"]') }).first();
  await expect(sent).toBeVisible();
  await expect(sent.getByTestId('sendlog-outcome')).toHaveText('Sent');
  await expect(sent.getByTestId('sendlog-rule')).toHaveText(ruleName.on);
  await expect(sent.getByTestId('sendlog-device')).toHaveText(deviceName);
  await expect(sent.getByTestId('sendlog-device')).toHaveAttribute('href', `/devices/${deviceId}`);
  await expect(sent.getByTestId('sendlog-sensor')).toHaveAttribute('href', `/sensors/${sensorId}`);
  await expect(sent.getByTestId('sendlog-what')).toHaveText('Problem: Up → Down');
  await expect(sent.getByTestId('sendlog-details')).toContainText(/HTTP 2\d\d/);

  const failed = rows.filter({ has: page.locator('[data-outcome="failed"]') }).filter({ hasText: chName.bad }).first();
  await expect(failed.getByTestId('sendlog-outcome')).toHaveText('Failed');
  await expect(failed.getByTestId('sendlog-details')).toContainText(T('sendLog.errorClass.connection_refused'));

  const skipped = rows.filter({ has: page.locator('[data-outcome="skipped"]') }).filter({ hasText: ruleName.off }).first();
  await expect(skipped.getByTestId('sendlog-outcome')).toHaveText('Not sent');
  await expect(skipped.getByTestId('sendlog-details')).toHaveText(T('sendLog.reason.rule_disabled'));
  await noSecret(page, 'log table');
  await shot(page, 'log-en-light-desktop');

  // details of the failed row: attempt, retry, the readable error, still no token
  await failed.getByTestId('sendlog-open').click();
  const drawer = page.getByTestId('sendlog-drawer');
  await expect(drawer.getByTestId('sendlog-detail-errorclass').locator('dd')).toHaveText(T('sendLog.errorClass.connection_refused'));
  await expect(drawer.getByTestId('sendlog-detail-retry').locator('dd')).toHaveText('No');
  await expect(drawer.getByTestId('sendlog-detail-error').locator('dd')).not.toBeEmpty();
  await noSecret(page, 'failed row details');
  await shot(page, 'failed-row-details-en');
  await page.keyboard.press('Escape');
  await expect(drawer).toHaveCount(0);
  await skipped.getByTestId('sendlog-open').click();
  await expect(drawer.getByTestId('sendlog-detail-reason').locator('dd')).toHaveText(T('sendLog.reason.rule_disabled'));
  await shot(page, 'not-sent-row-details-en');
  await page.keyboard.press('Escape');

  // the channel list: the broken channel shows its last error in red, the other its last send
  await page.getByRole('tab', { name: 'Channels', exact: true }).click();
  await expect(page).toHaveURL(/tab=channels/);
  const badRow = page.getByTestId('channel-row').filter({ hasText: chName.bad });
  await expect(badRow.getByTestId('channel-last-failed')).toContainText('Last send failed');
  await expect(page.getByTestId('channel-row').filter({ hasText: chName.ok }).getByTestId('channel-last-sent')).toContainText('Last sent');
  // (the channel list shows each webhook's configured URL to the admin, as before 1.8.0; what comes from the
  // log, the last error and its tooltip, must not carry the token)
  const lastFailed = badRow.getByTestId('channel-last-failed');
  expect(await lastFailed.innerText()).not.toContain(SECRET);
  expect((await lastFailed.getAttribute('title')) ?? '').not.toContain(SECRET);
  // Back returns to the log tab (the tab is a history entry)
  await page.goBack();
  await expect(page.getByRole('tab', { name: 'Send log', exact: true })).toHaveAttribute('aria-selected', 'true');
});

test('2 channel Test writes a row that appears live; the channel row offers its log', async ({ page }) => {
  await loginViaApi(page, undefined, `/notifications?tab=log&log_channel=${ch.ok}`);
  await expect(logItems(page).first()).toBeVisible();
  await markDocument(page);
  const tests = logItems(page).filter({ has: page.getByTestId('sendlog-what').getByText('Test', { exact: true }) });
  const before = await tests.count();
  await api.post(`/api/notification-channels/${ch.ok}/test`);
  await expect(tests).toHaveCount(before + 1, { timeout: 20_000 });
  await expectSameDocument(page);
  await expect(tests.first().getByTestId('sendlog-outcome')).toHaveText('Sent');

  // from the Channels tab: "Log" opens the log filtered to that channel
  await page.getByRole('tab', { name: 'Channels', exact: true }).click();
  await page.getByTestId('channel-row').filter({ hasText: chName.bad }).getByTestId('channel-show-log').click();
  await expect(page).toHaveURL(new RegExp(`tab=log.*log_channel=${ch.bad}`));
  await expect(page.getByTestId('sendlog-filter-channel')).toHaveValue(String(ch.bad));
  const rows = logItems(page);
  await expect(rows.first()).toBeVisible();
  for (const name of await rows.getByTestId('sendlog-channel').allInnerTexts()) expect(name).toBe(chName.bad);
  // and from a rule
  await page.getByRole('tab', { name: 'Rules', exact: true }).click();
  await page.getByTestId('rule-row').filter({ hasText: ruleName.off }).getByTestId('rule-show-log').click();
  await expect(page).toHaveURL(new RegExp(`log_rule=${rule.off}`));
  await expect(logItems(page).first().getByTestId('sendlog-outcome')).toHaveText('Not sent');
});

test('3 filters: outcome toggles, free text, time range; empty for a filter', async ({ page }) => {
  // one channel: the outcome counts are that channel's (a sensor filter has no counts: the summary cannot apply it)
  await loginViaApi(page, undefined, `/notifications?tab=log&log_channel=${ch.bad}`);
  const rows = logItems(page);
  await expect(rows.first()).toBeVisible();
  // only "Failed": untick Sent and Not sent
  const toggles = page.getByTestId('sendlog-filter-outcome');
  await toggles.getByRole('checkbox', { name: /^Sent/ }).uncheck();
  await toggles.getByRole('checkbox', { name: /^Not sent/ }).uncheck();
  await expect(page).toHaveURL(/log_outcome=failed/);
  await expect(rows.first()).toBeVisible();
  for (const o of await rows.getByTestId('sendlog-outcome').evaluateAll((els) => els.map((e) => e.getAttribute('data-outcome')))) expect(o).toBe('failed');
  await expect(page.getByTestId('sendlog-count-failed')).toHaveText(/^\d+$/);
  await shot(page, 'filters-en');
  // free text that matches nothing → the "no rows for the filter" state
  await page.getByTestId('sendlog-filter-q').fill(`nothing-${tag}`);
  await expect(page.getByTestId('sendlog-empty-filter')).toBeVisible();
  await expect(page.getByTestId('sendlog-filter-channel')).toHaveValue(String(ch.bad));
  await page.getByTestId('sendlog-filter-rule').selectOption(String(rule.on));
  await expect(page).toHaveURL(new RegExp(`log_rule=${rule.on}`));
  // "Clear filters" clears every filter: text, outcome, channel and rule selects, range (tester round 1.8.0)
  await page.getByTestId('sendlog-clear').click();
  await expect(page.getByTestId('sendlog-filter-q')).toHaveValue('');
  await expect(page.getByTestId('sendlog-filter-channel')).toHaveValue('');
  await expect(page.getByTestId('sendlog-filter-rule')).toHaveValue('');
  await expect(page).not.toHaveURL(/log_(channel|rule|outcome|q|sensor|device|range)=/);
  await expect(page.getByTestId('sendlog-filter-outcome').getByRole('checkbox', { name: /^Sent/ })).toBeChecked();
  // time range chips
  await page.getByTestId('sendlog-filter-range').getByRole('button', { name: 'Last hour' }).click();
  await expect(page).toHaveURL(/log_range=1h/);
  await expect(rows.first()).toBeVisible();
  await page.getByTestId('sendlog-filter-range').getByRole('button', { name: 'Custom' }).click();
  await expect(page.getByTestId('sendlog-filter-from')).toBeVisible();
});

test('4 recovery, the sensor page link, the four tabs in en and he (light / dark, desktop / 390 px)', async ({ browser }) => {
  test.setTimeout(240_000);
  await setUrl(`${HTTP_TARGET_URL}/`);
  await waitSensor('up');
  await expect
    .poll(async () => (await logRows('&stage=recovery&outcome=sent')).length, { timeout: 60_000 })
    .toBeGreaterThan(0);

  // the sensor page links to its log
  const p0 = await ctxPage(browser, { path: `/sensors/${sensorId}` });
  await p0.getByTestId('send-log-link').click();
  await expect(p0).toHaveURL(new RegExp(`tab=log.*log_sensor=${sensorId}`));
  await expect(logItems(p0).first()).toBeVisible();
  await p0.goto(`/devices/${deviceId}`);
  await expect(p0.getByTestId('send-log-link')).toHaveAttribute('href', new RegExp(`log_device=${deviceId}`));
  await p0.context().close();

  for (const lang of ['en', 'he'] as const) {
    for (const t of ['channels', 'rules', 'grouping', 'log'] as const) {
      const p = await ctxPage(browser, { lang, path: `/notifications?tab=${t}${t === 'log' ? `&log_sensor=${sensorId}` : ''}` });
      await expect(p.getByRole('tab', { name: T(`notifications.tab.${t}`, {}, lang), exact: true })).toHaveAttribute('aria-selected', 'true');
      await expect(p.getByRole('heading', { level: 1, name: T('notifications.title', {}, lang) })).toBeVisible();
      if (t === 'grouping') await expect(p.getByTestId('alert-grouping-settings')).toBeVisible();
      if (t === 'log') await expect(logItems(p).first()).toBeVisible();
      if (t === 'channels') await expect(p.getByTestId('channel-row').first()).toBeVisible();
      if (t === 'rules') await expect(p.getByTestId('rule-row').first()).toBeVisible();
      if (t !== 'channels') await noSecret(p, `${lang} ${t}`);
      await shot(p, `tab-${t}-${lang}`);
      await p.context().close();
    }
  }
  // the log, dark, en + he, desktop
  for (const lang of ['en', 'he'] as const) {
    const p = await ctxPage(browser, { lang, dark: true, path: `/notifications?tab=log&log_sensor=${sensorId}` });
    await expect(logItems(p).first()).toBeVisible();
    await shot(p, `log-${lang}-dark-desktop`);
    await p.context().close();
  }
  const ph = await ctxPage(browser, { lang: 'he', path: `/notifications?tab=log&log_sensor=${sensorId}` });
  await expect(logItems(ph).first()).toBeVisible();
  await shot(ph, 'log-he-light-desktop');
  await logItems(ph).filter({ has: ph.locator('[data-outcome="failed"]') }).first().getByTestId('sendlog-open').click();
  await expect(ph.getByTestId('sendlog-detail-errorclass').locator('dd')).toHaveText(T('sendLog.errorClass.connection_refused', {}, 'he'));
  await shot(ph, 'failed-row-details-he');
  await ph.context().close();
});

test('5 Hebrew at 390 px: cards, reasons in Hebrew, no horizontal scroll (light and dark)', async ({ browser }) => {
  for (const dark of [false, true]) {
    const p = await ctxPage(browser, { lang: 'he', width: 390, dark, path: `/notifications?tab=log&log_sensor=${sensorId}` });
    const cards = p.getByTestId('sendlog-card');
    await expect(cards.first()).toBeVisible();
    await expect(p.getByTestId('sendlog-cards')).toBeVisible();
    await expect(p.getByText(T('sendLog.reason.rule_disabled', {}, 'he')).first()).toBeVisible();
    await expect(p.getByText(T('sendLog.outcome.skipped', {}, 'he')).first()).toBeVisible();
    const o = await horizontalOverflow(p);
    expect(o.scrollWidth, `he 390 ${dark ? 'dark' : 'light'}: horizontal scroll`).toBeLessThanOrEqual(o.clientWidth);
    await noSecret(p, 'he 390');
    await shot(p, `log-he-${dark ? 'dark' : 'light'}-390`);
    if (!dark) {
      await cards.filter({ hasText: T('sendLog.outcome.skipped', {}, 'he') }).first().getByTestId('sendlog-open').click();
      await expect(p.getByTestId('sendlog-detail-reason').locator('dd')).toHaveText(T('sendLog.reason.rule_disabled', {}, 'he'));
      await shot(p, 'not-sent-row-details-he-390');
    }
    await p.context().close();
  }
  for (const dark of [false, true]) {
    const p = await ctxPage(browser, { lang: 'en', width: 390, dark, path: `/notifications?tab=log&log_sensor=${sensorId}` });
    await expect(p.getByTestId('sendlog-card').first()).toBeVisible();
    const o = await horizontalOverflow(p);
    expect(o.scrollWidth, `en 390: horizontal scroll`).toBeLessThanOrEqual(o.clientWidth);
    await shot(p, `log-en-${dark ? 'dark' : 'light'}-390`);
    await p.context().close();
  }
  // the account accepts the two new preference keys (cleaned up in afterAll)
  const me = await api.patch('/api/auth/me', {
    preferences: { 'notifications.tab': 'log', 'notification_log.view': { hidden: ['rule'] } },
  });
  expect(me.user.preferences['notifications.tab']).toBe('log');
});
