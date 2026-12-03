// [1.8.1] The floating "report" button: on every app screen for every role (admin and viewer),
// a small menu with "Report a bug" / "Request a feature" (pre-filled public GitHub issue forms,
// new tab, nothing private in the URL) and "Hide this button", which is stored in the ACCOUNT
// (survives a reload and a fresh browser context); the account page switch brings it back. Not on
// the kiosk or the sign-in page. Hebrew (mirrored) and English, desktop and phone width.
// Own users (an admin and a viewer), deleted afterwards; nothing else is changed.
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { randomUUID } from 'node:crypto';
import { expect, test, type Browser, type Page } from '@playwright/test';
import { BASE_URL, apiAs, defaultGroupId, getPrefs, loginViaApi, setPrefs, type Api } from '../lib/helpers';
import { T } from '../lib/lab2b2';

test.describe.configure({ mode: 'serial' });

const SHOTS =
  process.env.REPORT_SHOTS_DIR ?? join(process.env.SCREENSHOT_DIR ?? join(__dirname, '..', 'test-results', 'screenshots'), 'report-button');
const name = (prefix: string) => `${prefix}${randomUUID().replace(/-/g, '').slice(0, 10)}`;
const ADMIN_U = { username: name('rb113a'), password: 'Report-pass-113' };
const VIEWER_U = { username: name('rb113v'), password: 'Report-pass-113' };
const ISSUES = 'https://github.com/ShacharYekutiel/NetworkMonitor/issues/new';

let admin: Api;
let rootId = 0;

type Opts = { lang?: 'en' | 'he'; width?: number; dark?: boolean; path?: string; keepPrefs?: boolean };

async function open(browser: Browser, user: typeof ADMIN_U, o: Opts = {}): Promise<Page> {
  const ctx = await browser.newContext({
    baseURL: BASE_URL,
    viewport: { width: o.width ?? 1440, height: o.width ? 844 : 900 },
    deviceScaleFactor: 2,
    colorScheme: o.dark ? 'dark' : 'light',
    locale: o.lang === 'he' ? 'he-IL' : 'en-US',
    timezoneId: 'UTC',
  });
  const page = await ctx.newPage();
  const r = await page.request.post('/api/auth/login', { data: user });
  expect(r.status(), await r.text()).toBe(200);
  const me = await page.request.patch('/api/auth/me', { data: { language: o.lang ?? 'en' } });
  expect(me.status(), await me.text()).toBe(200);
  if (!o.keepPrefs) await setPrefs(page, { theme: o.dark ? 'dark' : 'light' });
  await page.goto(o.path ?? `/groups/${rootId}`);
  await expect(page.getByTestId('menu-button')).toBeVisible();
  return page;
}

const fab = (page: Page) => page.getByTestId('report-button');

async function expectIssueLink(page: Page, kind: 'bug' | 'feature', user: string, lang: 'en' | 'he') {
  const link = page.getByTestId(`report-${kind}`);
  await expect(link).toHaveAttribute('target', '_blank');
  await expect(link).toHaveAttribute('rel', 'noopener noreferrer');
  // the version arrives with GET /api/health/details
  await expect(link).toHaveAttribute('href', /[?&]version=\d/);
  const href = (await link.getAttribute('href'))!;
  const u = new URL(href);
  expect(`${u.origin}${u.pathname}`).toBe(ISSUES);
  const q = Object.fromEntries(u.searchParams);
  expect(Object.keys(q).sort()).toEqual(['browser', 'language', 'screen', 'template', 'theme', 'version']);
  expect(q.template).toBe(kind === 'bug' ? 'bug_report.yml' : 'feature_request.yml');
  expect(q.screen).toBe('/groups/:id');
  expect(q.language).toBe(lang);
  expect(q.browser).toMatch(/^Chrome \d+ · (Linux|Windows|macOS)$/);
  // nothing private: not the server's host, not the user, not the concrete path or its id
  const text = decodeURIComponent(href);
  expect(text).not.toContain(new URL(page.url()).host);
  expect(text).not.toContain(new URL(page.url()).hostname);
  expect(text).not.toContain(user);
  expect(text).not.toContain(`/groups/${rootId}`);
  expect(text).not.toMatch(/\/\d+(\/|&|$)/);
}

test.beforeAll(async () => {
  admin = await apiAs();
  rootId = await defaultGroupId(admin);
  await admin.post('/api/users', { ...ADMIN_U, email: null, role: 'admin', language: 'en' });
  await admin.post('/api/users', { ...VIEWER_U, email: null, role: 'viewer', language: 'en' });
  mkdirSync(SHOTS, { recursive: true });
});

test.afterAll(async () => {
  for (const u of (await admin.get('/api/users?page_size=1000')).items)
    if ([ADMIN_U, VIEWER_U].some((x) => x.username === u.username)) await admin.del(`/api/users/${u.id}`);
});

