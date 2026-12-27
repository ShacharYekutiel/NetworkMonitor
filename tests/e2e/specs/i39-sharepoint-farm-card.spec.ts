// [infra-S7] i39 — the SharePoint farm: what it stores, its link set-up, the "SharePoint farm" dashboard and the move
// warning (plan S7-Q4, S7-F2 / S7-F3; api.md § [infra-S7], § tree-move "[infra-S7] warnings" (NL-V 5); architecture
// § IT.12.10). [1.11 stage D] H1 (api.md § [1.11 stage D] "What is removed"): the farm card and its read
// GET /api/infra/sharepoint/{id} (404) are removed; the farm's sensors are on the generic device page, its views on
// the Views tab, the members on the link's set-up (Templates tab). Real backend + the SE farm's sims
// (lib/sharepointSim.ts), the farm bound through the API with three web applications (intranet: https, 503 on
// QA-SPSE-02; my: https, a certificate 10 days from expiry; teams: http), the farm's SQL instance and its three servers
// confirmed as members, he / en at 1280 / 390:
// - what the sims make, as stored: the members (role, version) in the stored rows and the `servers` view, the web
//   applications' sensors (up, the certificate status from the settings, item 32: 60 / 14 days), the member failing
//   (the per-server rollup), the content databases (count, largest) in the `content_dbs` view; no card on the device
//   page; the link set-up lists the members with their links;
// - the members' own rollups count the pools not running (DEFECT_POOLS_NOT_RUNNING's member side);
// - the template's dashboard ("SharePoint farm") copied, the farm chosen as its variable: every widget renders, the
//   per-server table names the failing member, the content-database table its largest database;
// - a move that makes an authenticating `http_api` credential reach the farm (it has vhost checks): done, never
//   refused, with exactly one notice naming the device (vhost_credential_not_sent; FE 747c272), and the farm's next
//   pass still sends no credential.
// Removed with H1 (behaviour that no longer exists by decision): the card's display and the values only the card
// computed (build month / 12-month note (item 37), builds and "mixed" (item 38), the problem counts, the card's
// pools-not-running count).
// No global-empty assertion. Restores every toggle / preference it changes and deletes what it creates.
import { randomBytes } from 'node:crypto';
import { expect, test, type Browser, type Page } from '@playwright/test';
import { ADMIN, Api, BASE_URL, apiAs, defaultGroupId, loginViaApi, uid } from '../lib/helpers';
import { publicFeatures, restoreAccount, saveAccount, setFeatures, setLook, tr, type AccountState } from '../lib/dash';
import { bindSql, dbCredentials, type TdsStub } from '../lib/tdsSim';
import {
  SE,
  bindSpServer,
  collectNow,
  deleteSpDevice,
  expectHttpReadOnly,
  farmDevice,
  seWebApps,
  spServerDevice,
  startSpLab,
  startSpTds,
  viewPage,
  type SpLab,
} from '../lib/sharepointSim';

test.describe.configure({ mode: 'serial' });

type Lang = 'en' | 'he';
const FEATURES = ['dashboards'] as const;
let admin: Api;
let was: Record<string, boolean> = {};
let state: AccountState | null = null;
let root = 0;
let lab: SpLab | null = null;
let tds: TdsStub | null = null;
const ids: Record<string, number> = {};
let sqlBinding = 0;
let farm = 0;
let farmName = '';
let binding = 0;
const devices = new Set<number>();

const sensorsOf = async (dev: number): Promise<any[]> => (await admin.get(`/api/sensors?device_id=${dev}&page_size=500`)).items ?? [];
/** [1.11 stage D] The farm link's sensor `key` for a web application's host (the card that summed them is removed). */
const farmSensor = async (key: string, host: string): Promise<any> =>
  (await sensorsOf(farm)).find((x) => x.binding?.sensor_key === key && String(x.name).includes(host)) ?? null;
const failuresRollup = async (): Promise<any> =>
  (await sensorsOf(farm)).find((x) => x.binding?.kind === 'rollup' && x.binding?.sensor_key === 'web_app_server_failures') ?? null;
const channel = (sen: any, key: string) => sen?.channels?.find((c: any) => c.key === key)?.last_value ?? null;

