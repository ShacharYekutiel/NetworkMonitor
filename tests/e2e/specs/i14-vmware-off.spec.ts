// [infra-S1] i14 — VMware OFF is today (architecture § IT.6.13 S1-Q2; data-model § [infra-S1] "OFF is today";
// api.md § [infra-S1] "Feature" and "Type changes"). With `infra_virtualization` OFF (the default, every other
// infra toggle OFF too) nothing of S1 is visible or reachable, in he / en at 1280 and 390 px:
// - the ☰ menu has no "Virtual machines" entry; `/infra/vms` is the feature-off page; no page makes an
//   /api/infra request;
// - every [infra-S1] endpoint answers 409 feature_disabled {feature: infra_virtualization} (endpoints whose
//   task has not landed yet may still be 404 — listed in PENDING, which S1-Q2 empties);
// - dependency mode "infra" is refused (409) on device create / patch, group patch and the bulk route, and the
//   dependency editor offers today's three modes only — the device and group editors render exactly as the
//   1.8.0 SPA does against the same backend;
// - the maintenance page with a window renders as 1.8.0's (no follow-window label), the window JSON has no
//   `infra_follow`, a device JSON has no `infra_source` / `infra_warnings`;
// - the device page has no VMware card / source strip; Settings › Features shows the virtualization switch OFF
//   with no Protections / Limits rows; Connection profiles offer no `vSphere` kind (tab and new-profile form as
//   1.8.0's); the Templates page lists nothing VMware.
// Real backend, no vcsim. Restores every toggle / preference it changes and deletes what it creates.
import { expect, test, type Browser, type Page } from '@playwright/test';
import { ADMIN, Api, BASE_URL, apiAs, closeMenu, loginViaApi, menuNav, uid } from '../lib/helpers';
import {
  INFRA_FEATURES,
  bodyDump,
  withoutHelpTips,
  fixtureInventory,
  publicFeatures,
  restoreAccount,
  saveAccount,
  setFeatures,
  setLook,
  tr,
  useBaseSpa,
  type AccountState,
  type Fixture,
  withAwsSettingsTab,
  withOpsSettingsTab,
} from '../lib/dash';

test.describe.configure({ mode: 'serial' });

type Lang = 'en' | 'he';
const COMBOS: [Lang, number][] = [['en', 1280], ['he', 390], ['he', 1280], ['en', 390]];

let admin: Api;
let was: Record<string, boolean> = {};
let fx: Fixture | null = null;
let windowId = 0;
let state: AccountState | null = null;

