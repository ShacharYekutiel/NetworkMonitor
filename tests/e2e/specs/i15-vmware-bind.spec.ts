// [infra-S1] i15 — binding a vCenter in the UI (architecture § IT.6.13 S1-Q2 / S1-F2; api.md § [infra-S1]
// `BindingPreview.vsphere` and the apply body; owner decisions 2 (hosts become devices after a preview) and 4
// (an over-privileged account collects nothing until an admin accepts the risk)).
//
// Real backend + vcsim (tests/sim/vcsim: 8.0.3 saved model behind the privilege shim; skipped without the
// vcsim binary). On a vCenter service device's Templates tab, "Bind" → vmware_vcenter → preview:
// - read-only account (he / en, 1280 / 390): version and inventory counts as the server's dry run, the
//   privilege report "Read-only" and no accept step; hosts: "add now" on, Apply disabled until a group is chosen,
//   per-host choice (one host skipped → the summary counts), a condition switched off → after Apply exactly the
//   three chosen hosts are devices in that group, the skipped one is not, the condition is stored off;
// - over-privileged account (shim `excess`; he / en): the report lists the four privileges, the accept step says
//   "the binding is created blocked" until checked; hosts "not now"; Apply without the acceptance → the source is
//   blocked, no host device created;
// - accepted, but the privileges change between preview and Apply (shim `excess_plus`) → 409
//   privileges_changed: the dialog says so, the preview is read again (five privileges), the acceptance is reset;
//   accepting again → bound, collecting, the acceptance recorded.
// Each test unbinds with `devices=delete` and deletes its vCenter device.
import { expect, test, type Browser, type Page } from '@playwright/test';
import { ADMIN, Api, BASE_URL, apiAs, defaultGroupId, loginViaApi, uid, openServiceBind } from '../lib/helpers';
import { publicFeatures, restoreAccount, saveAccount, setFeatures, setLook, tr, type AccountState } from '../lib/dash';
import { VCSIM_SKIP, shimProfile, startVcsim, vcenterDevice, vcsimAvailable, type Vcsim } from '../lib/vcsim';

test.describe.configure({ mode: 'serial' });

type Lang = 'en' | 'he';
let admin: Api;
let sim: Vcsim | null = null;
let was: boolean | undefined;
let state: AccountState | null = null;
let root = 0;
let hostGroup = { id: 0, name: '' };

test.beforeAll(async () => {
  test.setTimeout(240_000);
  test.skip(!vcsimAvailable(), VCSIM_SKIP);
  admin = await apiAs();
  const f = await publicFeatures(admin);
  test.skip(!('infra_virtualization' in f), 'the backend does not register infra_virtualization');
  was = !!f.infra_virtualization;
  await setFeatures(admin, { infra_virtualization: true });
  sim = await startVcsim({ version: '8.0.3', shim: 'read_only' });
  root = await defaultGroupId(admin);
  const name = uid('qa-i15-esxi');
  hostGroup = { id: (await admin.post('/api/groups', { name, parent_id: root })).id, name };
});