test.beforeAll(async () => {
  test.setTimeout(600_000);
  admin = await apiAs();
  const f = await publicFeatures(admin);
  // [1.11 stage D] no area toggle any more (api.md § [1.11 stage D] "What is removed"); dashboards stays a feature
  was = Object.fromEntries(FEATURES.map((n) => [n, !!f[n]]));
  await setFeatures(admin, { dashboards: true });
  root = await defaultGroupId(admin);
  lab = await startSpLab();
  tds = await startSpTds('se');
  for (const s of SE.servers) {
    ids[s] = await spServerDevice(admin, lab, s, root);
    devices.add(ids[s]);
  }
  for (const s of SE.servers) await bindSpServer(admin, ids[s]);
  const sqlDev = (await admin.post('/api/devices', { group_id: root, name: uid('qa-i39-sql'), host: 'localhost', auto_sensors: [], infra_kind: 'server' })).id;
  devices.add(sqlDev);
  await admin.put(`/api/devices/${sqlDev}/node-credentials/db`, { credentials: dbCredentials(tds) });
  sqlBinding = await bindSql(admin, sqlDev);
  farm = await farmDevice(admin, lab.http, root, 'qa-i39-farm');
  farmName = (await admin.get(`/api/devices/${farm}`)).name;
  devices.add(farm);
  const b = await admin.post(`/api/devices/${farm}/bindings`, {
    template_id: 'sharepoint_farm',
    dry_run: false,
    params: { web_apps: seWebApps(lab.http), sql_instances: [sqlBinding] },
    sharepoint: { seed_device_id: ids['QA-SPSE-01'] },
  });
  binding = b.id;
  const m = await admin.post(`/api/infra/sharepoint/${binding}/members`, {
    items: SE.servers.map((s) => ({ server: s, action: 'link', device_id: ids[s], bind: [] })),
  });
  expect(m).toMatchObject({ linked: 3, created: 0, skipped: 0 });
  // the members' next collections (the farm's builds and notices follow them), then two farm passes (the
  // per-server instance sensors read their values from the second pass on)
  for (const s of SE.servers) await collectNow(admin, ids[s], 'winrm');
  for (let i = 0; i < 2; i++) await collectNow(admin, farm, 'http', 180_000);
  await expect
    .poll(async () => {
      const r = await failuresRollup();
      return [channel(r, 'count'), String(r?.status_message ?? '').includes('QA-SPSE-02')];
    }, {
      timeout: 120_000,
      message: 'the per-server rollup: intranet failing on QA-SPSE-02',
    })
    .toEqual([1, true]);
});

test.afterAll(async ({ browser }) => {
  for (const d of devices) await deleteSpDevice(admin, d).catch(() => undefined);
  lab?.stop();
  tds?.stop();
  if (Object.keys(was).length) await setFeatures(admin, was);
  if (state) {
    const ctx = await browser.newContext({ baseURL: BASE_URL });
    const p = await ctx.newPage();
    await loginViaApi(p, ADMIN, '/', { keepPrefs: true });
    await restoreAccount(p, state);
    await ctx.close();
  }
});

async function open(browser: Browser, lang: Lang, width: number): Promise<{ page: Page; errors: string[] }> {
  const ctx = await browser.newContext({ baseURL: BASE_URL, viewport: { width, height: width > 640 ? 1000 : 844 } });
  const page = await ctx.newPage();
  const errors: string[] = [];
  page.on('pageerror', (e) => errors.push(e.message));
  await loginViaApi(page, ADMIN, '/', { keepPrefs: true });
  if (!state) state = await saveAccount(page);
  await setLook(page, lang, 'light');
  return { page, errors };
}

