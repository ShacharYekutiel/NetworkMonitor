// [1.9] owner round §4 — VM templates counted and listed apart from VMs (the owner's vCenter: the card said 213
// VMs; vSphere has 205 VMs and 6 templates). Real backend + vcsim (skipped without the vcsim binary): one VM of the
// saved 8.0.3 model is powered off and marked as a template in vCenter before the bind (MarkAsTemplate,
// tests/sim/vcsim/vimctl.py `mark-template`).
//
// Covered (en / he, 1280): the vCenter card counts the template apart ("N templates", VMs without it), the VM list
// by default shows VMs only (no `vm_kind` sent: the server default, the card's count), "Templates" sends
// `vm_kind=template` and shows exactly the template with its "Template" mark, "All" shows both; the segments carry
// the `vm_kind` facet counts.
import { expect, test, type Browser, type Page } from '@playwright/test';
import { ADMIN, Api, BASE_URL, apiAs, defaultGroupId, loginViaApi, setPrefs } from '../lib/helpers';
import { publicFeatures, restoreAccount, saveAccount, setFeatures, setLook, tr, type AccountState } from '../lib/dash';
import { VCSIM_SKIP, startVcsim, vcenterDevice, vcsimAvailable, vim, waitInventory, type Vcsim } from '../lib/vcsim';

test.describe.configure({ mode: 'serial' });

type Lang = 'en' | 'he';
const TPL = 'DC0_H0_VM1';
let admin: Api;
let was: boolean | undefined;
let state: AccountState | null = null;
let sim: Vcsim | null = null;
const A = { device: 0, binding: 0 };

async function names(params: Record<string, string>): Promise<string[]> {
  const q = new URLSearchParams({ type: 'vm', limit: '200', binding_id: String(A.binding), ...params });
  return (await admin.get(`/api/infra/objects?${q}`)).items.map((o: any) => o.name);
}

test.beforeAll(async () => {
  test.skip(!vcsimAvailable(), VCSIM_SKIP);
  test.setTimeout(300_000);
  admin = await apiAs();
  const f = await publicFeatures(admin);
  test.skip(!('infra_virtualization' in f), 'the backend does not register infra_virtualization');
  was = !!f.infra_virtualization;
  await setFeatures(admin, { infra_virtualization: true });
  // the list shows every vCenter's VMs: a vCenter another spec left behind goes first
  for (const s of (await admin.get('/api/infra/vsphere')).items)
    await admin.call('DELETE', `/api/bindings/${s.binding_id}?sensors=delete&devices=delete`, undefined, [204, 404]);
  sim = await startVcsim({ version: '8.0.3', shim: 'read_only' });
  // marked before the bind: the first full read sees it. vcsim's MarkAsTemplate sends no property-collector
  // update, so a VM marked after the first read is seen only at the next full re-read (≥ 1 h)
  vim(sim, 'poweroff', TPL);
  vim(sim, 'mark-template', TPL);
  const vc = await vcenterDevice(admin, sim, await defaultGroupId(admin), 'qa-i43-vc');
  A.device = vc.id;
  A.binding = (await admin.post(`/api/devices/${vc.id}/bindings`, { template_id: 'vmware_vcenter', dry_run: false })).id;
  await waitInventory(admin, A.binding);
  await expect
    .poll(async () => (await names({ vm_kind: 'template' })).join(), { timeout: 120_000, intervals: [2000], message: 'the template in the inventory' })
    .toBe(TPL);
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
  sim?.stop();
});

async function open(browser: Browser, lang: Lang): Promise<{ page: Page; queries: URLSearchParams[]; errors: string[] }> {
  const ctx = await browser.newContext({ baseURL: BASE_URL, viewport: { width: 1280, height: 1400 } });
  const page = await ctx.newPage();
  const errors: string[] = [];
  const queries: URLSearchParams[] = [];
  page.on('pageerror', (e) => errors.push(e.message));
  page.on('request', (r) => {
    const u = new URL(r.url());
    if (u.pathname === '/api/infra/objects' && (u.searchParams.get('type') ?? 'vm') === 'vm') queries.push(u.searchParams);
  });
  await loginViaApi(page, ADMIN, '/', { keepPrefs: true });
  if (!state) state = await saveAccount(page);
  await setPrefs(page, { 'infra.vms.view': null });
  await setLook(page, lang, 'light');
  return { page, queries, errors };
}

const rowNames = (page: Page) => page.getByTestId('vm-row').getByTestId('vm-name').allTextContents();
const lastQuery = (qs: URLSearchParams[]) => qs[qs.length - 1];

for (const lang of ['en', 'he'] as const) {
  test(`card: templates apart from VMs; list: VMs by default, Templates / All — ${lang}`, async ({ browser }) => {
    test.setTimeout(120_000);
    const { page, queries, errors } = await open(browser, lang);

    // the card: the server's counts, the template beside the VMs
    const c = (await admin.get(`/api/infra/vsphere/${A.binding}`)).counts;
    expect(c.template).toBe(1);
    expect(c.removed_template).toBe(0);
    await page.goto(`/devices/${A.device}`);
    const counts = page.getByTestId('vc-counts');
    await expect(counts).toHaveText(
      tr(
        'infra.s1.card.counts',
        {
          vm: String(c.vm),
          promoted: String(c.promoted_vm),
          removed: String(c.removed_vm),
          template: '1',
          removedTemplate: '0',
          host: String(c.host),
          cluster: String(c.cluster),
          datastore: String(c.datastore),
        },
        lang,
      ),
    );

    // the list: VMs only by default (as the card counts), no vm_kind sent
    const vms = await names({});
    expect(vms).not.toContain(TPL);
    expect(vms.length).toBe(c.vm);
    await page.goto('/infra/vms');
    await expect(page.getByTestId('vm-list-page')).toBeVisible();
    await expect.poll(() => rowNames(page)).toEqual(vms);
    expect(lastQuery(queries).get('vm_kind')).toBeNull();
    await expect(page.getByTestId('vm-template')).toHaveCount(0);

    const kind = page.getByTestId('vm-filter-kind');
    const tab = (k: 'Vm' | 'Template' | 'All') => kind.getByRole('tab', { name: new RegExp(`^${tr(`infra.s1.f.kind${k}`, {}, lang)}`) });
    // the facet counts on the segments
    await expect(tab('Vm')).toHaveText(`${tr('infra.s1.f.kindVm', {}, lang)}${vms.length}`);
    await expect(tab('Template')).toHaveText(`${tr('infra.s1.f.kindTemplate', {}, lang)}1`);
    await expect(tab('All')).toHaveText(`${tr('infra.s1.f.kindAll', {}, lang)}${vms.length + 1}`);

    await tab('Template').click();
    await expect.poll(() => lastQuery(queries).get('vm_kind')).toBe('template');
    await expect.poll(() => rowNames(page)).toEqual([TPL]);
    await expect(page.getByTestId('vm-template')).toHaveText(tr('infra.s1.template', {}, lang));
    await expect(page.getByTestId('vm-promote')).toHaveCount(0); // a template is never promoted

    await tab('All').click();
    await expect.poll(() => lastQuery(queries).get('vm_kind')).toBe('all');
    await expect.poll(() => rowNames(page)).toEqual(await names({ vm_kind: 'all' }));
    await expect(page.getByTestId('vm-template')).toHaveCount(1);

    expect(errors).toEqual([]);
    await page.context().close();
  });
}
