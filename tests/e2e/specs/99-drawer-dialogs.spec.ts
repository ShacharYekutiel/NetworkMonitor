// [1.6.0 acceptance round] 99 — owner finding: at 591 px in Hebrew, "החלת תבנית…" from the right-click
// menu of a device in the ☰ sheet's tree opened the dialog UNDER the sheet (aside z 51 at x 0–320 over
// the dialog at x 24–567), hiding part of it, port options included. Now every dialog stacks above the
// sheet, and a dialog opened from the sheet's tree closes the sheet. Checked by hit-testing: every
// point of the dialog belongs to the dialog (nothing lies over it). Actions without a dialog (Pause)
// keep the sheet open.
import { expect, test, type Page } from '@playwright/test';
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { Api, apiAs, defaultGroupId, loginViaApi, SCREENSHOT_DIR, treeDevice, uid } from '../lib/helpers';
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
  await page.evaluate(() => localStorage.setItem('netmon.menu.pinned', '0'));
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