test.beforeAll(async () => {
  admin = await apiAs();
  const f = await publicFeatures(admin);
  test.skip(!('infra_virtualization' in f), 'the backend does not register infra_virtualization');
  was = Object.fromEntries(INFRA_FEATURES.filter((n) => n in f).map((n) => [n, !!f[n]]));
  // every infra toggle OFF (the fresh-install state; restored afterwards)
  await setFeatures(admin, Object.fromEntries(Object.keys(was).map((n) => [n, false])));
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
  if (Object.keys(was).length) await setFeatures(admin, was);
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
const B = 999_999; // a binding / object / rule id that does not exist: the feature gate answers first
const S1_ENDPOINTS: [string, string, unknown?][] = [
  ['GET', '/api/infra/vsphere'],
  ['GET', `/api/infra/vsphere/${B}`],
  ['POST', `/api/infra/vsphere/${B}/privileges/check`],
  ['POST', `/api/infra/vsphere/${B}/privileges/accept`, { digest: '0'.repeat(64), confirm: 'accept_risk' }],
  ['DELETE', `/api/infra/vsphere/${B}/privileges/accept`],
  ['GET', `/api/infra/vsphere/${B}/hosts/preview`],
  ['POST', `/api/infra/vsphere/${B}/hosts/confirm`, { group_id: 1 }],
  ['GET', `/api/infra/vsphere/${B}/conditions`],
  ['PUT', `/api/infra/vsphere/${B}/conditions/snapshot_age`, { enabled: true }],
  ['GET', '/api/infra/objects'],
  ['GET', `/api/infra/objects/${B}`],
  ['POST', '/api/infra/objects/promote', { object_ids: [B], group_id: 1, templates: [], add_ping: false, dry_run: true }],
  ['GET', `/api/infra/vsphere/${B}/promotion-rules`],
  ['POST', `/api/infra/vsphere/${B}/promotion-rules`, { name: 'qa', match: {}, group_id: 1, templates: [], add_ping: false, sort_order: 0 }],
  ['POST', `/api/infra/vsphere/${B}/promotion-rules/preview`, { match: {} }],
  ['POST', `/api/infra/vsphere/${B}/promotion-rules/1/preview`, {}],
  ['PATCH', `/api/infra/vsphere/${B}/promotion-rules/1`, { name: 'qa' }],
  ['DELETE', `/api/infra/vsphere/${B}/promotion-rules/1`],
];
// Routes whose task has not landed when this spec was written (S1-05 objects / promote, S1-10 hosts, S1-11
// conditions, S1-13 rules, S1-14 GET sources): a 404 / 405 there means "not built yet", never "reachable". Once a
// route exists it must answer 409; S1-Q2 empties this set.
const PENDING = new Set([
  'GET /api/infra/vsphere', `GET /api/infra/vsphere/${B}`, `GET /api/infra/vsphere/${B}/hosts/preview`,
  `POST /api/infra/vsphere/${B}/hosts/confirm`, `GET /api/infra/vsphere/${B}/conditions`,
  `PUT /api/infra/vsphere/${B}/conditions/snapshot_age`, 'GET /api/infra/objects', `GET /api/infra/objects/${B}`,
  'POST /api/infra/objects/promote', `GET /api/infra/vsphere/${B}/promotion-rules`,
  `POST /api/infra/vsphere/${B}/promotion-rules`, `POST /api/infra/vsphere/${B}/promotion-rules/preview`,
  `POST /api/infra/vsphere/${B}/promotion-rules/1/preview`, `PATCH /api/infra/vsphere/${B}/promotion-rules/1`,
  `DELETE /api/infra/vsphere/${B}/promotion-rules/1`,
]);

test('API: every [infra-S1] endpoint 409 feature_disabled; "infra" dependency refused; no S1 keys in JSON', async () => {
  const f = await publicFeatures(admin);
  for (const n of Object.keys(was)) expect(f[n], `${n} OFF`).toBe(false);
  const notBuilt: string[] = [];
  for (const [method, path, data] of S1_ENDPOINTS) {
    const key = `${method} ${path}`;
    const r = await admin.ctx.fetch(path, { method, data });
    // 404 (no such path) or 405 (the path exists for another method, e.g. GET /objects/{id} vs POST /objects/promote)
    if ((r.status() === 404 || r.status() === 405) && PENDING.has(key)) {
      notBuilt.push(`${key} → ${r.status()}`);
      continue;
    }
    expect.soft(r.status(), key).toBe(409);
    if (r.status() === 409) {
      const e = (await r.json()).error;
      expect.soft(e.code, key).toBe('feature_disabled');
      expect.soft(e.details, key).toEqual([{ feature: 'infra_virtualization' }]);
    }
  }
  test.info().annotations.push({ type: 'not built yet (404 / 405)', description: notBuilt.join('; ') || 'none' });

  // dependency mode "infra" (api.md [infra-S1] Type changes `Dependency`): 409 while OFF, nothing stored
  const dev = fx!.deviceIds[0];
  const infraDep = { mode: 'infra', device_id: null, sensor_id: null };
  const refused = async (method: string, path: string, data: unknown) => {
    const r = await admin.ctx.fetch(path, { method, data });
    expect.soft(r.status(), `${method} ${path}`).toBe(409);
    if (r.status() === 409) expect.soft((await r.json()).error.details, `${method} ${path}`).toEqual([{ feature: 'infra_virtualization' }]);
  };
  await refused('PATCH', `/api/devices/${dev}`, { dependency: infraDep });
  await refused('PATCH', `/api/groups/${fx!.groupId}`, { dependency: infraDep });
  await refused('POST', '/api/devices/dependencies', { items: [{ device_id: dev, dependency: infraDep }] });
  await refused('POST', '/api/devices', { group_id: fx!.groupId, name: uid('qa-i14-dep'), host: '127.0.0.1', auto_sensors: [], dependency: infraDep });
  const d = await admin.get(`/api/devices/${dev}`);
  expect(d.dependency?.mode ?? 'inherit', 'the device kept its dependency').not.toBe('infra');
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
    // Settings › Features: the switch is there and OFF; no S1 protections / limits while every area is OFF
    await page.goto('/settings?tab=features');
    const row = page.getByTestId('infra-features').locator('[data-feature="infra_virtualization"]');
    await expect(row.getByRole('switch')).not.toBeChecked();
    await expect(page.getByTestId('infra-protections')).toHaveCount(0);
    await expect(page.getByTestId('infra-limits')).toHaveCount(0);
    await expect(page.locator('main')).not.toContainText(tr('infra.protect.name.infra_vsphere_block_excess_privileges', {}, lang));
    // Connection profiles: no vSphere kind, neither as a filter nor in the new-profile form
    await page.goto('/settings?tab=connectionProfiles');
    await expect(page.getByRole('button', { name: tr('profiles.add', {}, lang) })).toBeVisible();
    await expect(page.locator('main')).not.toContainText(tr('profiles.kind.vsphere', {}, lang));
    await page.getByRole('button', { name: tr('profiles.add', {}, lang) }).click();
    const form = page.getByTestId('profile-form');
    await expect(form.getByTestId('profile-kind')).toBeVisible();
    await expect(form.getByTestId('profile-kind')).not.toContainText(tr('profiles.kind.vsphere', {}, lang));
    await page.keyboard.press('Escape');
    // Templates: nothing VMware listed
    await page.goto('/templates');
    await expect(page.locator('main h1')).toBeVisible();
    await page.waitForLoadState('networkidle');
    await expect(page.locator('main')).not.toContainText(/vmware|vcenter|esxi/i);
    // maintenance: no follow-window label
    await page.goto('/maintenance');
    await expect(page.locator('main h1')).toBeVisible();
    await page.waitForLoadState('networkidle');
    await expect(page.locator('main')).not.toContainText(tr('infra.s1.mw.label', {}, lang));
    expect(infra, 'no /api/infra request from any page while OFF').toEqual([]);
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

// Lead's ruling (S1-F8, 529766f): the S1 Protections / Limits rows follow infra_virtualization — with another
// infra area ON the section shows F0's rows only.
for (const [lang, width] of [['en', 1280], ['he', 390]] as const) {
  test(`another infra area ON, virtualization OFF: no S1 Protections / Limits rows — ${lang}, ${width} px`, async ({ browser }) => {
    await setFeatures(admin, { infra_servers: true });
    try {
      const { page, infra, errors } = await open(browser, lang, width);
      await page.goto('/settings?tab=features');
      await expect(page.getByTestId('infra-protections')).toBeVisible();
      await expect(page.getByTestId('infra-limits')).toHaveCount(1);
      // F0 rows are there …
      await expect(page.getByTestId('infra-protections')).toContainText(tr('infra.protect.name.infra_user_sql_allowed', {}, lang));
      await expect(page.locator('[data-limit="infra_first_collection_burst"]')).toHaveCount(1);
      // … the vSphere ones are not
      for (const k of ['infra_vsphere_block_excess_privileges', 'infra_maintenance_follows_host'])
        await expect(page.getByTestId('infra-protections')).not.toContainText(tr(`infra.protect.name.${k}`, {}, lang));
      for (const k of ['infra_vsphere_update_interval_s', 'infra_object_picker_max', 'infra_collect_threads_vsphere'])
        await expect(page.locator(`[data-limit="${k}"]`), k).toHaveCount(0);
      expect(infra.filter((r) => /\/api\/infra\/(vsphere|objects)/.test(r)), 'no S1 request').toEqual([]);
      expect(errors).toEqual([]);
      await page.context().close();
    } finally {
      await setFeatures(admin, { infra_servers: false });
    }
  });
}
