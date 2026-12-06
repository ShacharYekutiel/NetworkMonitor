// [1.7.0 acceptance round] 99 — owner finding: at 591 px in Hebrew, "החלת תבנית…" from the right-click
// menu of a device in the ☰ sheet's tree opened the dialog UNDER the sheet (aside z 51 at x 0–320 over
// the dialog at x 24–567), hiding part of it, port options included. Now every dialog stacks above the
// sheet, and a dialog opened from the sheet's tree closes the sheet. Checked by hit-testing: every
// point of the dialog belongs to the dialog (nothing lies over it). Actions without a dialog (Pause)
// keep the sheet open.
import { expect, test, type Page } from '@playwright/test';
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { Api, apiAs, defaultGroupId, loginViaApi, SCREENSHOT_DIR, treeDevice, uid, setPrefs } from '../lib/helpers';
import { T } from '../lib/lab2b2';

test.describe.configure({ mode: 'serial' });
test.use({ viewport: { width: 591, height: 900 }, deviceScaleFactor: 2 });

const SHOT_DIR = process.env.DRAWER_SHOT_DIR ?? join(SCREENSHOT_DIR, 'drawer-dialogs');

let admin: Api;
let dev: { id: number; name: string };

test.beforeAll(async () => {
  admin = await apiAs();
  dev = await admin.post('/api/devices', {
    group_id: await defaultGroupId(admin),
    name: uid('qa99-dev'),
    host: '127.0.0.1',
    auto_sensors: ['ping'],
  });
});

test.afterAll(async () => {
  await admin.patch('/api/auth/me', { language: 'en' }).catch(() => undefined);
  if (dev) await admin.del(`/api/devices/${dev.id}`).catch(() => undefined);
});

/** Signed in, in `lang`, the ☰ sheet (not pinned) open on the inventory tree. */
async function sheetTree(page: Page, lang: 'en' | 'he') {
  await loginViaApi(page, undefined, '/');
  await page.request.patch('/api/auth/me', { data: { language: lang } });
  await setPrefs(page, { 'menu.pinned': false }); // [prefs] in the account
  await page.reload();
  await expect(page.locator('html')).toHaveAttribute('dir', lang === 'he' ? 'rtl' : 'ltr');
  await page.getByTestId('menu-button').click();
  const sheet = page.locator('#nm-menu');
  await expect(sheet).toHaveAttribute('data-open', 'true');
  const inv = sheet.getByRole('tab').nth(1);
  if ((await inv.getAttribute('aria-selected')) !== 'true') await inv.click();
  await expect(treeDevice(page, dev.id)).toBeVisible();
  return sheet;
}

async function pick(page: Page, key: string, lang: 'en' | 'he') {
  await treeDevice(page, dev.id).click({ button: 'right' });
  const menu = page.getByRole('menu');
  await expect(menu).toBeVisible();
  await menu.getByRole('menuitem', { name: T(`treeMenu.action.${key}`, {}, lang) }).click();
}

/** Points on a grid over the dialog whose topmost element is not inside the dialog. */
async function coveredPoints(page: Page, testId?: string): Promise<string[]> {
  return page.evaluate((id) => {
    const dlg = (id ? document.querySelector(`[data-testid="${id}"]`) : document.querySelector('[role=dialog][aria-modal=true]')) as HTMLElement;
    const r = dlg.getBoundingClientRect();
    const bad: string[] = [];
    for (let i = 1; i < 10; i++)
      for (let j = 1; j < 10; j++) {
        const x = r.left + (r.width * i) / 10;
        const y = r.top + (Math.min(r.height, window.innerHeight - r.top) * j) / 10;
        const el = document.elementFromPoint(x, y);
        if (!el || !dlg.contains(el)) bad.push(`${Math.round(x)},${Math.round(y)}: ${el?.tagName}${el?.id ? '#' + el.id : ''} ${el?.closest('aside') ? '(in the menu sheet)' : ''}`);
      }
    return bad;
  }, testId);
}

async function shot(page: Page, name: string) {
  mkdirSync(SHOT_DIR, { recursive: true });
  await page.waitForTimeout(600); // the sheet slides out, the dialog pops in
  await page.screenshot({ path: join(SHOT_DIR, `${name}.png`) });
}