// ------------------------------------------------------------------------------------------------ the stored farm (the sims' farm)
test('what the sims make, as stored: members, web applications and certificates, the member failing, content databases', async () => {
  expect((await admin.ctx.get(`/api/infra/sharepoint/${binding}`)).status(), 'H1: the card read is removed').toBe(404);
  // the members: all three confirmed, so the stored rows offer none of the farm's servers any more (the preview lists
  // the servers not yet members); the farm's `servers` view reads the members' setup rows (role, version)
  const rows = (await admin.get(`/api/infra/sharepoint/${binding}/members/preview`)).items as any[];
  expect(rows.filter((r) => r.source === 'farm_id').map((r) => r.name)).toEqual([]);
  const servers = await viewPage(admin, binding, 'servers', 'limit=100');
  expect(servers.total).toBe(3);
  const txt = JSON.stringify(servers.rows);
  for (const n of SE.servers) expect(txt).toContain(n);
  expect(txt).toContain('ApplicationWithSearch');
  expect(txt).toContain('WebFrontEndWithDistributedCache');
  expect(txt).toContain(SE.build);
  // the web applications: alive, TLS as the sims serve it
  for (const h of ['intranet.example.test', 'my.example.test', 'teams.example.test']) {
    const w = await farmSensor('web_app', h);
    expect(w, h).toBeTruthy();
    expect(w.status, h).toBe('up');
    expect(channel(w, 'alive'), h).toBe(1);
  }
  expect(channel(await farmSensor('web_app', 'intranet.example.test'), 'tls_ok')).toBe(1);
  // the certificates: status from the settings (item 32: warning 60 / down 14 days); teams is http (no certificate)
  const my = await farmSensor('cert', 'my.example.test');
  expect(channel(my, 'days_left')).toBeLessThanOrEqual(10);
  expect(my.status).toBe('down');
  const intra = await farmSensor('cert', 'intranet.example.test');
  expect(channel(intra, 'days_left')).toBeGreaterThan(300);
  expect(intra.status).toBe('up');
  expect(channel(await farmSensor('cert', 'teams.example.test'), 'days_left')).toBeNull();
  // the member failing: intranet on QA-SPSE-02 only
  const per = await viewPage(admin, binding, 'web_app_servers', 'limit=100');
  const down = per.rows.filter((r: any) => r.cells['attr.alive'] === 0 || r.status === 'down').map((r: any) => [r.cells['attr.item'], r.cells['attr.member']]);
  expect(down).toEqual([['intranet', expect.stringMatching(/^qa-spse-02/i)]]);
  // the content databases: the farm's own (the config database is not one), the largest named
  const cdbs = await viewPage(admin, binding, 'content_dbs', 'limit=100');
  expect(cdbs.total).toBe(SE.contentDbs.length);
  expect(JSON.stringify(cdbs.rows)).toContain(SE.bigDb);
  expect(JSON.stringify(cdbs.rows)).not.toContain('SharePoint_Config');
});

// ------------------------------------------------------------------------------------------------ known defects
// DEFECT_POOLS_NOT_RUNNING (reported, S7-Q4): `SharePointFarm.problems.app_pools_not_running` (api.md § [infra-S7];
// architecture § IT.12.10 "application pools not running") reads 0 while the members' own `app_pools_not_running`
// rollups (sharepoint_server.yaml: CurrentApplicationPoolState != 3, the ignore list skipped) count QA-SPSE-01's
// `QA-Retired-Pool` (state 4) and QA-SPSE-02's `SP-intranet` (state 6). backend/netmon/infra/sharepoint/card.py
// `problems_out.pool_down` reads the attribute `state`, but the `app_pools` set stores `CurrentApplicationPoolState`
// (and the card does not apply `infra_sharepoint_app_pools_ignore`). Fixed by B13: the card evaluates the members'
// own rollup channel (its rule and ignore list) over the stored rows.
test('the members\' own rollups count one pool not running on QA-SPSE-01 and on QA-SPSE-02', async () => {
  // a pool's down state shows from the third pass of its server
  for (let i = 0; i < 2; i++) for (const s of SE.servers) await collectNow(admin, ids[s], 'winrm');
  const per: Record<string, number | null> = {};
  for (const s of SE.servers) {
    const sensors = (await admin.get(`/api/sensors?device_id=${ids[s]}`)).items ?? [];
    const r = sensors.find((x: any) => x.binding?.sensor_key === 'app_pools_not_running');
    per[s] = r?.channels?.find((c: any) => c.key === 'count')?.last_value ?? null;
  }
  expect(per).toEqual({ 'QA-SPSE-01': 1, 'QA-SPSE-02': 1, 'QA-SPSE-03': 0 });
});

