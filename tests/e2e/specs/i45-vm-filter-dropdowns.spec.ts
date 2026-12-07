// [infra-S1] Owner test round (release-infra f4763057): VM list (☰ > Virtual machines), the "Host" filter's menu
// did not open over the table below it. The typeahead menu of the host and cluster filters was an absolute
// child of the filter card, and every Card is `overflow: hidden` (wide tables scroll inside it), so the menu was
// cut off at the card's lower edge: the options under it could not be seen or clicked. The menu now floats over
// the page (portal into <body>, fixed, kept inside the viewport, flipped above the field when it does not fit
// below). This spec checks, on a VM list with many rows (a generated vcsim model: 32 hosts, 12 clusters, 100 VMs,
// plus a second small vCenter so the vCenter filter shows), at 1280 px and 390 px, in he (RTL) and en (LTR):
// - host and cluster: the menu is visible, every option lies inside the viewport and is the element hit at its
//   own centre (after scrolling only the menu to it: nothing clips or covers it); a real mouse click on an
//   option far down the menu (below its first screen) chooses it and the list shows exactly the server's rows;
//   Escape closes the menu and keeps the focus, ArrowDown reopens it and moves, Enter chooses, an outside click
//   closes it;
// - every other filter of the page (vCenter, abnormal condition, device, state: native selects whose menu the
//   browser draws; power: chips) still filters the list (the last choice that has rows on the small vCenter);
// - the columns menu (1280; a portal already) is not clipped either.
// The account language, the view preferences and the feature are restored afterwards; both vCenters are removed.
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { expect, test, type Browser, type Locator, type Page } from '@playwright/test';
import { ADMIN, Api, BASE_URL, SCREENSHOT_DIR, apiAs, defaultGroupId, loginViaApi, setPrefs } from '../lib/helpers';
import { publicFeatures, restoreAccount, saveAccount, setFeatures, setLook, tr, type AccountState } from '../lib/dash';
import { VCSIM_SKIP, startVcsim, vcenterDevice, vcsimAvailable, type Vcsim } from '../lib/vcsim';

test.use({ deviceScaleFactor: 1 });

const SHOTS = process.env.DROPDOWN_SHOTS ?? join(SCREENSHOT_DIR, 'vm-filter-dropdowns');
type Lang = 'en' | 'he';
const CASES = [
  ['he', 1280],
  ['en', 1280],
  ['he', 390],
  ['en', 390],
] as const;

let admin: Api;
let was: boolean | undefined;
let state: AccountState | null = null;
let simA: Vcsim | null = null;
let simB: Vcsim | null = null;
const bindings: number[] = [];

test.beforeAll(async () => {
  test.skip(!vcsimAvailable(), VCSIM_SKIP);
  test.setTimeout(360_000);
  admin = await apiAs();
  const f = await publicFeatures(admin);
  test.skip(!('infra_virtualization' in f), 'the backend does not register infra_virtualization');
  was = !!f.infra_virtualization;
  await setFeatures(admin, { infra_virtualization: true });
  // the list shows every vCenter's VMs: one another spec left behind goes first
  for (const s of (await admin.get('/api/infra/vsphere')).items)
    await admin.call('DELETE', `/api/bindings/${s.binding_id}?sensors=delete&devices=delete`, undefined, [204, 404]);
  const root = await defaultGroupId(admin);
  // A: 12 clusters x 2 hosts + 8 standalone hosts = 32 hosts; 20 resource pools x 5 VMs = 100 VMs
  simA = await startVcsim({
    version: 'default',
    shim: 'read_only',
    about: '8.0.3',
    args: ['-cluster', '12', '-host', '2', '-standalone-host', '8', '-vm', '5'],
  });
  // B: a second vCenter, so the vCenter (source) filter is shown
  simB = await startVcsim({
    version: 'default',
    shim: 'read_only',
    about: '8.0.3',
    args: ['-cluster', '1', '-host', '1', '-standalone-host', '1', '-vm', '2'],
  });
  for (const [sim, hosts, prefix] of [
    [simA, 32, 'qa-i45-vc-a'],
    [simB, 2, 'qa-i45-vc-b'],
  ] as const) {
    const vc = await vcenterDevice(admin, sim, root, prefix);
    const b = (await admin.post(`/api/devices/${vc.id}/bindings`, { template_id: 'vmware_vcenter', dry_run: false })).id;
    bindings.push(b);
    // (waitInventory reads 10 hosts at most)
    await expect
      .poll(async () => (await admin.get(`/api/infra/objects?type=host&binding_id=${b}&limit=200`)).items.length, {
        timeout: 120_000,
        intervals: [2000],
        message: `${prefix}: inventory read`,
      })
      .toBe(hosts);
  }
  await expect
    .poll(async () => (await admin.get(`/api/infra/objects?type=vm&binding_id=${bindings[0]}&limit=25`)).total, {
      timeout: 120_000,
      intervals: [2000],
      message: 'the 100 VMs of vCenter A',
    })
    .toBe(100);
  mkdirSync(SHOTS, { recursive: true });
});

