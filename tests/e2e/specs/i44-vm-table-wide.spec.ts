// [infra-S1] Owner test round (release-infra f4763057): VM list with many columns shown, the table's columns
// overlapped the "Promote to device" button; the owner had to hide columns to click it. This spec shows EVERY
// column (through the Columns menu, as the owner does) on a generated vcsim model (20 VMs) and checks, at 1280 px
// and 390 px, in he (RTL) and en (LTR):
// - the page never scrolls sideways (document.scrollingElement.scrollWidth <= clientWidth);
// - 1280: the table scrolls inside its own container, which is wider than it (scrollWidth > clientWidth) and
//   starts at the inline-start edge (he: the right edge); at the start, in the middle and at the far end of the
//   horizontal scroll, every row's Promote button is visible and is the element hit at its own centre, and the
//   Columns button above the table is too;
// - selecting a VM shows the bulk bar, whose Promote is reachable, and a real mouse click on a row's Promote
//   opens the promotion dialog (closed again without promoting);
// - 390: the cards' Promote buttons are reachable and open the dialog the same way.
// The account language, the view preferences and the feature are restored afterwards; the vCenter is removed.
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { expect, test, type Browser, type Locator, type Page } from '@playwright/test';
import { ADMIN, Api, BASE_URL, SCREENSHOT_DIR, apiAs, defaultGroupId, loginViaApi, setPrefs } from '../lib/helpers';
import { publicFeatures, restoreAccount, saveAccount, setFeatures, setLook, tr, type AccountState } from '../lib/dash';
import { VCSIM_SKIP, startVcsim, vcenterDevice, vcsimAvailable, type Vcsim } from '../lib/vcsim';

test.use({ deviceScaleFactor: 1 });

const SHOTS = process.env.WIDE_TABLE_SHOTS ?? join(SCREENSHOT_DIR, 'vm-table-wide');
type Lang = 'en' | 'he';
const VMS = 20;

let admin: Api;
let was: boolean | undefined;
let state: AccountState | null = null;
let sim: Vcsim | null = null;
let binding = 0;

test.beforeAll(async () => {
  test.skip(!vcsimAvailable(), VCSIM_SKIP);
  test.setTimeout(300_000);
  admin = await apiAs();
  const f = await publicFeatures(admin);
  test.skip(!('infra_virtualization' in f), 'the backend does not register infra_virtualization');
  was = !!f.infra_virtualization;
  await setFeatures(admin, { infra_virtualization: true });
  for (const s of (await admin.get('/api/infra/vsphere')).items)
    await admin.call('DELETE', `/api/bindings/${s.binding_id}?sensors=delete&devices=delete`, undefined, [204, 404]);
  // 2 clusters x 2 hosts + 2 standalone hosts; 4 resource pools x 5 VMs = 20 VMs
  sim = await startVcsim({
    version: 'default',
    shim: 'read_only',
    about: '8.0.3',
    args: ['-cluster', '2', '-host', '2', '-standalone-host', '2', '-vm', '5'],
  });
  const vc = await vcenterDevice(admin, sim, await defaultGroupId(admin), 'qa-i44-vc');
  binding = (await admin.post(`/api/devices/${vc.id}/bindings`, { template_id: 'vmware_vcenter', dry_run: false })).id;
  await expect
    .poll(async () => (await admin.get(`/api/infra/objects?type=vm&binding_id=${binding}&limit=25`)).total, {
      timeout: 120_000,
      intervals: [2000],
      message: 'the VMs of the vCenter',
    })
    .toBe(VMS);
  mkdirSync(SHOTS, { recursive: true });
});

test.afterAll(async ({ browser }) => {
  if (binding) await admin.call('DELETE', `/api/bindings/${binding}?sensors=delete&devices=delete`, undefined, [204, 404]).catch(() => undefined);
  if (was !== undefined) await setFeatures(admin, { infra_virtualization: was }).catch(() => undefined);
  if (state) {
    const ctx = await browser.newContext({ baseURL: BASE_URL });
    const p = await ctx.newPage();
    await loginViaApi(p, ADMIN, '/', { keepPrefs: true });
    await restoreAccount(p, state);
    await ctx.close();
  }
  sim?.stop();
});

async function open(browser: Browser, lang: Lang, width: number): Promise<{ page: Page; errors: string[] }> {
  const ctx = await browser.newContext({
    baseURL: BASE_URL,
    viewport: { width, height: width > 640 ? 900 : 844 },
    deviceScaleFactor: 1,
  });
  const page = await ctx.newPage();
  const errors: string[] = [];
  page.on('pageerror', (e) => errors.push(e.message));
  await loginViaApi(page, ADMIN, '/', { keepPrefs: true });
  if (!state) state = await saveAccount(page);
  await setPrefs(page, { 'infra.vms.view': null, 'table.infra-vms': null });
  await setLook(page, lang, 'light');
  await page.goto('/infra/vms');
  await expect(page.getByTestId('vm-list-page')).toBeVisible();
  await expect(page.locator('html')).toHaveAttribute('dir', lang === 'he' ? 'rtl' : 'ltr');
  return { page, errors };
}