// ------------------------------------------------------------------------------------------------ the device page
for (const [lang, width] of [['en', 1280], ['he', 390], ['he', 1280], ['en', 390]] as const) {
  test(`the farm device: no card, its sensors listed; the link set-up offered — ${lang}, ${width} px`, async ({ browser }) => {
    const { page, errors } = await open(browser, lang, width);
    await page.goto(`/devices/${farm}`);
    await expect(page.locator('main h1')).toBeVisible();
    await page.waitForLoadState('networkidle');
    await expect(page.getByTestId('sp-card')).toHaveCount(0);
    const w = await farmSensor('web_app', 'intranet.example.test');
    await expect(page.locator('main')).toContainText(w.name);
    // the link set-up (Templates tab): "Confirm servers…" (its member list: DEFECT_SP_MEMBERS_LIST below)
    await page.goto(`/devices/${farm}?tab=templates`);
    const el = page.getByTestId('link-setup-sharepoint');
    await expect(el).toBeVisible({ timeout: 30_000 });
    await expect(el.getByTestId('sp-members-open')).toBeVisible();
    // nothing wider than the page at phone width
    if (width < 640) expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);
    expect(errors).toEqual([]);
    await page.context().close();
  });
}

// ------------------------------------------------------------------------------------------------ the dashboard
for (const [lang, width] of [['he', 1280], ['en', 390]] as const) {
  test(`dashboard "SharePoint farm": copied, the farm as its variable, every widget renders — ${lang}, ${width} px`, async ({ browser }) => {
    const tpl = await admin.get('/api/device-templates/sharepoint_farm');
    const dash = (tpl.dashboards ?? []).find((d: any) => (d.id ?? d.key ?? d) === 'farm') ?? (tpl.dashboards ?? [])[0];
    expect(dash, 'the template ships its dashboard').toBeTruthy();
    const copy = await admin.post(`/api/device-templates/sharepoint_farm/dashboards/${dash.id ?? dash.key ?? dash}/copy`, {
      name: `qa-i39 ${Date.now()}`,
      owner: { kind: 'personal' },
    });
    try {
      expect(copy.source?.kind).toBe('template');
      const { page, errors } = await open(browser, lang, width);
      await page.goto(`/dashboards/${copy.id}`);
      await expect(page.locator('main h1')).toContainText(copy.name);
      if (width < 640) await page.getByTestId('dash-vars-open').click();
      const pick = page.getByTestId('dash-var-farm');
      await expect(pick.locator(`option[value="${binding}"]`)).toHaveCount(1, { timeout: 30_000 });
      await pick.selectOption(String(binding));
      if (width < 640) await page.getByRole('dialog').getByRole('button', { name: tr('infra.dash.vars.apply', {}, lang) }).click();
      const w = (id: string) => page.locator(`[data-testid="dash-widget"][data-widget-id="${id}"]`);
      for (const id of ['member_failures', 'web_apps', 'web_app_servers', 'servers', 'app_pools', 'content_dbs']) await expect(w(id), id).toBeVisible({ timeout: 30_000 });
      await expect(w('web_app_servers')).toContainText('QA-SPSE-02', { timeout: 30_000 });
      await expect(w('servers')).toContainText('QA-SPSE-03');
      await expect(w('servers')).toContainText('ApplicationWithSearch');
      await expect(w('content_dbs')).toContainText(SE.bigDb);
      await expect(w('content_dbs')).not.toContainText('SharePoint_Config'); // not a content database
      await expect(w('web_apps')).toContainText('intranet.example.test');
      await expect(page.locator('[data-testid="widget-error"]')).toHaveCount(0);
      expect(errors).toEqual([]);
      await page.context().close();
    } finally {
      await admin.call('DELETE', `/api/dashboards/${copy.id}`, undefined, [204, 404]);
    }
  });
}

