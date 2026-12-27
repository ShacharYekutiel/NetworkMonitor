// [infra-S1] i14 — VMware: network-only is today (architecture § IT.6.13 S1-Q2; data-model § [infra-S1] "OFF is today";
// api.md § [infra-S1] "Feature" and "Type changes"). [1.11 stage D] There is no area toggle any more (api.md
// § [1.11 stage D] "What is removed"): the 1.10 "every infra toggle OFF" state is now "infrastructure not in use" (no
// schema-2 link, no detached infra sensor). Then nothing of S1 is visible, in he / en at 1280 and 390 px:
// - the ☰ menu has no "Virtual machines" entry; `/infra/vms` is the feature-off page; no page makes an
//   /api/infra request;
// - the dependency editor offers today's three modes only — the device and group editors render exactly as the
//   1.8.0 SPA does against the same backend;
// - the maintenance page with a window renders as 1.8.0's (no follow-window label), the window JSON has no
//   `infra_follow`, a device JSON has no `infra_source` / `infra_warnings`;
// - the device page has no VMware card / source strip; Settings › Features has no virtualization switch (removed)
//   and no Protections / Limits; Connection profiles offer no `vSphere` kind (tab and new-profile form as 1.8.0's).
//   [1.11 stage D] removed: "the Templates page lists nothing VMware" (the service templates are listed on every
//   install, i01 STAGE_D_ADDITIONS templates-service); the 409 checks (see API below).
// Real backend, no vcsim. Restores every preference it changes and deletes what it creates.
import { expect, test, type Browser, type Page } from '@playwright/test';
import { ADMIN, Api, BASE_URL, apiAs, closeMenu, loginViaApi, menuNav, uid } from '../lib/helpers';
import { bodyDump, withoutHelpTips, fixtureInventory, infraInUse, restoreAccount, saveAccount, setLook, tr, useBaseSpa, type AccountState, type Fixture, withAwsSettingsTab, withOpsSettingsTab } from '../lib/dash';

test.describe.configure({ mode: 'serial' });

type Lang = 'en' | 'he';
const COMBOS: [Lang, number][] = [['en', 1280], ['he', 390], ['he', 1280], ['en', 390]];

let admin: Api;
let fx: Fixture | null = null;
let windowId = 0;
let state: AccountState | null = null;

test.beforeAll(async () => {
  admin = await apiAs();
  // [1.11 stage D] the fresh-install state is "not in use" (no area toggle to turn OFF any more)
  expect(await infraInUse(admin), 'precondition: network-only (no schema-2 link left by another spec)').toBe(false);
  fx = await fixtureInventory(admin, 'qa-i14');
  const w = await admin.post('/api/maintenance-windows', {
    name: uid('qa-i14 window'),
    scope: 'device',
    device_id: fx.deviceIds[0],
    kind: 'weekly',
    weekdays: [7],
    start_time: '02:00',
    duration_min: 60,
  });
  windowId = w.id;
});

test.afterAll(async ({ browser }) => {
  if (windowId) await admin.del(`/api/maintenance-windows/${windowId}`).catch(() => undefined);
  await fx?.cleanup();
  if (state) {
    const ctx = await browser.newContext({ baseURL: BASE_URL });
    const p = await ctx.newPage();
    await loginViaApi(p, ADMIN, '/', { keepPrefs: true });
    await restoreAccount(p, state);
    await ctx.close();
  }
});

/** An admin page in `lang` at `width`; records every /api/infra request the SPA makes. */
async function open(browser: Browser, lang: Lang, width: number, base = false): Promise<{ page: Page; infra: string[]; errors: string[] }> {
  const ctx = await browser.newContext({ baseURL: BASE_URL, viewport: { width, height: 900 }, locale: 'en-US', timezoneId: 'UTC' });
  const page = await ctx.newPage();
  const infra: string[] = [];
  const errors: string[] = [];
  page.on('pageerror', (e) => errors.push(e.message));
  page.on('request', (r) => {
    const p = new URL(r.url()).pathname;
    if (p.startsWith('/api/infra/')) infra.push(`${r.method()} ${p}`);
  });
  if (base) await useBaseSpa(page);
  await loginViaApi(page, ADMIN, '/', { keepPrefs: true });
  if (!state) state = await saveAccount(page);
  await setLook(page, lang, 'light');
  return { page, infra, errors };
}