test('admin and viewer see the button; the menu links are the right forms with no private data', async ({ browser }) => {
  for (const user of [ADMIN_U, VIEWER_U]) {
    const page = await open(browser, user);
    await expect(fab(page)).toBeVisible();
    await expect(fab(page)).toHaveAttribute('aria-label', T('report.button'));
    await expect(fab(page)).toHaveAttribute('aria-expanded', 'false');
    await fab(page).click();
    const menu = page.getByTestId('report-menu');
    await expect(menu).toBeVisible();
    await expect(menu.getByRole('menuitem')).toHaveText([
      new RegExp(T('report.bug')),
      new RegExp(T('report.feature')),
      new RegExp(T('report.hide')),
    ]);
    await expect(page.getByTestId('report-privacy')).toHaveText(T('report.privacy'));
    await expectIssueLink(page, 'bug', user.username, 'en');
    await expectIssueLink(page, 'feature', user.username, 'en');
    // keyboard: Escape closes and the focus is back on the button
    await page.keyboard.press('Escape');
    await expect(menu).toBeHidden();
    await expect(fab(page)).toBeFocused();
    await page.context().close();
  }
});

test('placement: bottom inline end, mirrored in Hebrew, smaller on a phone; no horizontal scroll', async ({ browser }) => {
  for (const [lang, width] of [
    ['en', 1440],
    ['he', 1440],
    ['en', 390],
    ['he', 390],
  ] as const) {
    const page = await open(browser, VIEWER_U, { lang, width: width === 390 ? 390 : undefined });
    await expect(page.locator('html')).toHaveAttribute('dir', lang === 'he' ? 'rtl' : 'ltr');
    const box = (await fab(page).boundingBox())!;
    const vw = page.viewportSize()!;
    const size = width === 390 ? 40 : 44;
    const gap = width === 390 ? 16 : 20;
    expect(Math.round(box.width)).toBe(size);
    expect(Math.round(vw.height - (box.y + box.height))).toBe(gap);
    if (lang === 'he') expect(Math.round(box.x)).toBe(gap);
    else expect(Math.round(vw.width - (box.x + box.width))).toBe(gap);
    // the menu stays inside the screen
    await fab(page).click();
    const m = (await page.getByTestId('report-menu').boundingBox())!;
    expect(m.x).toBeGreaterThanOrEqual(0);
    expect(m.x + m.width).toBeLessThanOrEqual(vw.width);
    expect(m.y).toBeGreaterThanOrEqual(0);
    if (lang === 'he') await expectIssueLink(page, 'bug', VIEWER_U.username, 'he');
    const sw = await page.evaluate(() => [document.documentElement.scrollWidth, document.documentElement.clientWidth]);
    expect(sw[0]).toBeLessThanOrEqual(sw[1]);
    await page.context().close();
  }
});

test('screenshots for the owner (he / en, light / dark, desktop / 390 px, menu open)', async ({ browser }) => {
  for (const lang of ['en', 'he'] as const)
    for (const dark of [false, true])
      for (const width of [undefined, 390]) {
        const page = await open(browser, VIEWER_U, { lang, dark, width, path: '/' });
        await expect(fab(page)).toBeVisible();
        await page.waitForTimeout(600); // the page's push transition
        await fab(page).click();
        await expect(page.getByTestId('report-menu')).toBeVisible();
        await expect(page.getByTestId('report-bug')).toHaveAttribute('href', /[?&]version=\d/);
        await page.waitForTimeout(400); // the pop-in animation
        const tag = `${lang}-${dark ? 'dark' : 'light'}-${width ? '390' : 'desktop'}`;
        await page.screenshot({ path: join(SHOTS, `report-button-${tag}.png`) });
        await page.context().close();
      }
});

test('"Hide this button" is kept in the account: a reload and a new browser keep it hidden; the account switch brings it back', async ({ browser }) => {
  const page = await open(browser, ADMIN_U);
  await fab(page).click();
  await page.getByTestId('report-hide').click();
  await expect(fab(page)).toHaveCount(0);
  await expect(page.getByText(T('report.hidden'))).toBeVisible();
  await expect.poll(async () => (await getPrefs(page))['report.button']).toBe(false);
  // nothing of it in this browser's storage
  expect(await page.evaluate(() => JSON.stringify(localStorage))).not.toContain('report');

  await page.reload();
  await expect(page.getByTestId('menu-button')).toBeVisible();
  await page.waitForTimeout(500);
  await expect(fab(page)).toHaveCount(0);

  // a fresh browser context (empty localStorage), same account
  const other = await open(browser, ADMIN_U, { keepPrefs: true });
  await other.waitForTimeout(500);
  await expect(fab(other)).toHaveCount(0);
  // the account page switch brings it back
  await other.goto('/account');
  const sw = other.getByRole('switch', { name: T('account.reportButton') });
  await expect(sw).toHaveAttribute('aria-checked', 'false');
  await sw.click();
  await expect(sw).toHaveAttribute('aria-checked', 'true');
  await expect(fab(other)).toBeVisible();
  await expect.poll(async () => (await getPrefs(other))['report.button']).toBe(true);
  await other.context().close();

  // the first browser follows the account on its next page load
  await page.reload();
  await expect(fab(page)).toBeVisible();
  // back to "nothing chosen" (the user is deleted afterwards anyway)
  await setPrefs(page, { 'report.button': null });
  await page.context().close();
});

