// [infra-S1] i16 — the VM list (`/infra/vms`; S1-Q2 numbering, architecture § IT.6.13; design § 6.2,
// architecture § IT.6.10, api.md § [infra-S1] "GET /api/infra/objects", data-model § [infra-S1] `infra.vms.view`).
//
// Real backend + vcsim (tests/sim/vcsim; skipped without the vcsim binary) — the interim route mocks of ef81e14
// are gone. vCenter A: vcsim 8.0.3 saved model behind the read-only privilege shim, bound through the API, its
// hosts confirmed, one cluster VM promoted, one VM powered off and one destroyed in vCenter ("no longer exists").
// vCenter B (the paging test only): a generated vcsim model with 450 VMs.
//
// Covered: feature OFF → no menu entry, the feature-off page, no infra request (he / en, 1280 / 390); the list in
// he / en at 1280 (menu entry, the contract's first request, rows = the server's rows, power, host / cluster /
// datastore names, condition badges as the server's conditions, promoted device link, Promote, RTL); every filter
// → the query param the contract names and exactly the rows the server returns for it; the removed tri-state
// (hide / include / only, greyed rows with "No longer exists", never promotable); `infra.vms.view` round trip on
// the real server (every filter but the search, sort, hidden columns); phone cards at 390 (he / en, filters folded,
// no horizontal scroll); two vCenters: source filter, keyset paging of 450 VMs with windowed rows, the capped total
// (`infra_view_max_rows`), the stale banner when a vCenter stops answering (test.fail: QA defect, see the test).
import { expect, test, type Browser, type Page } from '@playwright/test';
import { ADMIN, Api, BASE_URL, apiAs, defaultGroupId, getPrefs, loginViaApi, menuNav, setPrefs, uid } from '../lib/helpers';
import { publicFeatures, restoreAccount, saveAccount, setFeatures, setLook, tr, type AccountState } from '../lib/dash';
import { VCSIM_SKIP, startVcsim, vcenterDevice, vcsimAvailable, vim, waitInventory, type Vcsim } from '../lib/vcsim';

test.describe.configure({ mode: 'serial' });

type Lang = 'en' | 'he';
let admin: Api;
let was: boolean | undefined;
let state: AccountState | null = null;
let simA: Vcsim | null = null;
const A = { device: 0, binding: 0, promoted: '', off: '', removed: '', folder: null as string | null };

test.beforeAll(async () => {
  test.skip(!vcsimAvailable(), VCSIM_SKIP);
  admin = await apiAs();
  const f = await publicFeatures(admin);
  test.skip(!('infra_virtualization' in f), 'the backend does not register infra_virtualization');
  was = !!f.infra_virtualization;
});

test.afterAll(async ({ browser }) => {
  if (A.binding) await admin.call('DELETE', `/api/bindings/${A.binding}?sensors=delete&devices=delete`, undefined, [204, 404]).catch(() => undefined);
  if (was !== undefined) await setFeatures(admin, { infra_virtualization: was });
  if (state) {
    const ctx = await browser.newContext({ baseURL: BASE_URL });
    const p = await ctx.newPage();
    await loginViaApi(p, ADMIN, '/', { keepPrefs: true });
    await restoreAccount(p, state);
    await ctx.close();
  }
  simA?.stop();
});

/** A signed-in admin page in `lang`; records the VM-list requests the SPA makes. */
async function open(
  browser: Browser,
  { width = 1280, lang = 'en' }: { width?: number; lang?: Lang } = {},
): Promise<{ page: Page; queries: URLSearchParams[]; errors: string[]; infraRequests: string[]; prefFailures: string[] }> {
  const ctx = await browser.newContext({ baseURL: BASE_URL, viewport: { width, height: width > 640 ? 1400 : 844 } });
  const page = await ctx.newPage();
  const errors: string[] = [];
  const infraRequests: string[] = [];
  const queries: URLSearchParams[] = [];
  page.on('pageerror', (e) => errors.push(e.message));
  page.on('request', (r) => {
    const u = new URL(r.url());
    if (!u.pathname.startsWith('/api/infra/')) return;
    infraRequests.push(r.url());
    if (u.pathname === '/api/infra/objects') queries.push(u.searchParams);
  });
  // a preference write the server refused (an `infra.vms.view` shape the S1-07b validator does not accept)
  const prefFailures: string[] = [];
  page.on('response', async (r) => {
    if (r.request().method() === 'PATCH' && new URL(r.url()).pathname === '/api/auth/me' && r.status() !== 200)
      prefFailures.push(`${r.status()} ${await r.text().catch(() => '')} ← ${r.request().postData()}`);
  });
  await loginViaApi(page, ADMIN, '/', { keepPrefs: true });
  if (!state) state = await saveAccount(page);
  // every test starts from the default view (restoreAccount puts the saved state back at the end)
  await setPrefs(page, { [VIEW]: null, 'table.infra-vms': null });
  await setLook(page, lang, 'light');
  return { page, queries, errors, infraRequests, prefFailures };
}

