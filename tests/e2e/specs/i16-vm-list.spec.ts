// [infra-S1] i16 — the VM list (`/infra/vms`; S1-Q2 numbering, architecture § IT.6.13; design § 6.2,
// architecture § IT.6.10, api.md § [infra-S1] "GET /api/infra/objects", data-model § [infra-S1] `infra.vms.view`).
//
// ┌─────────────────────────────────────────────────────────────────────────────────────────────────────┐
// │ INTERIM (mocked API): the VM list's endpoints (S1-05) do not exist yet, so every /api/infra/*        │
// │ request goes through tests/e2e/lib/vmMock.ts (Playwright route mocks written from the contract as of │
// │ d11c21b / FE d12c395 + 64c59ad). The feature toggle, login, language and the preferences            │
// │ (`infra.vms.view` included: S1-07b's validator) are the real server.                                 │
// │ S1-Q2: replace `installVmApiMock(...)` by a real vCenter binding on vcsim (tests/sim/vcsim, saved    │
// │ model 8.0.3) and delete lib/vmMock.ts; the assertions below are written against the contract, so     │
// │ they should stay (the QA inventory of vmMock maps onto vcsim objects + promotion / removal steps).   │
// └─────────────────────────────────────────────────────────────────────────────────────────────────────┘
//
// Covered: feature OFF → no menu entry, the feature-off page, no infra request (real server; he / en,
// 1280 / 390); the list in he / en at 1280 (menu entry, rows, columns, condition badges, template /
// promoted / Promote, RTL); every filter → the query the contract names and the rows it returns; the
// removed tri-state (hide / include / only, greyed rows with "No longer exists", never promotable);
// `infra.vms.view` round trip (every filter but the search, sort, hidden columns) in the contract's shape;
// phone cards at 390 (he / en, filters folded, no horizontal scroll); stale banner, capped total, a 409
// feature_disabled answer, keyset paging of a 450-VM inventory with windowed rows.
import { expect, test, type Browser, type Page } from '@playwright/test';
import { ADMIN, Api, BASE_URL, apiAs, getPrefs, loginViaApi, menuNav, setPrefs } from '../lib/helpers';
import { publicFeatures, restoreAccount, saveAccount, setFeatures, setLook, tr, type AccountState } from '../lib/dash';
import { installVmApiMock, inventory, names, type VmApiMock } from '../lib/vmMock';

test.describe.configure({ mode: 'serial' });

type Lang = 'en' | 'he';
let admin: Api;
let was: boolean | undefined;
let state: AccountState | null = null;

test.beforeAll(async () => {
  admin = await apiAs();
  const f = await publicFeatures(admin);
  test.skip(!('infra_virtualization' in f), 'the backend does not register infra_virtualization');
  was = !!f.infra_virtualization;
});

test.afterAll(async ({ browser }) => {
  if (was !== undefined) await setFeatures(admin, { infra_virtualization: was });
  if (state) {
    const ctx = await browser.newContext({ baseURL: BASE_URL });
    const p = await ctx.newPage();
    await loginViaApi(p, ADMIN, '/', { keepPrefs: true });
    await restoreAccount(p, state);
    await ctx.close();
  }
});