test.afterAll(async ({ browser }) => {
  for (const b of bindings)
    await admin.call('DELETE', `/api/bindings/${b}?sensors=delete&devices=delete`, undefined, [204, 404]).catch(() => undefined);
  if (was !== undefined) await setFeatures(admin, { infra_virtualization: was }).catch(() => undefined);
  if (state) {
    const ctx = await browser.newContext({ baseURL: BASE_URL });
    const p = await ctx.newPage();
    await loginViaApi(p, ADMIN, '/', { keepPrefs: true });
    await restoreAccount(p, state);
    await ctx.close();
  }
  simA?.stop();
  simB?.stop();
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

/** Names the list shows: table rows at 1280, cards at the phone width. */
const shownNames = (page: Page, phone: boolean) =>
  page.getByTestId(phone ? 'vm-card' : 'vm-row').getByTestId('vm-name').allTextContents();

async function serverNames(params: Record<string, string>): Promise<string[]> {
  const q = new URLSearchParams({ type: 'vm', limit: '200', ...params });
  return (await admin.get(`/api/infra/objects?${q}`)).items.map((o: any) => o.name);
}

/** The list shows exactly the server's rows for `params` (few enough not to be windowed). */
async function expectRows(page: Page, phone: boolean, params: Record<string, string>): Promise<void> {
  const want = await serverNames(params);
  expect(want.length, `server rows for ${JSON.stringify(params)}`).toBeGreaterThan(0);
  await expect.poll(() => shownNames(page, phone), { message: `rows for ${JSON.stringify(params)}` }).toEqual(want);
}

/**
 * The element at the centre of `el` is `el` (or inside it), and `el` lies inside the viewport. No
 * scrollIntoView here: it would also scroll the `overflow: hidden` card that clipped the menu, showing the
 * option where no user can scroll to. `menu`: the option's scrolling menu, scrolled (only it) to show `el`.
 */
async function notClipped(page: Page, el: Locator, what: string, menu?: Locator): Promise<void> {
  if (menu) {
    const handle = await el.elementHandle();
    await menu.evaluate((m, o) => {
      const opt = o as HTMLElement;
      const mr = m.getBoundingClientRect();
      const or = opt.getBoundingClientRect();
      if (or.top < mr.top) m.scrollTop -= mr.top - or.top + 4;
      else if (or.bottom > mr.bottom) m.scrollTop += or.bottom - mr.bottom + 4;
    }, handle);
  }
  const b = (await el.boundingBox())!;
  expect(b, `${what}: has a box`).not.toBeNull();
  const vp = page.viewportSize()!;
  expect(b.x >= -0.5 && b.y >= -0.5 && b.x + b.width <= vp.width + 0.5 && b.y + b.height <= vp.height + 0.5, `${what}: inside the viewport ${JSON.stringify(b)}`).toBe(true);
  const handle = await el.elementHandle();
  const hit = await page.evaluate(
    ([node, x, y]) => {
      const h = document.elementFromPoint(x as number, y as number);
      return { ok: !!h && (node as Element).contains(h), at: h ? `${h.tagName}.${String(h.className)}`.slice(0, 120) : 'nothing' };
    },
    [handle, b.x + b.width / 2, b.y + b.height / 2] as const,
  );
  expect(hit.ok, `${what}: the element at its centre is itself, not ${hit.at}`).toBe(true);
}

/** How many hosts / clusters the typeahead lists with no vCenter chosen (both vCenters). */
async function refCount(kind: 'host' | 'cluster'): Promise<number> {
  return (await admin.get(`/api/infra/objects?type=${kind}&limit=200`)).items.length;
}

/** Opens the filter panels (phone: "Filters"; both widths: "More filters"). */
async function showAllFilters(page: Page, phone: boolean): Promise<void> {
  if (phone) {
    const t = page.getByTestId('vm-filter-toggle');
    if ((await t.getAttribute('aria-expanded')) !== 'true') await t.click();
  }
  if (!(await page.getByTestId('vm-filters-more').isVisible())) await page.getByTestId('vm-filter-more').click();
  await expect(page.getByTestId('vm-filters-more')).toBeVisible();
}

async function clearFilters(page: Page, phone: boolean): Promise<void> {
  const c = page.getByTestId('vm-filter-clear');
  if (await c.isVisible()) await c.click();
  await expect(c).toHaveCount(0);
  await showAllFilters(page, phone);
}

for (const [lang, width] of CASES) {
  const phone = width < 640;
  test(`host / cluster menus float over the list, every option reachable — ${lang}, ${width} px`, async ({ browser }) => {
    test.setTimeout(180_000);
    const { page, errors } = await open(browser, lang, width);
    await expect.poll(async () => (await shownNames(page, phone)).length).toBeGreaterThan(5);
    await showAllFilters(page, phone);

    for (const kind of ['host', 'cluster'] as const) {
      const id = `vm-filter-${kind}`;
      const field = page.getByTestId(id);
      await field.scrollIntoViewIfNeeded();
      await field.click();
      const menu = page.getByTestId(`${id}-list`);
      await expect(menu).toBeVisible();
      const options = page.getByTestId(`${id}-option`);
      const n = await refCount(kind); // both vCenters (a standalone host is a compute resource too)
      expect(n).toBeGreaterThan(8);
      await expect(options).toHaveCount(n);
      await expect(field).toHaveAttribute('aria-expanded', 'true');
      await page.screenshot({ path: join(SHOTS, `${kind}-${lang}-${width}.png`) });
      for (let i = 0; i < n; i++) await notClipped(page, options.nth(i), `${kind} option ${i + 1}/${n}`, menu);

      // a real mouse click on an option far down the menu (the last one that has VMs: a standalone host's
      // compute resource is listed with the clusters but holds no clustered VM) filters the list
      const objs: any[] = (await admin.get(`/api/infra/objects?type=${kind}&limit=200`)).items;
      let pick = -1;
      let want: Record<string, string> = {};
      for (let i = n - 1; i >= 0 && pick < 0; i--) {
        const ref = (await options.nth(i).getAttribute('data-ref'))!;
        const o = objs.find((x) => x.ref === ref)!;
        const p = { [kind]: ref, binding_id: String(o.binding_id) };
        if ((await serverNames({ ...p, limit: '25' })).length) {
          pick = i;
          want = p;
        }
      }
      const far = options.nth(pick);
      const below = await far.evaluate((o) => (o as HTMLElement).offsetTop > o.parentElement!.clientHeight);
      expect(below, `${kind}: option ${pick + 1}/${n} lies below the menu's first screen`).toBe(true);
      await notClipped(page, far, `${kind} option ${pick + 1} to click`, menu);
      const name = (await far.locator('bdi').textContent())!.trim();
      const b = (await far.boundingBox())!;
      await page.mouse.click(b.x + b.width / 2, b.y + b.height / 2);
      await expect(menu).toHaveCount(0);
      await expect(field).toHaveValue(name);
      await expectRows(page, phone, want);
      await clearFilters(page, phone);
    }

    // Escape closes the menu and keeps the focus in the field
    const host = page.getByTestId('vm-filter-host');
    await host.click();
    await expect(page.getByTestId('vm-filter-host-list')).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(page.getByTestId('vm-filter-host-list')).toHaveCount(0);
    await expect(host).toBeFocused();
    // keyboard: ArrowDown + Enter chooses the second option
    await page.keyboard.press('ArrowDown');
    await expect(page.getByTestId('vm-filter-host-list')).toBeVisible();
    await expect(page.getByTestId('vm-filter-host-option')).toHaveCount(await refCount('host'));
    await page.keyboard.press('ArrowDown');
    const second = page.getByTestId('vm-filter-host-option').nth(1);
    await expect(second).toHaveAttribute('aria-selected', 'true');
    const secondName = (await second.locator('bdi').textContent())!.trim();
    await page.keyboard.press('Enter');
    await expect(host).toHaveValue(secondName);
    await clearFilters(page, phone);
    // an outside click closes it
    await host.click();
    await expect(page.getByTestId('vm-filter-host-list')).toBeVisible();
    await page.locator('main h1').click();
    await expect(page.getByTestId('vm-filter-host-list')).toHaveCount(0);
    expect(errors).toEqual([]);
    await page.context().close();
  });

  test(`the other filters still filter the list — ${lang}, ${width} px`, async ({ browser }) => {
    test.setTimeout(180_000);
    const { page, errors } = await open(browser, lang, width);
    await expect.poll(async () => (await shownNames(page, phone)).length).toBeGreaterThan(5);
    await showAllFilters(page, phone);

    // native selects: the last choice of each (the browser draws their menu, never clipped by the page)
    const a = String(bindings[0]);
    const b = String(bindings[1]);
    await page.getByTestId('vm-filter-source').selectOption(b);
    await expectRows(page, phone, { binding_id: b });
    await clearFilters(page, phone);
    // each select on the small vCenter B (its rows are few enough not to be windowed): the last choice
    // that has rows there (the generated model has no promoted VM and few conditions)
    for (const [testId, param] of [
      ['vm-filter-condition', 'condition'],
      ['vm-filter-promoted', 'promoted'],
      ['vm-filter-status', 'status'],
    ] as const) {
      await page.getByTestId('vm-filter-source').selectOption(b);
      await expectRows(page, phone, { binding_id: b });
      const sel = page.getByTestId(testId);
      const values = await sel.locator('option').evaluateAll((os) => os.map((o) => (o as HTMLOptionElement).value).filter(Boolean));
      let chosen: string | null = null;
      for (const v of [...values].reverse()) {
        if ((await serverNames({ binding_id: b, [param]: v, limit: '25' })).length) {
          chosen = v;
          break;
        }
      }
      if (!chosen) {
        test.info().annotations.push({ type: 'note', description: `${testId}: no choice has rows on this model` });
        await clearFilters(page, phone);
        continue;
      }
      await sel.selectOption(chosen);
      await expectRows(page, phone, { binding_id: b, [param]: chosen });
      await clearFilters(page, phone);
    }
    // power chips (every generated VM is powered on), on the small vCenter so the rows are not windowed
    await page.getByTestId('vm-filter-source').selectOption(b);
    await expectRows(page, phone, { binding_id: b });
    await page.getByTestId('vm-filter-power').locator('label').first().click();
    await expectRows(page, phone, { binding_id: b, power: 'on' });
    await clearFilters(page, phone);
    expect((await serverNames({ binding_id: a, limit: '25' })).length).toBeGreaterThan(0);

    if (!phone) {
      // the columns menu (a portal): its last row is reachable too
      await page.getByRole('button', { name: tr('tableCols.columns', {}, lang), exact: true }).click();
      const rows = page.getByTestId('columns-menu-row');
      await expect(rows.first()).toBeVisible();
      await rows.last().scrollIntoViewIfNeeded(); // the columns card's own scroll (it is not clipped)
      await notClipped(page, rows.last(), 'last column row');
      await page.keyboard.press('Escape');
    }
    expect(errors).toEqual([]);
    await page.context().close();
  });
}