// ------------------------------------------------------------------------------------------------ the move warning
for (const [lang, width] of [['en', 1280], ['he', 390]] as const) {
  test(`moving the farm under an authenticating http_api credential: done, one notice naming it (vhost_credential_not_sent) — ${lang}, ${width} px`, async ({ browser }) => {
    test.setTimeout(240_000);
    const g = (await admin.post('/api/groups', { name: uid('qa-i39-auth') })).id;
    const secret = `qa-${randomBytes(12).toString('hex')}`;
    try {
      // no vhost device below the group yet: the credential is accepted
      await admin.put(`/api/groups/${g}/node-credentials/http_api`, { credentials: { auth: 'basic', username: 'qa-mon', password: secret } });
      const { page, errors } = await open(browser, lang, width);
      const toasts: string[] = [];
      await page.exposeFunction('qaToast', (t: string) => toasts.push(t));
      await page.goto(`/devices/${farm}`);
      await expect(page.locator('main h1')).toBeVisible({ timeout: 30_000 });
      await page.evaluate(() => {
        new MutationObserver((ms) => {
          for (const m of ms)
            for (const n of m.addedNodes)
              if (n instanceof HTMLElement) for (const s of [n, ...n.querySelectorAll('[role="status"]')]) if (s.getAttribute('role') === 'status') (window as any).qaToast(s.textContent ?? '');
        }).observe(document.body, { childList: true, subtree: true });
      });
      await page.locator('main').getByRole('button', { name: tr('common.edit', {}, lang), exact: true }).first().click();
      const dlg = page.getByRole('dialog');
      const groupSel = dlg.locator('select').filter({ has: page.locator(`option[value="${g}"]`) });
      await groupSel.selectOption(String(g));
      const patched = page.waitForResponse((r) => r.request().method() === 'PATCH' && new URL(r.url()).pathname === `/api/devices/${farm}`);
      await dlg.getByRole('button', { name: tr('common.save', {}, lang), exact: true }).click();
      const res = await patched;
      expect(res.status(), 'a move is never refused for it').toBe(200);
      expect((await res.json()).warnings).toEqual([{ code: 'vhost_credential_not_sent', device_id: farm, device: farmName }]);
      const text = tr('infra.s7.moveWarn.text', { count: 1, devices: `⁨${farmName}⁩` }, lang);
      const notice = page.getByRole('status').filter({ hasText: farmName });
      await expect(notice).toHaveCount(1);
      await expect(notice).toHaveText(text);
      await page.waitForTimeout(1500);
      expect(toasts.filter((t) => t.includes(farmName)), 'one notice for the move').toHaveLength(1);
      expect((await admin.get(`/api/devices/${farm}`)).group_id).toBe(g);
      // the farm's next pass: still no credential at any web application
      await collectNow(admin, farm, 'http', 180_000);
      await expectHttpReadOnly(lab!.http);
      expect(errors).toEqual([]);
      await page.context().close();
    } finally {
      const back = await admin.call('PATCH', `/api/devices/${farm}`, { group_id: root }, [200]);
      expect(back.warnings ?? []).toEqual([]);
      await admin.call('DELETE', `/api/groups/${g}`, undefined, [204, 404, 409]);
    }
  });
}

// ------------------------------------------------------------------------------------------------ known defect (stage D)
// DEFECT_SP_MEMBERS_LIST (reported, 1.11 stage D QA): the farm link's set-up lists "the servers the stored rows hold as
// devices (the farm's members)" from GET …/members/preview (frontend SharePointLinkSetup.tsx `Members`), but that
// preview answers the farm's servers that are NOT members yet (backend sharepoint/farm.py `members_preview`): with
// all three servers confirmed the list is empty, and a server not yet a member would be listed with "Remove from the
// farm". With H1 (no farm read any more) the members are then shown nowhere.
test('the link set-up lists the farm\'s three members, each linked to its device with its role (DEFECT_SP_MEMBERS_LIST)', async ({ browser }) => {
  const { page, errors } = await open(browser, 'en', 1280);
  await page.goto(`/devices/${farm}?tab=templates`);
  const el = page.getByTestId('link-setup-sharepoint');
  await expect(el).toBeVisible({ timeout: 30_000 });
  const ms = el.getByTestId('sp-member');
  await expect(ms).toHaveCount(3);
  for (const [i, n] of SE.servers.entries()) {
    await expect(ms.nth(i).getByRole('link')).toHaveAttribute('href', `/devices/${ids[n]}`);
    await expect(ms.nth(i)).toContainText(n);
  }
  await expect(ms.nth(2)).toContainText('ApplicationWithSearch');
  expect(errors).toEqual([]);
  await page.context().close();
});