/** The element at the centre of `el` is `el` (or inside it), and `el` lies inside the viewport. */
async function hittable(page: Page, el: Locator, what: string): Promise<void> {
  const b = await el.boundingBox();
  expect(b, `${what}: has a box`).not.toBeNull();
  const vp = page.viewportSize()!;
  expect(b!.x >= -0.5 && b!.y >= -0.5 && b!.x + b!.width <= vp.width + 0.5 && b!.y + b!.height <= vp.height + 0.5, `${what}: inside the viewport ${JSON.stringify(b)}`).toBe(true);
  const handle = await el.elementHandle();
  const hit = await page.evaluate(
    ([node, x, y]) => {
      const h = document.elementFromPoint(x as number, y as number);
      const td = h?.closest('td');
      return {
        ok: !!h && (node as Element).contains(h),
        at: h ? `${h.tagName}.${String(h.className).slice(0, 60)} in td[data-col=${td?.getAttribute('data-col') ?? '?'}]` : 'nothing',
      };
    },
    [handle, b!.x + b!.width / 2, b!.y + b!.height / 2] as const,
  );
  expect(hit.ok, `${what}: the element at its centre is itself, not ${hit.at}`).toBe(true);
}

async function noPageScroll(page: Page, what: string): Promise<void> {
  const m = await page.evaluate(() => {
    const se = document.scrollingElement!;
    return { sw: se.scrollWidth, cw: se.clientWidth };
  });
  expect(m.sw, `${what}: no sideways page scroll (scrollWidth ${m.sw} / clientWidth ${m.cw})`).toBeLessThanOrEqual(m.cw);
}

/**
 * The pinned actions column (the last cell of every row and the header) paints an opaque background, so the
 * columns that scroll under it never show through its Promote button. A hit test cannot see this: the button
 * is on top and still gets the click, but the owner sees the cells' text written over it (the selected row's
 * background was the translucent --chip).
 */
async function pinnedOpaque(page: Page, what: string): Promise<void> {
  const bad = await page.getByTestId('vm-table').evaluate((t) => {
    const out: string[] = [];
    const cells = [...t.querySelectorAll('thead tr > th:last-child, tbody tr[data-testid="vm-row"] > td:last-child')];
    for (const c of cells) {
      const bg = getComputedStyle(c).backgroundColor;
      const m = /rgba?\(([^)]+)\)/.exec(bg);
      const alpha = m ? Number(m[1].split(/[ ,/]+/).filter(Boolean)[3] ?? 1) : 0;
      if (getComputedStyle(c).position !== 'sticky' || alpha < 1) {
        const row = c.closest('tr')?.getAttribute('data-id') ?? 'head';
        out.push(`${row}: ${getComputedStyle(c).position} ${bg}`);
      }
    }
    return out;
  });
  expect(bad, `${what}: pinned actions cells that are not sticky and opaque`).toEqual([]);
}

/** Shows every column through the Columns menu (as the owner does). */
async function showAllColumns(page: Page, lang: Lang): Promise<void> {
  const btn = page.getByRole('button', { name: tr('tableCols.columns', {}, lang), exact: true });
  await btn.click();
  const rows = page.getByTestId('columns-menu-row');
  await expect(rows.first()).toBeVisible();
  for (const box of await rows.locator('input[type=checkbox]').all()) {
    if (!(await box.isChecked())) {
      await box.scrollIntoViewIfNeeded();
      await box.check();
    }
  }
  await page.keyboard.press('Escape');
  for (const col of ['source', 'folder', 'tags', 'first_seen', 'deleted_at', 'tools', 'datastores'])
    await expect(page.locator(`td[data-col="${col}"]`).first()).toBeAttached();
}

async function openAndCloseDialog(page: Page, promote: Locator, what: string): Promise<void> {
  const b = (await promote.boundingBox())!;
  await page.mouse.click(b.x + b.width / 2, b.y + b.height / 2);
  const dlg = page.getByRole('dialog');
  await expect(dlg, `${what}: the promotion dialog`).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(dlg).toHaveCount(0);
}