test('not on the kiosk page and not on the sign-in page', async ({ browser }) => {
  const ctx = await browser.newContext({ baseURL: BASE_URL });
  const page = await ctx.newPage();
  await page.goto('/login');
  await expect(page.locator('input[type="password"]')).toBeVisible();
  await expect(fab(page)).toHaveCount(0);
  await page.goto('/noc');
  await page.waitForLoadState('networkidle');
  await expect(page.locator('body')).not.toBeEmpty();
  await expect(fab(page)).toHaveCount(0);
  // signed in, the kiosk is still outside the app shell
  await loginViaApi(page, ADMIN_U, `/groups/${rootId}`, { keepPrefs: true });
  await expect(fab(page)).toBeVisible();
  await page.goto('/noc');
  await page.waitForLoadState('networkidle');
  await expect(fab(page)).toHaveCount(0);
  await ctx.close();
});

// [net-next] The button must never hide a page's primary action. Every page keeps a bottom safe area
// at least as tall as the button's corner (Layout: FAB_CLEARANCE), so at the very end of the longest
// Settings tab its last Save button is clickable: the element at its centre is the button itself.
// Phone and desktop width, English (button at the right) and Hebrew (mirrored, at the left).
// Mirrors frontend/src/lib/features.ts SETTINGS_TABS.
const SETTINGS_TABS = [
  'general', 'features', 'ingest', 'siem', 'ldap', 'sso', 'connectionProfiles', 'backup', 'flows',
  'newDevices', 'reports', 'noc', 'chatAck', 'audit', 'assistant',
];

test('the Save button at the bottom of the longest Settings tab is never under the button (1280 / 390, en / he)', async ({ browser }) => {
  for (const [lang, width] of [
    ['en', 1280],
    ['he', 1280],
    ['en', 390],
    ['he', 390],
  ] as const) {
    const page = await open(browser, ADMIN_U, { lang, width, path: '/settings' });
    const save = page.getByRole('button', { name: T('common.save', {}, lang), exact: true });
    // the longest tab with a Save button at this width
    let longest = { tab: '', height: 0 };
    for (const tab of SETTINGS_TABS) {
      await page.goto(tab === 'general' ? '/settings' : `/settings?tab=${tab}`);
      await expect(page.locator('main [role="tablist"]').first()).toBeVisible();
      await page.waitForLoadState('networkidle');
      if (!(await save.count())) continue;
      const height = await page.locator('main').evaluate((m) => m.scrollHeight);
      if (height > longest.height) longest = { tab, height };
    }
    expect(longest.tab, 'a Settings tab with a Save button').not.toBe('');
    await page.goto(longest.tab === 'general' ? '/settings' : `/settings?tab=${longest.tab}`);
    await expect(save.first()).toBeVisible();
    await page.waitForLoadState('networkidle');
    // the exact bottom edge of the page: scrolled to the end
    await page.locator('main').evaluate((m) => m.scrollTo({ top: m.scrollHeight }));
    await page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
    const last = save.last();
    await expect(last).toBeInViewport();
    const hit = await last.evaluate((b) => {
      const r = b.getBoundingClientRect();
      const at = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
      return { onButton: !!at && (at === b || b.contains(at)), at: at ? `${at.tagName}[data-testid=${at.getAttribute('data-testid')}]` : 'null' };
    });
    expect(hit.onButton, `${lang} ${width}px, tab ${longest.tab}: elementFromPoint at the Save button's centre is ${hit.at}`).toBe(true);
    // and the button's whole box stays clear of the floating button
    const b = (await last.boundingBox())!;
    const f = (await fab(page).boundingBox())!;
    const overlap = b.x < f.x + f.width && f.x < b.x + b.width && b.y < f.y + f.height && f.y < b.y + b.height;
    expect(overlap, `${lang} ${width}px, tab ${longest.tab}: Save ${JSON.stringify(b)} vs report button ${JSON.stringify(f)}`).toBe(false);
    // the guarantee behind it, for any page action at the end of the content (not only this tab's Save,
    // which sits in a padded card): the page column's content ends clear of the button's top edge (before
    // the fix the column ended exactly at it, 0 px, and under it with a safe-area inset)
    const contentBottom = await page.locator('main').evaluate((m) => {
      const col = m.lastElementChild as HTMLElement;
      return col.getBoundingClientRect().bottom - parseFloat(getComputedStyle(col).paddingBottom);
    });
    expect(f.y - contentBottom, `${lang} ${width}px: page content ends ${f.y - contentBottom}px above the report button`).toBeGreaterThanOrEqual(8);
    // Playwright's own hit test (receives pointer events at the button), without clicking; a Save of an
    // unchanged form is disabled, which the hit test does not care about
    await last.hover({ trial: true, timeout: 5_000 });
    test.info().annotations.push({ type: 'longest settings tab', description: `${lang} ${width}px: ${longest.tab} (${longest.height}px)` });
    await page.context().close();
  }
});
