// [grouping] 1.8.0 acceptance tests 39-40 (docs/alert-grouping.md § "Permissions, languages"): the viewer sees
// incidents, members, pending indicators and the new events but no acknowledge / unacknowledge, no settings, no
// override form, and the API refuses every admin action (403); Hebrew: the Telegram text in he, the new pages in
// he at 390 px without horizontal scroll; a language switch on the new pages leaves no stale text; dark theme on
// the incident list and detail at 390 px.
import { expect, test, type Browser, type Page } from '@playwright/test';
import { join } from 'node:path';
import { BASE_URL, VIEWER, apiAs, defaultGroupId, loginViaApi, type Api } from '../lib/helpers';
import { ensureViewer, raw } from '../lib/lab';
import { T } from '../lib/lab2b2';
import {
  IP, PORT, breakPort, checkNow, haveIptables, horizontalOverflowOf, hooksFor, incidentHooks, kill, shotDir, sleep, suiteDevice, suiteRule,
  suiteSetup, suiteTeardown, tgFor, tgText, waitStatuses, type LabDevice, type Suite,
} from '../lib/labGrouping';

test.skip(!haveIptables(), 'iptables (root) needed for the killable lab target');

let api: Api;
let s: Suite;
let A: LabDevice; // grouped, notified incident
let B: LabDevice; // HTTP held for a 600 s rule delay
let incId = 0;
let langBefore = 'en';
let baseBefore: string | null = null;

test.beforeAll(async () => {
  test.setTimeout(180_000);
  api = await apiAs();
  s = await suiteSetup(api, 'grp107', await defaultGroupId(api));
  await ensureViewer(api);
  const st = await api.get('/api/settings');
  langBefore = st.default_language ?? 'en';
  baseBefore = st.public_base_url ?? null;
  await api.put('/api/settings', { default_language: 'he', public_base_url: BASE_URL });
  A = await suiteDevice(s, { ip: IP.sw, grouping: { window_s: 10 }, name: `lab-sw-he-${Date.now().toString(36)}` });
  B = await suiteDevice(s, { ip: IP.two, sensors: ['ping', 'http', 'tcp'], grouping: { window_s: 10 }, name: `lab-pend-${Date.now().toString(36)}` });
  await suiteRule(s, {}, [s.hookId, s.tg]);
  s.rules.push(await api.post('/api/alert-rules', { name: `qa107-delay-${Date.now().toString(36)}`, sensor_id: B.s.http.id, on_statuses: ['down', 'up'], delay_s: 600, enabled: true, channel_ids: [s.hookId] }));
  await kill(s, A);
  await waitStatuses(api, A.ids, 'down');
  await expect.poll(async () => incidentHooks(await hooksFor(s.hook, A.device.id)).length, { timeout: 40_000 }).toBe(1);
  incId = incidentHooks(await hooksFor(s.hook, A.device.id))[0].body.incident.id;
  breakPort(B.ip, PORT.http);
  await checkNow(api, [B.s.http.id]);
  await waitStatuses(api, [B.s.http.id], 'down');
  await expect.poll(async () => (await api.get(`/api/sensors/${B.s.http.id}`)).pending_notification?.reason ?? null, { timeout: 30_000 }).toBe('rule_delay');
});
test.afterAll(async () => {
  await raw(api, 'PUT', '/api/settings', { default_language: langBefore, public_base_url: baseBefore });
  await raw(api, 'PATCH', '/api/auth/me', { language: 'en' });
  await suiteTeardown(s);
});

async function ctxPage(browser: Browser, o: { lang: 'en' | 'he'; width?: number; dark?: boolean; user?: typeof VIEWER }): Promise<Page> {
  const ctx = await browser.newContext({
    baseURL: BASE_URL, viewport: { width: o.width ?? 1440, height: o.width ? 844 : 900 }, deviceScaleFactor: 2,
    colorScheme: o.dark ? 'dark' : 'light', locale: o.lang === 'he' ? 'he-IL' : 'en-US', timezoneId: 'UTC',
  });
  const page = await ctx.newPage();
  await page.addInitScript((sch) => localStorage.setItem('netmon.theme', sch), o.dark ? 'dark' : 'light');
  await loginViaApi(page, o.user, '/');
  const r = await page.request.patch('/api/auth/me', { data: { language: o.lang } });
  expect(r.status(), await r.text()).toBe(200);
  return page;
}
async function noHScroll(page: Page, what: string) {
  await page.waitForTimeout(400);
  const o = await horizontalOverflowOf(page);
  expect(o.scrollWidth, `${what}: horizontal scroll (${o.scrollWidth} > ${o.clientWidth}) ${o.offenders.join(', ')}`).toBeLessThanOrEqual(o.clientWidth);
}
const shot = (page: Page, name: string) => page.screenshot({ path: join(shotDir(), `107-${name}.png`) });