for (const lang of ['he', 'en'] as const) {
  test(`all columns at 1280: the table scrolls inside its card, Promote stays reachable — ${lang}`, async ({ browser }) => {
    test.setTimeout(180_000);
    const { page, errors } = await open(browser, lang, 1280);
    await expect(page.getByTestId('vm-row').first()).toBeVisible();
    await showAllColumns(page, lang);
    const scroller = page.getByTestId('vm-table-scroll');
    const m = await scroller.evaluate((el) => ({ sw: el.scrollWidth, cw: el.clientWidth, sl: el.scrollLeft, ox: getComputedStyle(el).overflowX }));
    expect(m.sw, 'the table is wider than its container').toBeGreaterThan(m.cw);
    expect(['auto', 'scroll']).toContain(m.ox);
    expect(m.sl, 'starts at the inline-start edge').toBe(0);
    // the start edge: the name column sits at the inline-start side of the container (he: the right side)
    const sb = (await scroller.boundingBox())!;
    const nb = (await page.getByTestId('vm-row').first().getByTestId('vm-name').boundingBox())!;
    if (lang === 'he') expect(nb.x + nb.width).toBeGreaterThan(sb.x + sb.width / 2);
    else expect(nb.x).toBeLessThan(sb.x + sb.width / 2);
    await noPageScroll(page, 'all columns');
    await hittable(page, page.getByRole('button', { name: tr('tableCols.columns', {}, lang), exact: true }), 'Columns button');

    const dir = lang === 'he' ? -1 : 1;
    for (const [where, frac] of [['start', 0], ['middle', 0.5], ['end', 1]] as const) {
      await scroller.evaluate((el, x) => el.scrollTo({ left: x, top: 0 }), dir * frac * (m.sw - m.cw));
      await page.waitForTimeout(100);
      await page.screenshot({ path: join(SHOTS, `table-${lang}-1280-${where}.png`) });
      const buttons = page.getByTestId('vm-row').getByTestId('vm-promote');
      const n = await buttons.count();
      expect(n).toBeGreaterThan(0);
      for (let i = 0; i < n; i++) {
        const btn = buttons.nth(i);
        const bb = (await btn.boundingBox())!;
        if (bb.y + bb.height > sb.y + sb.height) break; // below the table's visible window
        await expect(btn).toBeVisible();
        await hittable(page, btn, `Promote ${i + 1} (${where})`);
      }
      await noPageScroll(page, `scrolled to the ${where}`);
      await pinnedOpaque(page, `scrolled to the ${where}`);
    }

    // select a VM: the bulk bar and its Promote; then a row's Promote opens the dialog
    await scroller.evaluate((el) => el.scrollTo({ left: 0, top: 0 }));
    const row = page.getByTestId('vm-row').filter({ has: page.getByTestId('vm-promote') }).first();
    await row.getByTestId('vm-select').check();
    await expect(page.getByTestId('vm-bulk')).toBeVisible();
    await hittable(page, page.getByTestId('vm-bulk-promote'), 'bulk Promote');
    await pinnedOpaque(page, 'a row selected');
    await row.hover();
    await pinnedOpaque(page, 'a selected row hovered');
    await page.mouse.move(0, 0);
    await page.screenshot({ path: join(SHOTS, `table-${lang}-1280-selected.png`) });
    await hittable(page, row.getByTestId('vm-promote'), 'selected row Promote');
    await openAndCloseDialog(page, row.getByTestId('vm-promote'), 'row Promote');
    await openAndCloseDialog(page, page.getByTestId('vm-bulk-promote'), 'bulk Promote');
    await noPageScroll(page, 'after the dialog');
    expect(errors).toEqual([]);
    await page.context().close();
  });

  test(`phone 390: cards, Promote reachable, no sideways page scroll — ${lang}`, async ({ browser }) => {
    test.setTimeout(120_000);
    const { page, errors } = await open(browser, lang, 390);
    await expect(page.getByTestId('vm-card').first()).toBeVisible();
    await noPageScroll(page, 'phone');
    const cards = page.getByTestId('vm-cards');
    const cb = (await cards.boundingBox())!;
    const buttons = page.getByTestId('vm-card').getByTestId('vm-promote');
    const n = await buttons.count();
    expect(n).toBeGreaterThan(0);
    for (let i = 0; i < n; i++) {
      const bb = (await buttons.nth(i).boundingBox())!;
      if (bb.y + bb.height > Math.min(cb.y + cb.height, 844)) break;
      await hittable(page, buttons.nth(i), `card Promote ${i + 1}`);
    }
    await page.screenshot({ path: join(SHOTS, `cards-${lang}-390.png`) });
    const card = page.getByTestId('vm-card').filter({ has: page.getByTestId('vm-promote') }).first();
    await card.getByTestId('vm-select').check();
    await expect(page.getByTestId('vm-bulk')).toBeVisible();
    await hittable(page, page.getByTestId('vm-bulk-promote'), 'bulk Promote');
    await noPageScroll(page, 'phone, selected');
    await openAndCloseDialog(page, card.getByTestId('vm-promote'), 'card Promote');
    expect(errors).toEqual([]);
    await page.context().close();
  });
}