const VIEW = 'infra.vms.view';
const storedView = async (page: Page) => (await getPrefs(page))[VIEW];
const rowNames = (page: Page) => page.getByTestId('vm-row').getByTestId('vm-name').allTextContents();
const cardNames = (page: Page) => page.getByTestId('vm-card').getByTestId('vm-name').allTextContents();
const vmQueries = (qs: URLSearchParams[]) => qs.filter((q) => (q.get('type') ?? 'vm') === 'vm');
/** A power chip by its word (the chip also shows the facet count: "Off 1"). */
const powerChip = (page: Page, word: string) =>
  page.getByTestId('vm-filter-power').locator('label').filter({ hasText: new RegExp(`^${word}(\\s|\\d|$)`) });

/** The server's VM rows (names, first page) for a query: what the list must show for the same filters. */
async function serverNames(params: Record<string, string> = {}): Promise<string[]> {
  const q = new URLSearchParams({ type: 'vm', limit: '200', ...params });
  return (await admin.get(`/api/infra/objects?${q}`)).items.map((o: any) => o.name);
}
async function serverItems(params: Record<string, string> = {}): Promise<any[]> {
  const q = new URLSearchParams({ type: 'vm', limit: '200', ...params });
  return (await admin.get(`/api/infra/objects?${q}`)).items;
}

async function gotoList(page: Page): Promise<void> {
  await page.goto('/infra/vms');
  await expect(page.getByTestId('vm-list-page')).toBeVisible();
}

/** Waits until the last VM-list request carries `param` = `value`. */
async function expectQuery(qs: URLSearchParams[], param: string, value: string | null): Promise<void> {
  await expect.poll(() => vmQueries(qs).length && vmQueries(qs)[vmQueries(qs).length - 1].get(param), { message: `query ${param}` }).toBe(value);
}
const last = (qs: URLSearchParams[]) => vmQueries(qs)[vmQueries(qs).length - 1];

// ------------------------------------------------------------------------------------------------ OFF
for (const [lang, width] of [['en', 1280], ['he', 390], ['he', 1280], ['en', 390]] as const) {
  test(`feature OFF: no menu entry, feature-off page, no infra request — ${lang}, ${width} px`, async ({ browser }) => {
    await setFeatures(admin, { infra_virtualization: false });
    const { page, errors, infraRequests } = await open(browser, { width, lang });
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
    expect(r.status()).toBe(409);
    expect((await r.json()).error.code).toBe('feature_disabled');
    expect(errors).toEqual([]);
    await page.context().close();
  });
}