test.afterAll(async ({ browser }) => {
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
  const ctx = await browser.newContext({ baseURL: BASE_URL, viewport: { width, height: 1000 } });
  const page = await ctx.newPage();
  const errors: string[] = [];
  page.on('pageerror', (e) => errors.push(e.message));
  await loginViaApi(page, ADMIN, '/', { keepPrefs: true });
  if (!state) state = await saveAccount(page);
  await setLook(page, lang, 'light');
  return { page, errors };
}

/** Opens the bind dialog for vmware_vcenter and runs the preview. */
async function preview(page: Page, device: number) {
  await page.goto(`/devices/${device}?tab=bindings`);
  await openServiceBind(page, 'vmware_vcenter'); // [1.11 stage B] the one Templates entry point
  const dlg = page.getByTestId('bind-dialog');
  await dlg.getByTestId('bind-template').selectOption('vmware_vcenter');
  await dlg.getByTestId('bind-preview-run').click();
  await expect(dlg.getByTestId('vs-bind')).toBeVisible({ timeout: 60_000 });
  return dlg;
}

async function bindingOf(device: number): Promise<number | null> {
  const b = (await admin.get(`/api/devices/${device}/bindings`)).items.find((x: any) => x.template_id === 'vmware_vcenter');
  return b ? b.id : null;
}

async function cleanup(device: number): Promise<void> {
  const b = await bindingOf(device).catch(() => null);
  if (b) await admin.call('DELETE', `/api/bindings/${b}?sensors=delete&devices=delete`, undefined, [204, 404]);
  await admin.del(`/api/devices/${device}`).catch(() => undefined);
}

// ------------------------------------------------------------------------------------------------ read-only
for (const [lang, width] of [['en', 1280], ['he', 390], ['he', 1280], ['en', 390]] as const) {
  test(`read-only account: preview, host choices, a condition off, apply — ${lang}, ${width} px`, async ({ browser }) => {
    test.setTimeout(180_000);
    await shimProfile(sim!, 'read_only');
    const vc = await vcenterDevice(admin, sim!, root, 'qa-i15-vc');
    try {
      // what the server's dry run says (nothing stored): the dialog must show the same
      const dry = (await admin.post(`/api/devices/${vc.id}/bindings`, { template_id: 'vmware_vcenter', dry_run: true })).vsphere;
      expect(dry, 'the preview has its vsphere block').toBeTruthy();
      const { page, errors } = await open(browser, lang, width);
      const dlg = await preview(page, vc.id);
      await expect(dlg.getByTestId('vs-bind-about')).toContainText('8.0.3');
      const n = (x: number) => new Intl.NumberFormat(lang === 'he' ? 'he-IL' : 'en-US').format(x);
      await expect(dlg.getByTestId('vs-bind-inventory')).toHaveText(
        tr('infra.s1.bind.inventory', { vm: n(dry.inventory.vm), template: n(dry.inventory.template), host: n(dry.inventory.host), cluster: n(dry.inventory.cluster), datastore: n(dry.inventory.datastore) }, lang),
      );
      await expect(dlg.getByTestId('vs-priv-state')).toContainText(tr('infra.s1.priv.state.read_only', {}, lang));
      await expect(dlg.getByTestId('vs-bind-accept')).toHaveCount(0);
      // hosts: proposed now; a group is required before Apply
      const hosts = dlg.getByTestId('vs-bind-host');
      await expect(hosts).toHaveCount(4);
      await expect(dlg.getByTestId('bind-apply')).toBeDisabled();
      await expect(dlg.getByTestId('vs-bind-hosts')).toContainText(tr('infra.s1.bind.hosts.groupRequired', {}, lang));
      await dlg.getByTestId('vs-bind-group').locator('select').selectOption({ label: hostGroup.name });
      await expect(dlg.getByTestId('bind-apply')).toBeEnabled();
      // skip one host
      const skipped = await hosts.first().getAttribute('data-ref');
      await hosts.first().getByTestId('vs-bind-host-choice').selectOption('skip');
      await expect(hosts.first()).toHaveAttribute('data-choice', 'skip');
      await expect(dlg.getByTestId('vs-bind-host-summary')).toHaveText(tr('infra.s1.bind.hosts.summary', { create: n(3), link: n(0), total: n(4) }, lang));
      // conditions: one per shipped condition with its count; switch snapshot_age off
      await expect(dlg.getByTestId('vs-bind-condition')).toHaveCount(dry.conditions.length);
      const snap = dlg.locator('[data-testid="vs-bind-condition"][data-condition="snapshot_age"]').getByRole('switch');
      await expect(snap).toBeChecked();
      await snap.click();
      await expect(snap).not.toBeChecked();
      // apply
      await dlg.getByTestId('bind-apply').click();
      await expect(dlg).toHaveCount(0, { timeout: 30_000 });
      await expect(page.getByTestId('binding-row')).toHaveCount(1);
      const b = (await bindingOf(vc.id))!;
      // exactly the three chosen hosts become devices in that group; the skipped one does not
      await expect
        .poll(async () => (await admin.get(`/api/infra/vsphere/${b}/hosts/preview`)).items.filter((i: any) => i.device_id !== null).length, { timeout: 120_000, intervals: [2000] })
        .toBe(3);
      const items = (await admin.get(`/api/infra/vsphere/${b}/hosts/preview`)).items;
      expect(items.find((i: any) => i.ref === skipped).device_id).toBeNull();
      for (const i of items.filter((x: any) => x.device_id !== null)) expect((await admin.get(`/api/devices/${i.device_id}`)).group_id).toBe(hostGroup.id);
      const conds = (await admin.get(`/api/infra/vsphere/${b}/conditions`)).items;
      expect(conds.find((c: any) => c.condition === 'snapshot_age').enabled).toBe(false);
      expect(conds.filter((c: any) => c.condition !== 'snapshot_age').every((c: any) => c.enabled)).toBe(true);
      expect(errors).toEqual([]);
      await page.context().close();
    } finally {
      await cleanup(vc.id);
    }
  });
}

// ------------------------------------------------------------------------------------------------ over-privileged
for (const [lang, width] of [['en', 1280], ['he', 390]] as const) {
  test(`over-privileged account: accept step; applied without it → bound blocked — ${lang}, ${width} px`, async ({ browser }) => {
    test.setTimeout(180_000);
    await shimProfile(sim!, 'excess');
    const vc = await vcenterDevice(admin, sim!, root, 'qa-i15-vc');
    try {
      const { page, errors } = await open(browser, lang, width);
      const dlg = await preview(page, vc.id);
      await expect(dlg.getByTestId('vs-priv-state')).toContainText(tr('infra.s1.priv.state.excess', {}, lang));
      await expect(dlg.getByTestId('vs-priv-item')).toHaveCount(4);
      const accept = dlg.getByTestId('vs-bind-accept');
      await expect(accept).toContainText(tr('infra.s1.bind.accept.title', {}, lang));
      await expect(accept.getByTestId('vs-bind-blocked-note')).toHaveText(tr('infra.s1.bind.accept.blockedNote', {}, lang));
      await expect(accept.getByRole('checkbox', { name: tr('infra.s1.bind.accept.check', {}, lang) })).not.toBeChecked();
      // hosts not now: nothing is created
      await dlg.getByRole('checkbox', { name: tr('infra.s1.bind.hosts.now', {}, lang) }).uncheck();
      await expect(dlg.getByTestId('vs-bind-hosts-later')).toHaveText(tr('infra.s1.bind.hosts.later', {}, lang));
      await dlg.getByTestId('bind-apply').click();
      await expect(dlg).toHaveCount(0, { timeout: 30_000 });
      const b = (await bindingOf(vc.id))!;
      await expect
        .poll(async () => {
          const s = await admin.get(`/api/infra/vsphere/${b}`);
          return [s.privileges.state, s.privileges.blocking, s.risk.accepted];
        }, { timeout: 120_000, intervals: [2000] })
        .toEqual(['excess', true, false]);
      expect((await admin.get(`/api/infra/vsphere/${b}/hosts/preview`)).items.filter((i: any) => i.device_id !== null)).toEqual([]);
      expect(errors).toEqual([]);
      await page.context().close();
    } finally {
      await cleanup(vc.id);
    }
  });
}

test('accepted, then the privileges change before Apply → 409, preview read again, accept again → collecting', async ({ browser }) => {
  test.setTimeout(180_000);
  await shimProfile(sim!, 'excess');
  const vc = await vcenterDevice(admin, sim!, root, 'qa-i15-vc');
  try {
    const { page, errors } = await open(browser, 'en', 1280);
    const dlg = await preview(page, vc.id);
    const check = dlg.getByRole('checkbox', { name: tr('infra.s1.bind.accept.check') });
    await check.check();
    await expect(dlg.getByTestId('vs-bind-blocked-note')).toHaveCount(0);
    await dlg.getByRole('checkbox', { name: tr('infra.s1.bind.hosts.now') }).uncheck();
    // meanwhile the account gains Datastore.Delete
    await shimProfile(sim!, 'excess_plus');
    await dlg.getByTestId('bind-apply').click();
    await expect(dlg.getByTestId('vs-bind-priv-changed')).toBeAttached({ timeout: 60_000 });
    await expect(dlg).toContainText(tr('infra.s1.bind.accept.changed'));
    await expect(dlg.getByTestId('vs-priv-item')).toHaveCount(5);
    expect(await bindingOf(vc.id), 'nothing created by the refused apply').toBeNull();
    await expect(check).not.toBeChecked();
    await check.check();
    await dlg.getByRole('checkbox', { name: tr('infra.s1.bind.hosts.now') }).uncheck();
    await dlg.getByTestId('bind-apply').click();
    await expect(dlg).toHaveCount(0, { timeout: 30_000 });
    const b = (await bindingOf(vc.id))!;
    await expect
      .poll(async () => {
        const s = await admin.get(`/api/infra/vsphere/${b}`);
        return [s.privileges.state, s.privileges.blocking, s.risk.accepted, s.risk.current];
      }, { timeout: 120_000, intervals: [2000] })
      .toEqual(['excess', false, true, true]);
    await expect.poll(async () => (await admin.get(`/api/infra/vsphere/${b}`)).collection?.state ?? null, { timeout: 120_000, intervals: [2000] }).toBe('ok');
    expect(errors).toEqual([]);
    await page.context().close();
  } finally {
    await cleanup(vc.id);
    await shimProfile(sim!, 'read_only');
  }
});