/** A signed-in admin page in `lang`; the mock is installed before anything loads (null: no mock). */
async function open(
  browser: Browser,
  { width = 1280, lang = 'en', mock = true, inv = inventory(), opts = {} }: { width?: number; lang?: Lang; mock?: boolean; inv?: ReturnType<typeof inventory>; opts?: Parameters<typeof installVmApiMock>[2] } = {},
): Promise<{ page: Page; m: VmApiMock | null; errors: string[]; infraRequests: string[]; prefFailures: string[] }> {
  const ctx = await browser.newContext({ baseURL: BASE_URL, viewport: { width, height: width > 640 ? 1400 : 844 } });
  const page = await ctx.newPage();
  const errors: string[] = [];
  const infraRequests: string[] = [];
  page.on('pageerror', (e) => errors.push(e.message));
  page.on('request', (r) => {
    if (new URL(r.url()).pathname.startsWith('/api/infra/')) infraRequests.push(r.url());
  });
  // a preference write the server refused (e.g. an `infra.vms.view` shape S1-07b does not accept)
  const prefFailures: string[] = [];
  page.on('response', async (r) => {
    if (r.request().method() === 'PATCH' && new URL(r.url()).pathname === '/api/auth/me' && r.status() !== 200)
      prefFailures.push(`${r.status()} ${await r.text().catch(() => '')} ← ${r.request().postData()}`);
  });
  const m = mock ? await installVmApiMock(page, inv, opts) : null;
  await loginViaApi(page, ADMIN, '/', { keepPrefs: true });
  if (!state) state = await saveAccount(page);
  // every test starts from the default view (restoreAccount puts the saved state back at the end)
  await setPrefs(page, { [VIEW]: null, 'table.infra-vms': null });
  await setLook(page, lang, 'light');
  return { page, m, errors, infraRequests, prefFailures };
}

const VIEW = 'infra.vms.view';
const storedView = async (page: Page) => (await getPrefs(page))[VIEW];
const rowNames = (page: Page) => page.getByTestId('vm-row').getByTestId('vm-name').allTextContents();
const cardNames = (page: Page) => page.getByTestId('vm-card').getByTestId('vm-name').allTextContents();
const LIVE = (s: { removed?: string }) => !s.removed;
/** A power chip by its word (the chip also shows the facet count: "Off 2"). */
const powerChip = (page: Page, word: string) =>
  page.getByTestId('vm-filter-power').locator('label').filter({ hasText: new RegExp(`^${word}(\\s|\\d|$)`) });

async function gotoList(page: Page): Promise<void> {
  await page.goto('/infra/vms');
  await expect(page.getByTestId('vm-list-page')).toBeVisible();
}

/** Waits until the last VM-list request carries `param` = `value` (null: absent), then for the rows. */
async function expectQuery(m: VmApiMock, param: string, value: string | null): Promise<void> {
  await expect.poll(() => m.vmQueries().length && m.lastVmQuery().get(param), { message: `query ${param}` }).toBe(value);
}

// ------------------------------------------------------------------------------------------------ OFF
for (const [lang, width] of [['en', 1280], ['he', 390], ['he', 1280], ['en', 390]] as const) {
  test(`feature OFF: no menu entry, feature-off page, no infra request — ${lang}, ${width} px`, async ({ browser }) => {
    await setFeatures(admin, { infra_virtualization: false });
    // the real server: no mock, so an infra request would show up in `infraRequests`
    const { page, errors, infraRequests } = await open(browser, { width, lang, mock: false });
    const nav = await menuNav(page);
    await expect(nav.locator('a[href="/infra/vms"]')).toHaveCount(0);
    await page.goto('/infra/vms');
    const off = page.getByTestId('vms-feature-off');
    await expect(off).toBeVisible();
    await expect(off).toContainText(tr('infra.s1.vms.off', {}, lang));
    await expect(off.getByRole('link', { name: tr('infra.s1.vms.offAdmin', {}, lang) })).toBeVisible();
    await expect(page.getByTestId('vm-list-page')).toHaveCount(0);
    await page.waitForLoadState('networkidle');
    expect(infraRequests, 'no /api/infra request while OFF').toEqual([]);
    const r = await admin.ctx.get('/api/infra/objects');
    // OFF: 409 feature_disabled (contract); until S1-05 the route does not exist (404) — both mean "nothing"
    expect([404, 409], `GET /api/infra/objects while OFF: ${r.status()}`).toContain(r.status());
    expect(errors).toEqual([]);
    await page.context().close();
  });
}

