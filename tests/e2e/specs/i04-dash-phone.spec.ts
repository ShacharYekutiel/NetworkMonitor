// [infra QA] i04 — dashboard editing on a phone (architecture § IT.4.1 D1-Q3, § IT.2.6 "Phone" and
// "Pointer dragging"): at 390 px the editor is one column; a touch drag on a widget's top handle moves it in
// the phone order and the bottom handle changes its phone height — written only to `definition.mobile`, the
// desktop layout untouched; the keyboard does the same (ArrowUp / ArrowDown, Shift = height); handles have a
// 44 px hit area and `touch-action: none`, nothing else blocks scrolling; he and en. Real touch events through
// the Chrome DevTools protocol. Turns `dashboards` on and restores it; deletes what it creates.
import { expect, test, type Browser, type CDPSession, type Locator, type Page } from '@playwright/test';
import { ADMIN, Api, BASE_URL, apiAs, loginViaApi } from '../lib/helpers';
import { publicFeatures, restoreAccount, saveAccount, setFeatures, setLook, type AccountState } from '../lib/dash';

test.describe.configure({ mode: 'serial' });

let admin: Api;
let dashWas = false;
let state: AccountState | null = null;
const dashes: number[] = [];
const W = (id: string, x: number, y: number) => ({ id, type: 'text', x, y, w: 6, h: 2, title: id.toUpperCase(), bind: null, options: { markdown: id } });
const DESKTOP = [W('p1', 0, 0), W('p2', 6, 0), W('p3', 0, 2)];

test.beforeAll(async () => {
  admin = await apiAs();
  dashWas = !!(await publicFeatures(admin)).dashboards;
  await setFeatures(admin, { dashboards: true });
});
test.afterAll(async ({ browser }) => {
  for (const id of dashes) await admin.call('DELETE', `/api/dashboards/${id}`, undefined, [204, 404]).catch(() => undefined);
  if (state) {
    const p = await phone(browser);
    await restoreAccount(p, state);
    await p.context().close();
  }
  await setFeatures(admin, { dashboards: dashWas });
});

async function phone(browser: Browser): Promise<Page> {
  const ctx = await browser.newContext({ baseURL: BASE_URL, viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true, deviceScaleFactor: 2 });
  const page = await ctx.newPage();
  await loginViaApi(page, ADMIN, '/', { keepPrefs: true });
  if (!state) state = await saveAccount(page);
  return page;
}
async function touchDrag(cdp: CDPSession, from: { x: number; y: number }, dy: number, steps = 12): Promise<void> {
  const pt = (y: number) => [{ x: from.x, y, id: 1 }];
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: pt(from.y) });
  for (let i = 1; i <= steps; i++) await cdp.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: pt(from.y + (dy * i) / steps) });
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
}
const frame = (page: Page, id: string): Locator => page.locator(`[data-testid=edit-frame][data-widget-id="${id}"]`);
const center = async (l: Locator) => {
  const b = (await l.boundingBox())!;
  return { x: b.x + b.width / 2, y: b.y + b.height / 2, b };
};
const stored = async (id: number) => (await admin.get(`/api/dashboards/${id}`)).definition;

for (const lang of ['en', 'he'] as const) {
  test(`touch: move a widget down the phone order and make it taller; desktop layout untouched — ${lang}`, async ({ browser }) => {
    const d = await admin.post('/api/dashboards', { name: `qa-i04 touch ${lang}`, owner: { kind: 'personal' }, definition: { schema: 1, variables: [], widgets: DESKTOP, mobile: { order: null, heights: {} } } });
    dashes.push(d.id);
    const page = await phone(browser);
    await setLook(page, lang, 'light');
    await page.goto(`/dashboards/${d.id}/edit`);
    await expect(page.getByTestId('dash-grid')).toHaveAttribute('data-layout', 'edit-phone');
    // handles: 44 x 44 hit area, touch-action none; the widget body does not block scrolling
    const handle = frame(page, 'p1').getByTestId('drag-handle');
    const hb = (await handle.boundingBox())!;
    expect(hb.width).toBeGreaterThanOrEqual(44);
    expect(hb.height).toBeGreaterThanOrEqual(44);
    expect(await handle.evaluate((e) => getComputedStyle(e).touchAction)).toBe('none');
    expect(await frame(page, 'p1').evaluate((e) => getComputedStyle(e).touchAction)).not.toBe('none');
    // reading order p1, p2, p3 -> drag p1 below p2
    const cdp = await page.context().newCDPSession(page);
    const from = await center(handle);
    const p2 = await center(frame(page, 'p2'));
    await touchDrag(cdp, from, p2.b.y + p2.b.height - from.y + 8);
    // bottom handle of p3: two rows taller
    const rz = await center(frame(page, 'p3').getByTestId('resize-handle'));
    await touchDrag(cdp, rz, 2 * 64);
    await page.getByTestId('dash-done').click();
    await expect(page.getByTestId('dash-view')).toBeVisible();
    const def = await stored(d.id);
    expect(def.mobile.order, 'phone order').toEqual(['p2', 'p1', 'p3']);
    expect(def.mobile.heights.p3, 'phone height').toBe(4);
    expect(def.widgets.map((w: any) => [w.id, w.x, w.y, w.w, w.h]), 'desktop layout untouched').toEqual(DESKTOP.map((w) => [w.id, w.x, w.y, w.w, w.h]));
    // the view follows the phone order
    const ys = await page.locator('[data-testid=dash-widget]').evaluateAll((els) => els.map((e) => [e.getAttribute('data-widget-id'), e.getBoundingClientRect().top] as [string, number]));
    expect(ys.sort((a, b) => a[1] - b[1]).map((x) => x[0])).toEqual(['p2', 'p1', 'p3']);
    await page.context().close();
  });
}

test('phone keyboard: ArrowDown / ArrowUp move in the order, Shift changes the height; widths presets hidden', async ({ browser }) => {
  const d = await admin.post('/api/dashboards', { name: 'qa-i04 keys', owner: { kind: 'personal' }, definition: { schema: 1, variables: [], widgets: DESKTOP, mobile: { order: null, heights: {} } } });
  dashes.push(d.id);
  const page = await phone(browser);
  await setLook(page, 'he', 'light');
  await page.goto(`/dashboards/${d.id}/edit`);
  const handle = frame(page, 'p3').getByTestId('drag-handle');
  await handle.focus();
  await page.keyboard.press('Space');
  await page.keyboard.press('ArrowUp');
  await page.keyboard.press('ArrowUp');
  await page.keyboard.press('Shift+ArrowDown');
  await page.keyboard.press('Space');
  await expect(handle).toBeFocused();
  await expect(page.getByTestId('dash-live')).not.toHaveText('');
  // the widget menu offers move / taller / shorter, not width presets
  await frame(page, 'p1').locator('button').filter({ hasNot: page.getByTestId('drag-handle') }).last().click();
  await expect(page.locator('[data-action=full], [data-action=half], [data-action=third], [data-action=quarter]')).toHaveCount(0);
  await page.keyboard.press('Escape');
  await page.getByTestId('dash-done').click();
  await expect(page.getByTestId('dash-view')).toBeVisible();
  const def = await stored(d.id);
  expect(def.mobile.order).toEqual(['p3', 'p1', 'p2']);
  expect(def.mobile.heights.p3).toBe(3);
  expect(def.widgets.map((w: any) => [w.x, w.y, w.w, w.h])).toEqual(DESKTOP.map((w) => [w.x, w.y, w.w, w.h]));
  await page.context().close();
});