// ------------------------------------------------------------------------------------------------ API
// [1.11 stage D] removed (behaviour that no longer exists by decision, api.md § [1.11 stage D] "What is removed"):
// "every [infra-S1] endpoint 409 feature_disabled {feature: infra_virtualization}" and "dependency mode 'infra'
// refused (409) on device create / patch, group patch and the bulk route" — no endpoint answers 409 with a removed
// area toggle any more, `dependency.mode = "infra"` is always available. Kept: what a network-only install's JSON
// carries.
test('API: network-only — no S1 keys in a network device / window / tree JSON', async () => {
  expect(await infraInUse(admin), 'network-only').toBe(false);
  const dev = fx!.deviceIds[0];
  const d = await admin.get(`/api/devices/${dev}`);
  expect(d.dependency?.mode ?? 'inherit', 'the device has no infra dependency').not.toBe('infra');
  // "present only when set": a network device carries no S1 key; a network window no infra_follow
  expect(d).not.toHaveProperty('infra_source');
  expect(d).not.toHaveProperty('infra_warnings');
  const w = await admin.get(`/api/maintenance-windows/${windowId}`);
  expect(w).not.toHaveProperty('infra_follow');
  const tree = await admin.ctx.get('/api/tree');
  if (tree.ok()) expect(JSON.stringify(await tree.json())).not.toMatch(/"infra_(source|warnings)"/);
});

// ------------------------------------------------------------------------------------------------ UI
for (const [lang, width] of COMBOS) {
  test(`UI: no S1 entry point anywhere — ${lang}, ${width} px`, async ({ browser }) => {
    const { page, infra, errors } = await open(browser, lang, width);
    // ☰ menu: no "Virtual machines"
    const nav = await menuNav(page);
    await expect(nav.locator('a[href="/infra/vms"]')).toHaveCount(0);
    await expect(nav).not.toContainText(tr('infra.s1.menu', {}, lang));
    await closeMenu(page);
    // the route itself: the feature-off page
    await page.goto('/infra/vms');
    await expect(page.getByTestId('vms-feature-off')).toContainText(tr('infra.s1.vms.off', {}, lang));
    await expect(page.getByTestId('vm-list-page')).toHaveCount(0);
    // a network device page: no VMware card, no source strip
    await page.goto(`/devices/${fx!.deviceIds[0]}`);
    await expect(page.locator('main h1')).toBeVisible();
    await page.waitForLoadState('networkidle');
    for (const id of ['vc-card', 'source-strip', 'source-gone', 'vsphere-section'])
      await expect(page.getByTestId(id), `device page: ${id}`).toHaveCount(0);
    // the dependency editor of the device: today's three modes, no infra option / hint
    await page.locator('main').getByRole('button', { name: tr('common.edit', {}, lang), exact: true }).first().click();
    const dlg = page.getByRole('dialog');
    await expect(dlg).toBeVisible();
    await expect(dlg.locator('input[name="dep-mode-device"]')).toHaveCount(3);
    await expect(dlg.getByTestId('dep-infra-hint')).toHaveCount(0);
    await expect(dlg.getByTestId('vsphere-section'), 'no vSphere credential section').toHaveCount(0);
    await page.keyboard.press('Escape');
    // Settings › Features: no virtualization switch ([1.11 stage D] removed); no protections / limits while not in use
    await page.goto('/settings?tab=features');
    await expect(page.getByTestId('infra-features')).toBeVisible();
    await expect(page.locator('[data-feature="infra_virtualization"]')).toHaveCount(0);
    await expect(page.getByTestId('infra-protections')).toHaveCount(0);
    await expect(page.getByTestId('infra-limits')).toHaveCount(0);
    await expect(page.locator('main')).not.toContainText(tr('infra.protect.name.infra_block_excess_privileges', {}, lang));
    // Connection profiles: no vSphere kind, neither as a filter nor in the new-profile form
    await page.goto('/settings?tab=connectionProfiles');
    await expect(page.getByRole('button', { name: tr('profiles.add', {}, lang) })).toBeVisible();
    await expect(page.locator('main')).not.toContainText(tr('profiles.kind.vsphere', {}, lang));
    await page.getByRole('button', { name: tr('profiles.add', {}, lang) }).click();
    const form = page.getByTestId('profile-form');
    await expect(form.getByTestId('profile-kind')).toBeVisible();
    await expect(form.getByTestId('profile-kind')).not.toContainText(tr('profiles.kind.vsphere', {}, lang));
    await page.keyboard.press('Escape');
    // [1.11 stage D] Templates: the VMware service templates are listed on every install (not asserted absent)
    // maintenance: no follow-window label
    await page.goto('/maintenance');
    await expect(page.locator('main h1')).toBeVisible();
    await page.waitForLoadState('networkidle');
    await expect(page.locator('main')).not.toContainText(tr('infra.s1.mw.label', {}, lang));
    expect(infra, 'no /api/infra request from any page while not in use').toEqual([]);
    expect(errors).toEqual([]);
    await page.context().close();
  });
}