// ------------------------------------------------------------------------------------------------ ON
test.describe('feature ON (mocked inventory)', () => {
  test.beforeAll(async () => {
    await setFeatures(admin, { infra_virtualization: true });
  });

  for (const lang of ['en', 'he'] as const) {
    test(`list at 1280: menu entry, rows, columns, badges, marks — ${lang}`, async ({ browser }) => {
      const { page, m, errors } = await open(browser, { lang });
      const nav = await menuNav(page);
      const entry = nav.locator('a[href="/infra/vms"]');
      await expect(entry).toHaveCount(1);
      await expect(entry).toContainText(tr('infra.s1.menu', {}, lang));
      await entry.click();
      await expect(page).toHaveURL(/\/infra\/vms$/);
      await expect(page.getByTestId('vm-list-page')).toBeVisible();
      await expect(page.locator('html')).toHaveAttribute('dir', lang === 'he' ? 'rtl' : 'ltr');
      await expect(page.locator('main h1')).toHaveText(tr('infra.s1.vms.title', {}, lang));

      // the first request: the contract's defaults, facets on the first page, removed hidden (no param)
      const q0 = m!.vmQueries()[0];
      expect(Object.fromEntries(q0)).toEqual({ type: 'vm', sort: 'name', dir: 'asc', limit: '200', facets: 'true' });
      const live = names(LIVE);
      await expect.poll(() => rowNames(page)).toEqual(live);
      await expect(page.getByTestId('vm-total')).toHaveText(tr('infra.s1.vms.total', { count: live.length, n: String(live.length) }, lang));
      await expect(page.locator('[data-testid="vm-row"][data-removed]')).toHaveCount(0);

      const row = (name: string) => page.getByTestId('vm-row').filter({ has: page.getByTestId('vm-name').getByText(name, { exact: true }) });
      // power word, host / cluster names, datastore names (resolved server-side), tags hidden by default
      await expect(row('db-02').getByTestId('vm-power')).toHaveAttribute('data-power', 'off');
      await expect(row('db-02').getByTestId('vm-power')).toHaveText(tr('infra.s1.power.off', {}, lang));
      await expect(row('web-02').locator('td[data-col="host"]')).toContainText('esx-a2');
      await expect(row('web-02').locator('td[data-col="cluster"]')).toContainText('Cluster-A');
      await expect(row('web-01').locator('td[data-col="datastores"]')).toContainText('ds-a-ssd');
      await expect(row('b-web-01').locator('td[data-col="datastores"]')).toContainText('ds-b-nfs');
      await expect(page.locator('td[data-col="tags"]')).toHaveCount(0);
      // condition badges: worst first, state as data, colour never alone (glyph + word)
      const badges = row('db-01').getByTestId('vm-condition');
      await expect(badges).toHaveCount(2);
      await expect(badges.first()).toHaveAttribute('data-state', 'down');
      await expect(badges.first()).toHaveAttribute('data-condition', 'guest_disk_full');
      await expect(badges.first()).toContainText(tr('infra.s1.cond.guest_disk_full', {}, lang));
      await expect(row('web-01').getByTestId('vm-condition')).toHaveCount(0);
      // Promote: offered for current, unpromoted, non-template VMs; promoted → the device link
      await expect(row('web-01').getByTestId('vm-promote')).toHaveCount(1);
      await expect(row('tmpl-ubuntu').getByTestId('vm-promote')).toHaveCount(0);
      await expect(row('tmpl-ubuntu')).toContainText(tr('infra.s1.template', {}, lang));
      await expect(row('app-01').getByTestId('vm-promote')).toHaveCount(0);
      await expect(row('app-01').getByTestId('vm-device')).toHaveCount(1);
      // a Hebrew VM name stays isolated (<bdi dir="auto">) in both languages
      await expect(row('שרת-קבצים').getByTestId('vm-name')).toHaveAttribute('dir', 'auto');
      expect(m!.refused, 'requests the contract would refuse').toEqual([]);
      expect(errors).toEqual([]);
      await page.context().close();
    });
  }

  test('filters: each one → the contract query and the rows it selects (en, 1280)', async ({ browser }) => {
    const { page, m, errors, prefFailures } = await open(browser);
    await gotoList(page);
    const live = names(LIVE);
    await expect.poll(() => rowNames(page)).toEqual(live);
    const clear = async () => {
      await page.getByTestId('vm-filter-clear').click();
      await expect.poll(() => rowNames(page)).toEqual(live);
    };

    // power (chip) → power=off; the facet count shows beside the chip
    await expect(powerChip(page, tr('infra.s1.power.off'))).toContainText('2'); // facet under the other filters
    await powerChip(page, tr('infra.s1.power.off')).click();
    await expectQuery(m!, 'power', 'off');
    await expect.poll(() => rowNames(page)).toEqual(names((s) => LIVE(s) && s.power === 'off'));
    await clear();

    // condition: any / one condition
    await page.getByTestId('vm-filter-condition').selectOption('any');
    await expectQuery(m!, 'condition', 'any');
    await expect.poll(() => rowNames(page)).toEqual(names((s) => LIVE(s) && !!s.conds));
    await page.getByTestId('vm-filter-condition').selectOption('snapshot_age');
    await expectQuery(m!, 'condition', 'snapshot_age');
    await expect.poll(() => rowNames(page)).toEqual(['db-01']);
    await clear();

    // promoted
    await page.getByTestId('vm-filter-promoted').selectOption('true');
    await expectQuery(m!, 'promoted', 'true');
    await expect.poll(() => rowNames(page)).toEqual(['app-01']);
    await page.getByTestId('vm-filter-promoted').selectOption('false');
    await expectQuery(m!, 'promoted', 'false');
    await expect.poll(() => rowNames(page)).toEqual(names((s) => LIVE(s) && !s.device));
    await clear();

    // source (two vCenters) → binding_id
    await page.getByTestId('vm-filter-source').selectOption('902');
    await expectQuery(m!, 'binding_id', '902');
    await expect.poll(() => rowNames(page)).toEqual(names((s) => LIVE(s) && s.src === 902));
    await clear();

    // search → q (not stored)
    await page.getByTestId('vm-search').fill('web');
    await expectQuery(m!, 'q', 'web');
    await expect.poll(() => rowNames(page)).toEqual(['b-web-01', 'web-01', 'web-02']);
    await clear();
    await expect(page.getByTestId('vm-search')).toHaveValue('');

    // more filters: status, folder prefix, exact tag, host / cluster typeahead
    await page.getByTestId('vm-filter-more').click();
    await expect(page.getByTestId('vm-filters-more')).toBeVisible();
    await page.getByTestId('vm-filter-status').selectOption('down');
    await expectQuery(m!, 'status', 'down');
    await expect.poll(() => rowNames(page)).toEqual(['db-01', 'db-02']);
    await clear();
    if (!(await page.getByTestId('vm-filters-more').isVisible())) await page.getByTestId('vm-filter-more').click();

    await page.getByTestId('vm-filter-folder').fill('Prod/');
    await expectQuery(m!, 'folder', 'Prod/');
    await expect.poll(() => rowNames(page)).toEqual(names((s) => LIVE(s) && !!s.folder?.startsWith('Prod/')));
    await page.getByTestId('vm-filter-folder').fill('');
    await expect.poll(() => rowNames(page)).toEqual(live); // back to a cached query: no new request needed

    await page.getByTestId('vm-filter-tag').fill('web');
    await expectQuery(m!, 'tag', 'web');
    await expect.poll(() => rowNames(page)).toEqual(['b-web-01', 'web-01', 'web-02']);
    await page.getByTestId('vm-filter-tag').fill('we'); // exact name, no substring match
    await expectQuery(m!, 'tag', 'we');
    await expect(page.getByTestId('vm-empty')).toHaveAttribute('data-filtered', 'true');
    await page.getByTestId('vm-filter-tag').fill('');
    await expect.poll(() => rowNames(page)).toEqual(live);

    // host typeahead: type=host, q, a limit inside 1 – infra_object_picker_max; prefix matches first
    const host = page.getByTestId('vm-filter-host');
    await host.click();
    await host.fill('esx-a');
    await expect.poll(() => m!.queries.filter((q) => q.get('type') === 'host' && q.get('q') === 'esx-a').length).toBeGreaterThan(0);
    const hq = m!.queries.filter((q) => q.get('type') === 'host' && q.get('q') === 'esx-a').pop()!;
    expect(Number(hq.get('limit'))).toBeGreaterThanOrEqual(1);
    expect(Number(hq.get('limit'))).toBeLessThanOrEqual(50);
    const opts = page.getByTestId('vm-filter-host-option');
    await expect(opts).toHaveCount(2);
    await opts.filter({ hasText: 'esx-a2' }).click();
    await expectQuery(m!, 'host', 'host-12');
    // a ref is only meaningful within one vCenter: picking it also chooses the host's vCenter (S1-F1c)
    expect(m!.lastVmQuery().get('binding_id')).toBe('901');
    await expect(page.getByTestId('vm-filter-source')).toHaveValue('901');
    await expect.poll(() => rowNames(page)).toEqual(['db-02', 'tmpl-ubuntu', 'web-02']);
    await expect(host).toHaveValue('esx-a2'); // shown by name, sent by ref
    await page.getByTestId('vm-filter-host-clear').click();
    await expect.poll(() => rowNames(page)).toEqual(names((s) => LIVE(s) && s.src === 901)); // the vCenter stays
    await clear();
    if (!(await page.getByTestId('vm-filters-more').isVisible())) await page.getByTestId('vm-filter-more').click();

    const cluster = page.getByTestId('vm-filter-cluster');
    await cluster.click();
    await cluster.fill('cluster-b');
    await page.getByTestId('vm-filter-cluster-option').filter({ hasText: 'Cluster-B' }).click();
    await expectQuery(m!, 'cluster', 'domain-c8');
    expect(m!.lastVmQuery().get('binding_id')).toBe('902');
    await expect.poll(() => rowNames(page)).toEqual(names((s) => LIVE(s) && s.src === 902));
    await clear();

    // sort: a header click → sort / dir of the API, again → desc
    await page.getByTestId('vm-sort-host').click();
    await expectQuery(m!, 'sort', 'host');
    expect(m!.lastVmQuery().get('dir')).toBe('asc');
    await page.getByTestId('vm-sort-host').click();
    await expectQuery(m!, 'dir', 'desc');

    expect(m!.refused).toEqual([]);
    expect(prefFailures, 'every filter combination saved (S1-07b validator)').toEqual([]);
    expect(errors).toEqual([]);
    await page.context().close();
  });

  for (const lang of ['en', 'he'] as const) {
    test(`removed in vCenter: hide / include / only — greyed, marked, never promotable — ${lang}`, async ({ browser }) => {
      const { page, m, errors } = await open(browser, { lang });
      await gotoList(page);
      await expect.poll(() => rowNames(page)).toEqual(names(LIVE));
      const seg = page.getByTestId('vm-filter-removed');
      await seg.getByRole('tab', { name: tr('infra.s1.f.removedYes', {}, lang) }).click();
      await expectQuery(m!, 'removed', 'include');
      await expect.poll(() => rowNames(page)).toEqual(names());
      const removedRows = page.locator('[data-testid="vm-row"][data-removed]');
      await expect(removedRows).toHaveCount(3);
      for (const r of await removedRows.all()) {
        await expect(r.getByTestId('vm-removed')).toHaveText(tr('infra.s1.removed', {}, lang));
        await expect(r.getByTestId('vm-promote')).toHaveCount(0);
        await expect(r.getByTestId('vm-select')).toHaveCount(0);
      }
      await seg.getByRole('tab', { name: tr('infra.s1.f.removedOnly', {}, lang) }).click();
      await expectQuery(m!, 'removed', 'only');
      await expect.poll(() => rowNames(page)).toEqual(names((s) => !LIVE(s)));
      await expect(page.locator('[data-testid="vm-row"]:not([data-removed])')).toHaveCount(0);
      await seg.getByRole('tab', { name: tr('infra.s1.f.removedNo', {}, lang) }).click();
      await expect.poll(() => rowNames(page)).toEqual(names(LIVE)); // `hide`: the default, never sent
      expect(m!.vmQueries().every((q) => q.get('removed') !== 'hide')).toBe(true);
      await expect(removedRows).toHaveCount(0);
      expect(m!.refused).toEqual([]);
      expect(errors).toEqual([]);
      await page.context().close();
    });
  }

  test('infra.vms.view: every filter but the search, the sort and hidden columns survive a reload (contract shape)', async ({ browser }) => {
    const { page, m, errors, prefFailures } = await open(browser);
    await gotoList(page);
    await expect.poll(() => rowNames(page)).toEqual(names(LIVE));
    await powerChip(page, tr('infra.s1.power.on')).click();
    await page.getByTestId('vm-filter-removed').getByRole('tab', { name: tr('infra.s1.f.removedYes') }).click();
    await page.getByTestId('vm-filter-source').selectOption('901');
    await page.getByTestId('vm-filter-more').click();
    await page.getByTestId('vm-filter-tag').fill('prod');
    await expectQuery(m!, 'tag', 'prod');
    await page.getByTestId('vm-sort-host').click();
    await expectQuery(m!, 'sort', 'host');
    // hide the IP column through the column chooser
    await page.getByRole('button', { name: tr('tableCols.columns') }).click();
    const ipRow = page.getByTestId('vm-columns').locator('[data-testid="columns-menu-row"][data-col="ip"]');
    await ipRow.getByRole('checkbox').uncheck();
    await page.keyboard.press('Escape');
    await expect(page.locator('td[data-col="ip"]')).toHaveCount(0);
    await page.getByTestId('vm-search').fill('db');
    await expectQuery(m!, 'q', 'db');

    const want = {
      filters: { source: 901, power: ['on'], removed: 'include', tag: 'prod' },
      sort: { field: 'host', dir: 'asc' },
      hidden: expect.arrayContaining(['ip', 'source', 'folder', 'tags', 'first_seen', 'deleted_at']),
    };
    await expect.poll(() => storedView(page), { timeout: 10_000 }).toEqual(want);
    expect(JSON.stringify(await storedView(page))).not.toContain('"db"'); // the search is never stored
    expect(prefFailures, 'shape accepted by the S1-07b validator').toEqual([]);
    expect(m!.refused).toEqual([]);

    const before = m!.vmQueries().length;
    await page.reload();
    await expect(page.getByTestId('vm-list-page')).toBeVisible();
    await expect.poll(() => m!.vmQueries().length).toBeGreaterThan(before);
    const q = m!.vmQueries()[before];
    expect(Object.fromEntries(q)).toEqual({
      type: 'vm', binding_id: '901', power: 'on', tag: 'prod', removed: 'include', sort: 'host', dir: 'asc', limit: '200', facets: 'true',
    });
    await expect(page.getByTestId('vm-search')).toHaveValue('');
    await expect(page.getByTestId('vm-filter-source')).toHaveValue('901');
    await expect(page.locator('td[data-col="ip"]')).toHaveCount(0);
    // vCenter A, on, tag prod, removed included; by host name (esx-a1, esx-a2), then name
    await expect.poll(() => rowNames(page)).toEqual(['db-01', 'web-01', 'web-02']);
    // clearing puts the stored value back to "nothing" (null removes the key)
    await page.getByTestId('vm-filter-clear').click();
    await expect.poll(async () => ((await storedView(page)) as any)?.filters).toBeUndefined();
    expect(prefFailures).toEqual([]);
    expect(errors).toEqual([]);
    await page.context().close();
  });

  for (const lang of ['en', 'he'] as const) {
    test(`phone 390: cards, folded filters, removed cards, no horizontal scroll — ${lang}`, async ({ browser }) => {
      const { page, m, errors } = await open(browser, { width: 390, lang });
      await gotoList(page);
      await expect(page.getByTestId('vm-table')).toHaveCount(0);
      await expect.poll(() => cardNames(page)).toEqual(names(LIVE).slice(0, await page.getByTestId('vm-card').count()));
      // card: name, power word, host, worst condition only (+N), Promote / device
      const card = page.getByTestId('vm-card').filter({ has: page.getByTestId('vm-name').getByText('db-01', { exact: true }) });
      await expect(card.getByTestId('vm-power')).toHaveText(tr('infra.s1.power.on', {}, lang));
      await expect(card).toContainText('esx-a1');
      await expect(card.getByTestId('vm-condition')).toHaveCount(1);
      await expect(card.getByTestId('vm-condition')).toHaveAttribute('data-state', 'down');
      await expect(card).toContainText('+1');
      await expect(card.getByTestId('vm-promote')).toBeVisible();
      // filters folded behind one button that counts the active ones
      await expect(page.getByTestId('vm-filter-power')).toHaveCount(0);
      const toggle = page.getByTestId('vm-filter-toggle');
      await expect(toggle).toHaveAttribute('aria-expanded', 'false');
      await toggle.click();
      await page.getByTestId('vm-filter-removed').getByRole('tab', { name: tr('infra.s1.f.removedOnly', {}, lang) }).click();
      await expectQuery(m!, 'removed', 'only');
      await expect(toggle).toContainText('1');
      await expect.poll(() => cardNames(page)).toEqual(names((s) => !LIVE(s)));
      for (const c of await page.getByTestId('vm-card').all()) {
        await expect(c).toHaveAttribute('data-removed', 'true');
        await expect(c.getByTestId('vm-removed')).toHaveText(tr('infra.s1.removed', {}, lang));
        await expect(c.getByTestId('vm-promote')).toHaveCount(0);
      }
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
      expect(overflow, 'no horizontal page scroll at 390 px').toBeLessThanOrEqual(0);
      expect(m!.refused).toEqual([]);
      expect(errors).toEqual([]);
      await page.context().close();
    });
  }

  test('stale banner, capped total, 409 feature_disabled from the server', async ({ browser }) => {
    const { page, m, errors } = await open(browser, { opts: { stale: true, cap: 5 } });
    await gotoList(page);
    await expect(page.getByTestId('vm-stale')).toBeVisible();
    await expect(page.getByTestId('vm-total')).toHaveAttribute('data-capped', 'true');
    await expect(page.getByTestId('vm-total')).toHaveText(tr('infra.s1.vms.capped', { n: '5' }));
    // the server turned the feature OFF meanwhile: the page says so instead of an error
    m!.set({ featureOff: true, stale: false, cap: undefined });
    await page.reload();
    // react-query retries a failed request before it gives up
    await expect(page.getByTestId('vms-feature-off')).toBeVisible({ timeout: 30_000 });
    await expect(page.getByTestId('vm-list-page')).toHaveCount(0);
    expect(errors).toEqual([]);
    await page.context().close();
  });

  test('450 VMs: keyset paging when the window nears the end, only visible rows in the DOM', async ({ browser }) => {
    const { page, m, errors } = await open(browser, { inv: inventory(450) });
    await gotoList(page);
    await expect(page.getByTestId('vm-total')).toHaveText(tr('infra.s1.vms.total', { count: 450, n: '450' }));
    await expect.poll(() => page.getByTestId('vm-row').count()).toBeGreaterThan(5);
    expect(await page.getByTestId('vm-row').count(), 'windowed: far fewer rows than loaded').toBeLessThan(80);
    const scroller = page.getByTestId('vm-table-scroll');
    for (let i = 0; i < 20 && !m!.vmQueries().some((q) => q.get('cursor') === '400'); i++) {
      await scroller.evaluate((el) => el.scrollTo(0, el.scrollHeight));
      await page.waitForTimeout(250);
    }
    const cursors = m!.vmQueries().map((q) => q.get('cursor')).filter(Boolean);
    expect(cursors).toEqual(['200', '400']);
    for (const q of m!.vmQueries().slice(1)) expect(q.get('facets'), 'facets on the first page only').toBeNull();
    await expect
      .poll(async () => {
        await scroller.evaluate((el) => el.scrollTo(0, el.scrollHeight));
        return page.getByTestId('vm-row').getByTestId('vm-name').last().textContent();
      })
      .toBe('vm-00450');
    expect(await page.getByTestId('vm-row').count()).toBeLessThan(80);
    expect(errors).toEqual([]);
    await page.context().close();
  });
});