test('39 viewer: sees incidents, members, pending lines, new events; no acknowledge; settings / forms closed; API 403', async ({ browser }) => {
  const page = await ctxPage(browser, { lang: 'en', user: VIEWER });
  await page.goto('/device-incidents');
  await expect(page.getByTestId('incident-link').filter({ hasText: `#${incId}` })).toBeVisible();
  await page.goto(`/device-incidents/${incId}`);
  await expect(page.getByTestId('device-incident')).toHaveAttribute('data-state', 'notified');
  await expect(page.getByTestId('member-role')).toHaveCount(4);
  await expect(page.getByTestId('incident-ack')).toHaveCount(0);
  await expect(page.getByTestId('incident-unack')).toHaveCount(0);
  await page.goto(`/devices/${A.device.id}`);
  await expect(page.getByTestId('device-incident-banner')).toContainText(`Device incident #${incId}`);
  await expect(page.getByTestId('grouping-card')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Edit', exact: true })).toHaveCount(0);
  await page.goto(`/devices/${B.device.id}`);
  await expect(page.getByTestId('pending-notification').first()).toContainText('Notification held (rule delay) — will be sent in');
  await page.goto(`/sensors/${B.s.http.id}`);
  await expect(page.getByTestId('pending-notifications')).toBeVisible();
  await page.goto(`/events?device_id=${A.device.id}&noise=include`);
  await expect(page.getByTestId('grouping-kind-tag').first()).toBeVisible();
  await page.goto('/notifications?tab=grouping');
  await expect(page.getByTestId('alert-grouping-settings')).toHaveCount(0);
  await shot(page, 'viewer-settings');
  const v = await apiAs(VIEWER);
  expect((await v.get(`/api/device-incidents/${incId}`)).members).toHaveLength(4);
  expect((await v.get(`/api/sensors/${B.s.http.id}`)).pending_notification).toMatchObject({ reason: 'rule_delay' });
  expect((await v.get(`/api/events?device_id=${A.device.id}&kind=alert_grouped&noise=include`)).items.length).toBeGreaterThan(0);
  const denied: [string, string, unknown?][] = [
    ['POST', `/api/device-incidents/${incId}/acknowledge`, { comment: 'viewer' }],
    ['DELETE', `/api/device-incidents/${incId}/acknowledge`],
    ['PUT', '/api/settings', { alert_grouping_enabled: false }],
    ['PATCH', `/api/devices/${A.device.id}`, { alert_grouping: { grouping: 'off' } }],
    ['PATCH', `/api/groups/${s.gid}`, { alert_grouping: { window_s: 5 } }],
    ['PATCH', `/api/alert-rules/${s.rules[0].id}`, { grouping_mode: 'immediate' }],
  ];
  for (const [m, p, b] of denied) {
    const r = await raw(v, m, p, b);
    expect.soft(r.status, `${m} ${p} as viewer: ${r.text.slice(0, 200)}`).toBe(403);
  }
  expect((await api.get(`/api/device-incidents/${incId}`)).acknowledgement).toBeNull();
  await page.context().close();
});

test('40a Hebrew Telegram: default_language he -> "[NetworkMonitor] ההתקן כנראה מושבת: … (4 חיישנים)"', async () => {
  await expect.poll(async () => (await tgFor(A.name)).length, { timeout: 15_000 }).toBeGreaterThanOrEqual(1);
  const t = tgText((await tgFor(A.name))[0]);
  expect(t.startsWith(`[NetworkMonitor] ההתקן כנראה מושבת: ${A.name} (4 חיישנים)`), t).toBe(true);
  expect(t).toContain('4 חיישנים של ההתקן בתקלה:');
  expect(t).toMatch(/• Ping — תקלה — /);
  expect(t).toContain(`התקן: ${A.name} (${A.ip})`);
  expect(t).toContain('קבוצה: ');
  expect(t).toContain('בעיה מאז: ');
  expect(t).toContain('כללים: ');
  expect(t).toContain('פתיחה ב-NetworkMonitor');
});

test('40b he at 390 px: incidents list, detail, settings card, override control, pending line — no horizontal scroll', async ({ browser }) => {
  test.setTimeout(120_000);
  const page = await ctxPage(browser, { lang: 'he', width: 390 });
  await page.goto('/device-incidents');
  await expect(page.locator('html')).toHaveAttribute('dir', 'rtl');
  await expect(page.getByRole('heading', { name: 'אירועי התקן' }).or(page.getByText(T('di.title', {}, 'he')).first()).first()).toBeVisible();
  await expect(page.getByTestId('incident-link').filter({ hasText: `#${incId}` })).toBeVisible();
  await noHScroll(page, 'incidents list he 390');
  await shot(page, 'list-he-390');
  await page.goto(`/device-incidents/${incId}`);
  await expect(page.getByTestId('member-role').first()).toHaveText(T('di.role.grouped', {}, 'he'));
  await expect(page.getByTestId('incident-state').first()).toHaveText(T('di.state.notified', {}, 'he'));
  await noHScroll(page, 'incident detail he 390');
  await shot(page, 'detail-he-390');
  await page.goto('/notifications?tab=grouping');
  const card = page.getByTestId('alert-grouping-settings');
  await expect(card).toContainText('קיבוץ התראות לפי התקן');
  await expect(card).toContainText('חלון איסוף (שניות, 0 = ללא המתנה)');
  await expect(card.getByTestId('alert-grouping-upgrade-notice')).toContainText(
    'החל מגרסה 1.8.0 התראות מקובצות לפי התקן כברירת מחדל: ההודעה הראשונה על התקן עם 3 חיישנים או יותר נשלחת 30 שניות לאחר השהיית הכלל.',
  );
  await noHScroll(page, 'settings card he 390');
  await shot(page, 'settings-he-390');
  await page.goto(`/devices/${B.device.id}`);
  const line = page.getByTestId('pending-notification').first();
  await expect(line).toContainText(/^ההודעה מושהית \(השהיית הכלל\) — תישלח בעוד /);
  await expect(line).toContainText('(כולל חלון איסוף של 10 שניות)');
  await noHScroll(page, 'device page pending line he 390');
  await shot(page, 'pending-he-390');
  await page.getByRole('button', { name: T('common.edit', {}, 'he'), exact: true }).first().click();
  const ov = page.getByRole('dialog').getByTestId('grouping-override');
  await expect(ov).toBeVisible();
  await ov.scrollIntoViewIfNeeded();
  await expect(ov).toContainText('בירושה מההגדרות (3)'); // "inherited from Settings (3)"
  await expect(ov).toContainText('הוגדר כאן (10 שניות)'); // the device's own window
  await noHScroll(page, 'override control he 390');
  await shot(page, 'override-he-390');
  await page.context().close();
});

test('40c language switch on the new pages leaves no stale text (incident detail, pending line, settings card)', async ({ browser }) => {
  const page = await ctxPage(browser, { lang: 'en' });
  const switchTo = async (label: 'English' | 'עברית') => {
    await page.getByRole('button', { name: /^(Language|שפה): / }).first().click();
    await page.getByRole('option', { name: label }).click();
    await expect(page.locator('html')).toHaveAttribute('dir', label === 'English' ? 'ltr' : 'rtl');
  };
  const enWords = (scope: string) => [
    T('di.role.grouped'), T('di.state.notified'), T('di.kind.probably_down'), T('di.members'), T('di.facts.joins'),
    'Notification held', 'will be sent in', 'collection window', 'Group alerts per device', 'Collection window', scope,
  ];
  for (const [path, ready] of [
    [`/device-incidents/${incId}`, 'device-incident'],
    [`/devices/${B.device.id}`, 'pending-notification'],
    ['/notifications?tab=grouping', 'alert-grouping-settings'],
  ] as const) {
    await page.goto(path);
    await expect(page.getByTestId(ready).first()).toBeVisible();
    await switchTo('עברית');
    await expect(page.getByTestId(ready).first()).toBeVisible();
    await page.waitForTimeout(800);
    const main = await page.locator('main').innerText();
    for (const w of enWords('Device incident #')) expect.soft(main, `${path}: stale English "${w}" after switching to he`).not.toContain(w);
    await switchTo('English');
    await page.waitForTimeout(800);
    const back = await page.locator('main').innerText();
    for (const w of ['ההודעה מושהית', 'קיבוץ התראות', T('di.role.grouped', {}, 'he')]) expect.soft(back, `${path}: stale Hebrew "${w}"`).not.toContain(w);
  }
  await page.context().close();
});

test('40d dark theme at 390 px: incident list and detail (en and he), no horizontal scroll', async ({ browser }) => {
  for (const lang of ['en', 'he'] as const) {
    const page = await ctxPage(browser, { lang, width: 390, dark: true });
    for (const [path, name] of [['/device-incidents', 'list'], [`/device-incidents/${incId}`, 'detail']] as const) {
      await page.goto(path);
      await expect(page.getByTestId(name === 'list' ? 'incident-link' : 'device-incident').first()).toBeVisible();
      const bg = await page.evaluate(() => getComputedStyle(document.body).backgroundColor);
      const [r, g, b] = (bg.match(/\d+/g) ?? ['255', '255', '255']).map(Number);
      expect((0.2126 * r + 0.7152 * g + 0.0722 * b) / 255, `dark background (${bg})`).toBeLessThan(0.35);
      await noHScroll(page, `${name} dark ${lang} 390`);
      await shot(page, `${name}-dark-${lang}-390`);
    }
    await page.context().close();
  }
});

void sleep;