// The 1.8.0 SPA (branch point with main) against the same backend and data renders the S1-touched editors and
// pages exactly as this build does while the feature is OFF — plus, by name, the always-on [ops] Settings tab
// (OPS_ADDITIONS settings-tab:operations in lib/dash.ts; architecture § 18) on the connection profiles page.
test('1.8.0 SPA vs this SPA: dependency editors, maintenance page, connection profiles are identical', async ({ browser }) => {
  test.setTimeout(600_000);
  const dumps = async (page: Page) => {
    const out: Record<string, string[]> = {};
    for (const [key, path] of [['device', `/devices/${fx!.deviceIds[0]}`], ['group', `/groups/${fx!.groupId}`]] as const) {
      await page.goto(path);
      await expect(page.locator('main h1')).toBeVisible();
      await page.locator('main').getByRole('button', { name: /^(Edit|עריכה)$/ }).first().click();
      const fs = page.getByRole('dialog').locator('fieldset').filter({ has: page.locator('input[type="radio"][name^="dep-mode-"]') });
      await expect(fs).toBeVisible();
      out[`${key} dependency editor`] = await bodyDump(page, [], `[role=dialog] fieldset:has(input[name^="dep-mode-"])`);
      await page.keyboard.press('Escape');
    }
    for (const [key, path] of [['maintenance', '/maintenance'], ['profiles', '/settings?tab=connectionProfiles']] as const) {
      await page.goto(path);
      await expect(page.locator('main h1')).toBeVisible();
      await page.waitForLoadState('networkidle');
      out[key] = await bodyDump(page);
    }
    return out;
  };
  for (const [lang, width] of [['en', 1280], ['he', 390]] as const) {
    const today = await open(browser, lang, width, true);
    const now = await open(browser, lang, width);
    let a: Record<string, string[]> = {};
    let b: Record<string, string[]> = {};
    for (let attempt = 0; attempt < 3; attempt++) {
      a = await dumps(today.page);
      // HELP_ADDITIONS help-tips: this build's (i) help buttons are removed from its side only
      b = Object.fromEntries(Object.entries(await dumps(now.page)).map(([k, v]) => [k, withoutHelpTips(v)]));
      a = { ...a, profiles: withAwsSettingsTab(withOpsSettingsTab(a.profiles, lang), lang) };
      if (JSON.stringify(a) === JSON.stringify(b)) break;
    }
    expect(Object.keys(b), `${lang} ${width}px: same dumps`).toEqual(Object.keys(a));
    for (const k of Object.keys(a)) expect(b[k], `${lang} ${width}px ${k}: as 1.8.0${k === 'profiles' ? ' + ops' : ''}`).toEqual(a[k]);
    expect(now.infra).toEqual([]);
    await today.page.context().close();
    await now.page.context().close();
  }
});

// [1.11 stage D] removed: "another infra area ON, virtualization OFF: no S1 Protections / Limits rows" (Lead's ruling
// S1-F8) — there is no per-area switch any more; once infrastructure is in use every area's rows are shown (i42).