test('Hebrew 591 px: Apply template from the sheet tree closes the sheet; the dialog is whole', async ({ page }) => {
  const sheet = await sheetTree(page, 'he');
  await pick(page, 'applyTemplate', 'he');
  const dlg = page.getByRole('dialog');
  await expect(dlg).toBeVisible();
  await expect(dlg.getByRole('heading')).toContainText(T('templates.apply', {}, 'he'));
  await shot(page, 'he-591-apply-template');
  await expect(sheet).not.toHaveAttribute('data-open', 'true');
  expect(await coveredPoints(page)).toEqual([]);
  // the template select and the apply button are usable (not under anything)
  await expect(dlg.getByRole('combobox').first()).toBeVisible();
  await dlg.getByRole('combobox').first().click({ trial: true });
  await page.keyboard.press('Escape');
  await expect(dlg).toHaveCount(0);
});

for (const [key, testId] of [
  ['moveTo', 'move-picker'],
  ['delete', undefined],
  ['edit', undefined],
  ['maintenance', undefined],
  ['addSensor', undefined],
] as const) {
  test(`Hebrew 591 px: ${key} from the sheet tree closes the sheet; the dialog is on top`, async ({ page }) => {
    const sheet = await sheetTree(page, 'he');
    await pick(page, key, 'he');
    const dlg = testId ? page.getByTestId(testId) : page.getByRole('dialog');
    await expect(dlg).toBeVisible();
    await expect(sheet).not.toHaveAttribute('data-open', 'true');
    await page.waitForTimeout(600);
    expect(await coveredPoints(page, testId)).toEqual([]);
    await page.keyboard.press('Escape');
    await expect(page.getByRole('dialog')).toHaveCount(0);
  });
}

test('Pause from the sheet tree keeps the sheet open (no dialog)', async ({ page }) => {
  const sheet = await sheetTree(page, 'en');
  await pick(page, 'pause', 'en');
  await expect.poll(async () => (await admin.get(`/api/devices/${dev.id}`)).enabled).toBe(false);
  await expect(sheet).toHaveAttribute('data-open', 'true');
  await admin.patch(`/api/devices/${dev.id}`, { enabled: true });
});

test('a dialog opened while the sheet stays open is still above it (z order, not only closing)', async ({ page }) => {
  // Slide the sheet back in behind an open dialog (as a dialog opened by drag and drop in the sheet
  // leaves it): the dialog still stacks above it, everywhere.
  await sheetTree(page, 'he');
  await pick(page, 'delete', 'he');
  const dlg = page.getByRole('dialog');
  await expect(dlg).toBeVisible();
  await page.evaluate(() => {
    const aside = document.getElementById('nm-menu')!;
    aside.classList.remove('translate-x-[104%]', 'rtl:-translate-x-[104%]');
    aside.classList.add('translate-x-0');
  });
  await page.waitForTimeout(600);
  const z = await page.evaluate(() => {
    const d = document.querySelector('[role=dialog][aria-modal=true]')!.parentElement!;
    return { dialog: Number(getComputedStyle(d).zIndex), sheet: Number(getComputedStyle(document.getElementById('nm-menu')!).zIndex) };
  });
  expect(z.dialog).toBeGreaterThan(z.sheet);
  expect(await coveredPoints(page)).toEqual([]);
  await page.keyboard.press('Escape');
});

// [1.7.0] Keyboard focus after such a dialog: the sheet was closed first, so focus could not return to
// its (now inert) tree item and fell to <body>. Closing the sheet now hands focus to the ☰ button that
// opens it, and the dialog returns focus there. Dialogs opened elsewhere, and from a pinned menu,
// still return focus to the element they were opened from.
const focused = (page: Page) =>
  page.evaluate(() => {
    const a = document.activeElement as HTMLElement | null;
    return a && a !== document.body ? a.getAttribute('data-testid') ?? a.getAttribute('href') ?? a.tagName : 'BODY';
  });

// Where focus is and how it got there (focusin / focusout since the page loaded), for the failure
// message: the CI failure "menu-button: inactive" has not been reproduced locally.
async function focusReport(page: Page): Promise<string> {
  return page
    .evaluate(() => {
      const d = (el: Element | null) =>
        !el ? 'null' : `${el.tagName}${el.getAttribute('data-testid') ? `[data-testid=${el.getAttribute('data-testid')}]` : ''}${el.getAttribute('href') ? `[href=${el.getAttribute('href')}]` : ''}${el.closest('#nm-menu') ? ' (in the sheet)' : ''}`;
      const log = ((window as any).__qaFocusLog ?? []) as string[];
      return `activeElement ${d(document.activeElement)}, document.hasFocus() ${document.hasFocus()}, focus events:\n  ${log.slice(-40).join('\n  ')}`;
    })
    .catch((e) => `(no focus report: ${e})`);
}