// ------------------------------------------------------------------------------------------------ ON
test.describe('feature ON (vCenter on vcsim)', () => {
  test.beforeAll(async () => {
    test.setTimeout(300_000);
    await setFeatures(admin, { infra_virtualization: true });
    // the list shows every vCenter's VMs: a vCenter another spec left behind (its cleanup failed) goes first
    for (const s of (await admin.get('/api/infra/vsphere')).items) {
      test.info().annotations.push({ type: 'note', description: `left-over vSphere source ${s.binding_id} (${s.device_name}) removed` });
      await admin.call('DELETE', `/api/bindings/${s.binding_id}?sensors=delete&devices=delete`, undefined, [204, 404]);
    }
    simA = await startVcsim({ version: '8.0.3', shim: 'read_only' });
    const root = await defaultGroupId(admin);
    const vc = await vcenterDevice(admin, simA, root, 'qa-i16-vc');
    A.device = vc.id;
    A.binding = (await admin.post(`/api/devices/${vc.id}/bindings`, { template_id: 'vmware_vcenter', dry_run: false })).id;
    await waitInventory(admin, A.binding);
    const hostGroup = (await admin.post('/api/groups', { name: uid('qa-i16-esxi'), parent_id: root })).id;
    await admin.post(`/api/infra/vsphere/${A.binding}/hosts/confirm`, { group_id: hostGroup });
    // vcsim's default model: DC0_C0_RP0_VM0 / VM1 on the cluster, DC0_H0_VM0 / VM1 on the standalone host
    const vms = await serverItems({ binding_id: String(A.binding) });
    const byName = Object.fromEntries(vms.map((o: any) => [o.name, o]));
    A.promoted = 'DC0_C0_RP0_VM0';
    A.off = 'DC0_H0_VM1';
    A.removed = 'DC0_H0_VM0';
    A.folder = (vms.find((o: any) => typeof o.attributes.folder_path === 'string')?.attributes.folder_path as string) ?? null;
    await admin.post('/api/infra/objects/promote', { object_ids: [byName[A.promoted].id], group_id: root, templates: [], add_ping: false, dry_run: false });
    vim(simA, 'poweroff', A.off);
    vim(simA, 'destroy', A.removed);
    await expect
      .poll(async () => [
        (await serverNames({ removed: 'only' })).join(),
        (await serverNames({ power: 'off' })).join(),
        (await serverNames({ promoted: 'true' })).join(),
      ], { timeout: 120_000, intervals: [2000], message: 'vcsim changes in the inventory' })
      .toEqual([A.removed, A.off, A.promoted]);
  });

  for (const lang of ['en', 'he'] as const) {
    test(`list at 1280: menu entry, rows, columns, badges, marks — ${lang}`, async ({ browser }) => {
      const { page, queries, errors } = await open(browser, { lang });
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
      await expect.poll(() => vmQueries(queries).length).toBeGreaterThan(0);
      expect(Object.fromEntries(vmQueries(queries)[0])).toEqual({ type: 'vm', sort: 'name', dir: 'asc', limit: '200', facets: 'true' });
      const items = await serverItems();
      const live = items.map((o) => o.name);
      expect(live).not.toContain(A.removed);
      await expect.poll(() => rowNames(page)).toEqual(live);
      await expect(page.getByTestId('vm-total')).toHaveText(tr('infra.s1.vms.total', { count: live.length, n: String(live.length) }, lang));
      await expect(page.locator('[data-testid="vm-row"][data-removed]')).toHaveCount(0);

      const row = (name: string) => page.getByTestId('vm-row').filter({ has: page.getByTestId('vm-name').getByText(name, { exact: true }) });
      for (const o of items) {
        const r = row(o.name);
        await expect(r.getByTestId('vm-power')).toHaveAttribute('data-power', o.attributes.power);
        await expect(r.getByTestId('vm-power')).toHaveText(tr(`infra.s1.power.${o.attributes.power}`, {}, lang));
        if (o.host) await expect(r.locator('td[data-col="host"]')).toContainText(o.host.name);
        if (o.cluster) await expect(r.locator('td[data-col="cluster"]')).toContainText(o.cluster.name);
        for (const ds of o.datastores) await expect(r.locator('td[data-col="datastores"]')).toContainText(ds.name);
        // condition badges = the server's conditions (status colour, glyph and word)
        await expect(r.getByTestId('vm-condition')).toHaveCount(Object.keys(o.conditions).length);
        await expect(r.getByTestId('vm-name')).toHaveAttribute('dir', 'auto');
        // Promote for current, unpromoted VMs; the promoted one links its device
        if (o.device) {
          await expect(r.getByTestId('vm-promote')).toHaveCount(0);
          await expect(r.getByTestId('vm-device')).toHaveAttribute('href', `/devices/${o.device.id}`);
        } else await expect(r.getByTestId('vm-promote')).toHaveCount(1);
      }
      await expect(page.locator('td[data-col="tags"]')).toHaveCount(0); // hidden by default
      expect(errors).toEqual([]);
      await page.context().close();
    });
  }

  test('filters: each one → the contract query and exactly the server rows for it (en, 1280)', async ({ browser }) => {
    test.setTimeout(180_000);
    const { page, queries, errors, prefFailures } = await open(browser);
    await gotoList(page);
    const live = await serverNames();
    await expect.poll(() => rowNames(page)).toEqual(live);
    const clear = async () => {
      await page.getByTestId('vm-filter-clear').click();
      await expect.poll(() => rowNames(page)).toEqual(live);
    };
    const expectRows = async (params: Record<string, string>) => {
      const want = await serverNames(params);
      if (want.length) await expect.poll(() => rowNames(page)).toEqual(want);
      else await expect(page.getByTestId('vm-empty')).toHaveAttribute('data-filtered', 'true');
      return want;
    };

    // power (chip with its facet) → power=off
    await expect(powerChip(page, tr('infra.s1.power.off'))).toContainText('1');
    await powerChip(page, tr('infra.s1.power.off')).click();
    await expectQuery(queries, 'power', 'off');
    expect(await expectRows({ power: 'off' })).toEqual([A.off]);
    await clear();

    // condition: any (whatever the server flags on vcsim's VMs)
    await page.getByTestId('vm-filter-condition').selectOption('any');
    await expectQuery(queries, 'condition', 'any');
    await expectRows({ condition: 'any' });
    await clear();

    // promoted yes / no
    await page.getByTestId('vm-filter-promoted').selectOption('true');
    await expectQuery(queries, 'promoted', 'true');
    expect(await expectRows({ promoted: 'true' })).toEqual([A.promoted]);
    await page.getByTestId('vm-filter-promoted').selectOption('false');
    await expectQuery(queries, 'promoted', 'false');
    expect(await expectRows({ promoted: 'false' })).not.toContain(A.promoted);
    await clear();

    // search → q (not stored)
    await page.getByTestId('vm-search').fill('C0_RP0');
    await expectQuery(queries, 'q', 'C0_RP0');
    expect(await expectRows({ q: 'C0_RP0' })).toEqual(['DC0_C0_RP0_VM0', 'DC0_C0_RP0_VM1']);
    await clear();
    await expect(page.getByTestId('vm-search')).toHaveValue('');

    // more filters: status, folder prefix, exact tag, host / cluster typeahead
    await page.getByTestId('vm-filter-more').click();
    await expect(page.getByTestId('vm-filters-more')).toBeVisible();
    await page.getByTestId('vm-filter-status').selectOption('up');
    await expectQuery(queries, 'status', 'up');
    await expectRows({ status: 'up' });
    await clear();
    if (!(await page.getByTestId('vm-filters-more').isVisible())) await page.getByTestId('vm-filter-more').click();
    if (A.folder) {
      await page.getByTestId('vm-filter-folder').fill(A.folder);
      await expectQuery(queries, 'folder', A.folder);
      await expectRows({ folder: A.folder });
      await page.getByTestId('vm-filter-folder').fill('');
      await expect.poll(() => rowNames(page)).toEqual(live);
    } else test.info().annotations.push({ type: 'note', description: 'vcsim VMs carry no folder_path: folder filter not exercised' });
    await page.getByTestId('vm-filter-tag').fill('qa-no-such-tag');
    await expectQuery(queries, 'tag', 'qa-no-such-tag');
    await expect(page.getByTestId('vm-empty')).toHaveAttribute('data-filtered', 'true');
    await page.getByTestId('vm-filter-tag').fill('');
    await expect.poll(() => rowNames(page)).toEqual(live);

    // host typeahead: type=host, q, limit within 1..infra_object_picker_max; picking a host also picks its vCenter
    const vm1 = (await serverItems({ q: 'DC0_C0_RP0_VM1' }))[0];
    const host = page.getByTestId('vm-filter-host');
    await host.click();
    await host.fill('DC0_C0');
    await expect.poll(() => queries.filter((q) => q.get('type') === 'host' && q.get('q') === 'DC0_C0').length).toBeGreaterThan(0);
    const hq = queries.filter((q) => q.get('type') === 'host' && q.get('q') === 'DC0_C0').pop()!;
    expect(Number(hq.get('limit'))).toBeGreaterThanOrEqual(1);
    expect(Number(hq.get('limit'))).toBeLessThanOrEqual(50);
    await expect(page.getByTestId('vm-filter-host-option')).toHaveCount(3); // the cluster's three hosts
    await page.getByTestId('vm-filter-host-option').filter({ hasText: vm1.host.name }).click();
    await expectQuery(queries, 'host', vm1.host.ref);
    expect(last(queries).get('binding_id')).toBe(String(A.binding));
    expect(await expectRows({ host: vm1.host.ref, binding_id: String(A.binding) })).toContain('DC0_C0_RP0_VM1');
    await expect(host).toHaveValue(vm1.host.name); // shown by name, sent by ref
    await page.getByTestId('vm-filter-host-clear').click();
    await clear();
    if (!(await page.getByTestId('vm-filters-more').isVisible())) await page.getByTestId('vm-filter-more').click();
    const cluster = page.getByTestId('vm-filter-cluster');
    await cluster.click();
    await cluster.fill(vm1.cluster.name);
    await page.getByTestId('vm-filter-cluster-option').filter({ hasText: vm1.cluster.name }).click();
    await expectQuery(queries, 'cluster', vm1.cluster.ref);
    expect(await expectRows({ cluster: vm1.cluster.ref, binding_id: String(A.binding) })).toEqual(['DC0_C0_RP0_VM0', 'DC0_C0_RP0_VM1']);
    await clear();

    // sort: a header click → sort / dir of the API, again → desc
    await page.getByTestId('vm-sort-host').click();
    await expectQuery(queries, 'sort', 'host');
    expect(last(queries).get('dir')).toBe('asc');
    await expect.poll(() => rowNames(page)).toEqual(await serverNames({ sort: 'host', dir: 'asc' }));
    await page.getByTestId('vm-sort-host').click();
    await expectQuery(queries, 'dir', 'desc');
    await expect.poll(() => rowNames(page)).toEqual(await serverNames({ sort: 'host', dir: 'desc' }));

    expect(prefFailures, 'every filter combination saved (S1-07b validator)').toEqual([]);
    expect(errors).toEqual([]);
    await page.context().close();
  });

  for (const lang of ['en', 'he'] as const) {
    test(`removed in vCenter: hide / include / only — greyed, marked, never promotable — ${lang}`, async ({ browser }) => {
      const { page, queries, errors } = await open(browser, { lang });
      await gotoList(page);
      const live = await serverNames();
      await expect.poll(() => rowNames(page)).toEqual(live);
      const seg = page.getByTestId('vm-filter-removed');
      await seg.getByRole('tab', { name: tr('infra.s1.f.removedYes', {}, lang) }).click();
      await expectQuery(queries, 'removed', 'include');
      await expect.poll(() => rowNames(page)).toEqual(await serverNames({ removed: 'include' }));
      const removedRows = page.locator('[data-testid="vm-row"][data-removed]');
      await expect(removedRows).toHaveCount(1);
      await expect(removedRows.getByTestId('vm-name')).toHaveText(A.removed);
      await expect(removedRows.getByTestId('vm-removed')).toHaveText(tr('infra.s1.removed', {}, lang));
      await expect(removedRows.getByTestId('vm-promote')).toHaveCount(0);
      await expect(removedRows.getByTestId('vm-select')).toHaveCount(0);
      await seg.getByRole('tab', { name: tr('infra.s1.f.removedOnly', {}, lang) }).click();
      await expectQuery(queries, 'removed', 'only');
      await expect.poll(() => rowNames(page)).toEqual([A.removed]);
      await expect(page.locator('[data-testid="vm-row"]:not([data-removed])')).toHaveCount(0);
      await seg.getByRole('tab', { name: tr('infra.s1.f.removedNo', {}, lang) }).click();
      await expect.poll(() => rowNames(page)).toEqual(live); // `hide`: the default, never sent
      expect(vmQueries(queries).every((q) => q.get('removed') !== 'hide')).toBe(true);
      await expect(removedRows).toHaveCount(0);
      expect(errors).toEqual([]);
      await page.context().close();
    });
  }

  test('infra.vms.view: every filter but the search, the sort and hidden columns survive a reload (real server)', async ({ browser }) => {
    const { page, queries, errors, prefFailures } = await open(browser);
    await gotoList(page);
    await expect.poll(() => rowNames(page)).toEqual(await serverNames());
    await powerChip(page, tr('infra.s1.power.on')).click();
    await page.getByTestId('vm-filter-removed').getByRole('tab', { name: tr('infra.s1.f.removedYes') }).click();
    await page.getByTestId('vm-filter-more').click();
    await page.getByTestId('vm-filter-status').selectOption('up');
    await expectQuery(queries, 'status', 'up');
    await page.getByTestId('vm-sort-host').click();
    await expectQuery(queries, 'sort', 'host');
    await page.getByRole('button', { name: tr('tableCols.columns') }).click();
    await page.getByTestId('vm-columns').locator('[data-testid="columns-menu-row"][data-col="ip"]').getByRole('checkbox').uncheck();
    await page.keyboard.press('Escape');
    await expect(page.locator('td[data-col="ip"]')).toHaveCount(0);
    await page.getByTestId('vm-search').fill('VM');
    await expectQuery(queries, 'q', 'VM');

    const want = {
      filters: { power: ['on'], removed: 'include', status: 'up' },
      sort: { field: 'host', dir: 'asc' },
      hidden: expect.arrayContaining(['ip', 'source', 'folder', 'tags', 'first_seen', 'deleted_at']),
    };
    await expect.poll(() => storedView(page), { timeout: 10_000 }).toEqual(want);
    expect(JSON.stringify(await storedView(page))).not.toContain('"VM"'); // the search is never stored
    expect(prefFailures, 'shape accepted by the S1-07b validator').toEqual([]);

    const before = vmQueries(queries).length;
    await page.reload();
    await expect(page.getByTestId('vm-list-page')).toBeVisible();
    await expect.poll(() => vmQueries(queries).length).toBeGreaterThan(before);
    expect(Object.fromEntries(vmQueries(queries)[before])).toEqual({
      type: 'vm', power: 'on', status: 'up', removed: 'include', sort: 'host', dir: 'asc', limit: '200', facets: 'true',
    });
    await expect(page.getByTestId('vm-search')).toHaveValue('');
    await expect(page.locator('td[data-col="ip"]')).toHaveCount(0);
    await expect.poll(() => rowNames(page)).toEqual(await serverNames({ power: 'on', status: 'up', removed: 'include', sort: 'host', dir: 'asc' }));
    await page.getByTestId('vm-filter-clear').click();
    await expect.poll(async () => ((await storedView(page)) as any)?.filters).toBeUndefined();
    expect(prefFailures).toEqual([]);
    expect(errors).toEqual([]);
    await page.context().close();
  });

  for (const lang of ['en', 'he'] as const) {
    test(`phone 390: cards, folded filters, removed cards, no horizontal scroll — ${lang}`, async ({ browser }) => {
      const { page, queries, errors } = await open(browser, { width: 390, lang });
      await gotoList(page);
      await expect(page.getByTestId('vm-table')).toHaveCount(0);
      const items = await serverItems();
      await expect.poll(() => cardNames(page)).toEqual(items.map((o) => o.name));
      for (const o of items) {
        const card = page.getByTestId('vm-card').filter({ has: page.getByTestId('vm-name').getByText(o.name, { exact: true }) });
        await expect(card.getByTestId('vm-power')).toHaveText(tr(`infra.s1.power.${o.attributes.power}`, {}, lang));
        if (o.host) await expect(card).toContainText(o.host.name);
        await expect(card.getByTestId('vm-condition')).toHaveCount(Math.min(1, Object.keys(o.conditions).length));
        await expect(card.getByTestId(o.device ? 'vm-device' : 'vm-promote')).toBeVisible();
      }
      await expect(page.getByTestId('vm-filter-power')).toHaveCount(0);
      const toggle = page.getByTestId('vm-filter-toggle');
      await expect(toggle).toHaveAttribute('aria-expanded', 'false');
      await toggle.click();
      await page.getByTestId('vm-filter-removed').getByRole('tab', { name: tr('infra.s1.f.removedOnly', {}, lang) }).click();
      await expectQuery(queries, 'removed', 'only');
      await expect(toggle).toContainText('1');
      await expect.poll(() => cardNames(page)).toEqual([A.removed]);
      const c = page.getByTestId('vm-card');
      await expect(c).toHaveAttribute('data-removed', 'true');
      await expect(c.getByTestId('vm-removed')).toHaveText(tr('infra.s1.removed', {}, lang));
      await expect(c.getByTestId('vm-promote')).toHaveCount(0);
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
      expect(overflow, 'no horizontal page scroll at 390 px').toBeLessThanOrEqual(0);
      expect(errors).toEqual([]);
      await page.context().close();
    });
  }

  // vCenter B (450 VMs): bound in the first of the two tests below, stopped in the second
  let simB: Vcsim | null = null;
  let bBinding = 0;
  let maxRows: number | undefined;
  test.afterAll(async () => {
    simB?.stop();
    if (maxRows !== undefined) await admin.put('/api/settings', { infra_view_max_rows: maxRows }).catch(() => undefined);
    if (bBinding) await admin.call('DELETE', `/api/bindings/${bBinding}?sensors=delete&devices=delete`, undefined, [204, 404]).catch(() => undefined);
  });

  test('two vCenters: source filter, 450 VMs paged by keyset, windowed rows, capped total', async ({ browser }) => {
    test.setTimeout(420_000);
    simB = await startVcsim({ version: 'default', shim: 'read_only', about: '8.0.3', args: ['-vm', '450', '-host', '2', '-standalone-host', '0'] });
    maxRows = (await admin.get('/api/settings')).infra_view_max_rows;
    const vcB = await vcenterDevice(admin, simB, await defaultGroupId(admin), 'qa-i16-vc-b');
    bBinding = (await admin.post(`/api/devices/${vcB.id}/bindings`, { template_id: 'vmware_vcenter', dry_run: false })).id;
    await waitInventory(admin, bBinding, 2);
    await expect.poll(async () => (await admin.get(`/api/infra/objects?binding_id=${bBinding}&limit=25`)).total, { timeout: 120_000, intervals: [2000] }).toBe(450);

    const { page, queries, errors } = await open(browser);
    await gotoList(page);
    // the source filter appears with two vCenters
    await page.getByTestId('vm-filter-source').selectOption(String(A.binding));
    await expectQuery(queries, 'binding_id', String(A.binding));
    await expect.poll(() => rowNames(page)).toEqual(await serverNames({ binding_id: String(A.binding) }));
    await page.getByTestId('vm-filter-source').selectOption(String(bBinding));
    await expectQuery(queries, 'binding_id', String(bBinding));
    await expect(page.getByTestId('vm-total')).toHaveText(tr('infra.s1.vms.total', { count: 450, n: '450' }));
    // windowed rows, keyset paging as the window nears the end; facets on the first page only
    expect(await page.getByTestId('vm-row').count(), 'windowed: far fewer rows than loaded').toBeLessThan(80);
    const scroller = page.getByTestId('vm-table-scroll');
    const lastName = (await admin.get(`/api/infra/objects?binding_id=${bBinding}&sort=name&dir=desc&limit=25`)).items[0].name;
    await expect
      .poll(async () => {
        await scroller.evaluate((el) => el.scrollTo(0, el.scrollHeight));
        return page.getByTestId('vm-row').getByTestId('vm-name').last().textContent();
      }, { timeout: 60_000 })
      .toBe(lastName);
    const paged = vmQueries(queries).filter((q) => q.get('binding_id') === String(bBinding) && q.get('cursor'));
    expect(paged.length, 'two further pages of 200').toBe(2);
    expect(new Set(paged.map((q) => q.get('cursor'))).size).toBe(2);
    for (const q of paged) expect(q.get('facets')).toBeNull();
    expect(await page.getByTestId('vm-row').count()).toBeLessThan(80);

    // the total is capped by infra_view_max_rows ("more than N")
    await admin.put('/api/settings', { infra_view_max_rows: 100 });
    await page.reload();
    await expect(page.getByTestId('vm-total')).toHaveAttribute('data-capped', 'true');
    await expect(page.getByTestId('vm-total')).toHaveText(tr('infra.s1.vms.capped', { n: '100' }));
    await admin.put('/api/settings', { infra_view_max_rows: maxRows });
    expect(errors).toEqual([]);
    await page.context().close();
  });

  test('a vCenter that stops answering: its source goes stale, the banner shows', async ({ browser }) => {
    // QA defect (reported): once a vSphere session is open, a vCenter that goes away fails the job with a raw
    // OSError (BrokenPipeError from mirror.poll) that VsphereSession.prepare_job does not turn into a
    // CollectFailure; the collector logs it and drops the job, so the collection state stays `ok` and the
    // objects page is never stale. Remove test.fail() when fixed.
    test.fail(true, 'vSphere collection state stays ok when the vCenter goes away (QA defect)');
    test.setTimeout(240_000);
    test.skip(!simB || !bBinding, 'vCenter B was not bound');
    simB!.stop();
    await expect.poll(async () => (await admin.get(`/api/infra/objects?binding_id=${bBinding}&limit=25`)).stale, { timeout: 150_000, intervals: [3000] }).toBe(true);
    const { page, errors } = await open(browser);
    await gotoList(page);
    await expect(page.getByTestId('vm-stale')).toBeVisible();
    await expect(page.getByTestId('vm-stale')).toHaveText(tr('infra.s1.vms.staleBody'));
    expect(errors).toEqual([]);
    await page.context().close();
  });
});