for (const [key, lang, close] of [
  ['edit', 'he', 'escape'],
  ['applyTemplate', 'en', 'escape'],
  ['moveTo', 'he', 'escape'],
  ['delete', 'en', 'cancel'],
] as const) {
  test(`${lang}: closing the ${key} dialog from the sheet tree puts focus on the ☰ button`, async ({ page }) => {
    await page.addInitScript(() => {
      const log: string[] = ((window as any).__qaFocusLog = []);
      const d = (el: EventTarget | null) =>
        el instanceof Element ? `${el.tagName}${el.getAttribute('data-testid') ? `[data-testid=${el.getAttribute('data-testid')}]` : ''}${el.getAttribute('href') ? `[href=${el.getAttribute('href')}]` : ''}${el.getAttribute('role') ? `[role=${el.getAttribute('role')}]` : ''}` : String(el);
      for (const type of ['focusin', 'focusout'])
        document.addEventListener(type, (e) => log.push(`${Math.round(performance.now())} ${type} ${d(e.target)}`), true);
      for (const type of ['focus', 'blur']) window.addEventListener(type, (e) => e.target === window && log.push(`${Math.round(performance.now())} window ${type}`));
    });
    const sheet = await sheetTree(page, lang);
    await pick(page, key, lang);
    const dlg = key === 'moveTo' ? page.getByTestId('move-picker') : page.getByRole('dialog');
    await expect(dlg).toBeVisible();
    await expect(sheet).not.toHaveAttribute('data-open', 'true');
    if (close === 'cancel') await dlg.getByRole('button', { name: T('common.cancel', {}, lang), exact: true }).click();
    else await page.keyboard.press('Escape');
    await expect(page.getByRole('dialog')).toHaveCount(0);
    await expect(page.getByTestId('menu-button'))
      .toBeFocused()
      .catch(async (e) => {
        throw new Error(`${e.message}\n${await focusReport(page)}`);
      });
    // the button is visible and works from the keyboard: Enter opens the sheet again
    await expect(page.getByTestId('menu-button')).toBeVisible();
    await page.keyboard.press('Enter');
    await expect(sheet).toHaveAttribute('data-open', 'true');
  });
}

test('pinned menu: the dialog returns focus to the tree item it was opened from', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await loginViaApi(page, undefined, '/');
  await page.request.patch('/api/auth/me', { data: { language: 'he' } });
  await setPrefs(page, { 'menu.pinned': true });
  await page.reload();
  const menu = page.locator('#nm-menu');
  await expect(menu).toHaveAttribute('data-pinned', 'true');
  const inv = menu.getByRole('tab').nth(1);
  if ((await inv.getAttribute('aria-selected')) !== 'true') await inv.click();
  await expect(treeDevice(page, dev.id)).toBeVisible();
  await pick(page, 'edit', 'he');
  await expect(page.getByRole('dialog')).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(page.getByRole('dialog')).toHaveCount(0);
  await expect(treeDevice(page, dev.id)).toBeFocused();
  await setPrefs(page, { 'menu.pinned': false }); // [prefs] in the account
});

test('a dialog opened outside the sheet (home map node) returns focus to that node', async ({ page }) => {
  await loginViaApi(page, undefined, '/');
  await page.request.patch('/api/auth/me', { data: { language: 'en' } });
  await setPrefs(page, { 'menu.pinned': false }); // [prefs] in the account
  await page.reload();
  const node = page.locator('[data-testid=home-map] a[data-node][href^="/groups/"]').first();
  await expect(node).toBeVisible();
  const href = await node.getAttribute('href');
  await node.click({ button: 'right' });
  await page.getByRole('menu').getByRole('menuitem', { name: T('treeMenu.action.edit', {}, 'en') }).click();
  await expect(page.getByRole('dialog')).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(page.getByRole('dialog')).toHaveCount(0);
  expect(await focused(page)).toBe(href);
});
