// [infra-S7] i39 — the SharePoint farm card, the "SharePoint farm" dashboard and the move warning (plan S7-Q4,
// S7-F2 / S7-F3; api.md § [infra-S7] `SharePointFarm`, § tree-move "[infra-S7] warnings" (NL-V 5); architecture
// § IT.12.10). Real backend + the SE farm's sims (lib/sharepointSim.ts), the farm bound through the API with three web
// applications (intranet: https, 503 on QA-SPSE-02; my: https, a certificate 10 days from expiry; teams: http), the
// farm's SQL instance and its three servers confirmed as members, he / en at 1280 / 390:
// - the card: version and support (SE, supported), the SE build's release month without the 12-month note (item 37),
//   the builds with their server counts and no "mixed" note (item 38), the members (role, version), the web
//   applications (status, ms, health score, the member failing), the certificates with their status from the
//   settings (item 32), the linked SQL instance, the content databases (count, largest, over the size setting:
//   item 34), the problem counts; every value as the API computes it, and the API as the sims make it;
// - the template's dashboard ("SharePoint farm") copied, the farm chosen as its variable: every widget renders, the
//   per-server table names the failing member, the content-database table its largest database;
// - a move that makes an authenticating `http_api` credential reach the farm (it has vhost checks): done, never
//   refused, with exactly one notice naming the device (vhost_credential_not_sent; FE 747c272), and the farm's next
//   pass still sends no credential.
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
  type SpLab,
} from '../lib/sharepointSim';

test.describe.configure({ mode: 'serial' });

type Lang = 'en' | 'he';
const FEATURES = ['infra_applications', 'infra_servers', 'dashboards'] as const;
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

/** The farm's card as the API computes it (after the passes below). */
const card = (): Promise<any> => admin.get(`/api/infra/sharepoint/${binding}`);

test.beforeAll(async () => {
  test.setTimeout(600_000);
  admin = await apiAs();
  const f = await publicFeatures(admin);
  test.skip(!('infra_applications' in f), 'the backend does not register infra_applications');
  was = Object.fromEntries(FEATURES.map((n) => [n, !!f[n]]));
  await setFeatures(admin, { infra_applications: true, infra_servers: true, dashboards: true });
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
    .poll(async () => (await card()).web_apps.find((w: any) => w.id === 'intranet')?.members_failing ?? null, {
      timeout: 120_000,
      message: 'the farm card: intranet failing on QA-SPSE-02',
    })
    .toEqual(['QA-SPSE-02']);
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

/** "2026-11" → the month in the reader's language, as the card writes it (FarmCard.monthText). */
const monthText = (ym: string, lang: Lang) =>
  new Intl.DateTimeFormat(lang, { year: 'numeric', month: 'long', timeZone: 'UTC' }).format(new Date(Date.UTC(Number(ym.slice(0, 4)), Number(ym.slice(5, 7)) - 1, 1)));

// ------------------------------------------------------------------------------------------------ the API (the sims' farm)
test('the card API: what the sims make (version, members, web applications, certificates, SQL, content databases, problems)', async () => {
  const c = await card();
  expect(c).toMatchObject({
    binding_id: binding,
    device_id: farm,
    farm_id: SE.farmId,
    version: { build: SE.build, product: 'se', version_status: 'supported' },
    build_released: '2026-11',
    build_older_than_12_months: false,
    mixed_builds: false,
    member_notices: [],
    sql_instances: [{ binding_id: sqlBinding, missing: false }],
    member_checks_capped: null,
    stale: false,
  });
  // item 38: every member's build, counted (builds_seen, refreshed after the members' collections)
  expect(c.builds).toEqual([{ build: SE.build, servers: 3 }]);
  expect(c.members.map((m: any) => [m.name, m.server_role, m.version])).toEqual([
    ['QA-SPSE-01', 'WebFrontEndWithDistributedCache', SE.build],
    ['QA-SPSE-02', 'WebFrontEndWithDistributedCache', SE.build],
    ['QA-SPSE-03', 'ApplicationWithSearch', SE.build],
  ]);
  const wa = Object.fromEntries(c.web_apps.map((w: any) => [w.id, w]));
  expect(wa.intranet).toMatchObject({ host: 'intranet.example.test', status: 'up', tls_ok: true, members_failing: ['QA-SPSE-02'] });
  expect(wa.my).toMatchObject({ host: 'my.example.test', status: 'up', tls_ok: true, members_failing: [] });
  expect(wa.teams).toMatchObject({ host: 'teams.example.test', status: 'up', tls_ok: null, cert_days_left: null, members_failing: [] });
  expect(wa.intranet.cert_days_left).toBeGreaterThan(300);
  expect(wa.my.cert_days_left).toBeLessThanOrEqual(10);
  expect(c.content_dbs).toEqual({ count: SE.contentDbs.length, hidden: 0, over_warning: 1, over_down: 0, largest: { name: SE.bigDb, size_mb: expect.any(Number) } });
  expect(c.problems).toMatchObject({ services_stopped: 1, web_apps_down: 0, member_checks_failing: 1, certs_expiring: 1 });
});

// ------------------------------------------------------------------------------------------------ known defects
// DEFECT_POOLS_NOT_RUNNING (reported, S7-Q4): `SharePointFarm.problems.app_pools_not_running` (api.md § [infra-S7];
// architecture § IT.12.10 "application pools not running") reads 0 while the members' own `app_pools_not_running`
// rollups (sharepoint_server.yaml: CurrentApplicationPoolState != 3, the ignore list skipped) count QA-SPSE-01's
// `QA-Retired-Pool` (state 4) and QA-SPSE-02's `SP-intranet` (state 6). backend/netmon/infra/sharepoint/card.py
// `problems_out.pool_down` reads the attribute `state`, but the `app_pools` set stores `CurrentApplicationPoolState`
// (and the card does not apply `infra_sharepoint_app_pools_ignore`). Expected to fail until fixed (then remove
// `test.fail`).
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

test('known defect: the card counts the pools that are not running, as the members\' rollups do (DEFECT_POOLS_NOT_RUNNING)', async () => {
  test.fail(true, 'DEFECT_POOLS_NOT_RUNNING: app_pools_not_running reads 0 (card.py reads attribute "state")');
  expect((await card()).problems.app_pools_not_running).toBe(2);
});

// ------------------------------------------------------------------------------------------------ the card
for (const [lang, width] of [['en', 1280], ['he', 390], ['he', 1280], ['en', 390]] as const) {
  test(`the farm card: version / support, build month, members, web applications, certificates, SQL, content databases, problems — ${lang}, ${width} px`, async ({ browser }) => {
    const c = await card();
    const { page, errors } = await open(browser, lang, width);
    await page.goto(`/devices/${farm}`);
    const el = page.getByTestId('sp-card');
    await expect(el).toBeVisible({ timeout: 30_000 });
    await expect(el).toHaveAttribute('data-binding', String(binding));
    // version and support; the SE build's month; no 12-month note; builds; not mixed
    const v = el.getByTestId('sp-version');
    await expect(v).toContainText(tr('infra.s7.product.se', {}, lang));
    await expect(v).toContainText(SE.build);
    await expect(v.getByTestId('version-badge')).toHaveAttribute('data-status', 'supported');
    await expect(el.getByTestId('sp-build-month')).toHaveText(tr('infra.s7.card.buildReleased', { month: monthText(c.build_released, lang) }, lang));
    await expect(el.getByTestId('sp-build-old')).toHaveCount(0);
    await expect(el.getByTestId('sp-mixed')).toHaveCount(0);
    for (const b of c.builds) {
      await expect(el.getByTestId('sp-builds')).toContainText(b.build);
      await expect(el.getByTestId('sp-builds')).toContainText(tr('infra.s6.bind.servers', { count: b.servers, n: String(b.servers) }, lang));
    }
    // the problem counts as the API computes them
    for (const [k, n] of Object.entries(c.problems)) await expect(el.locator(`[data-testid="sp-problem"][data-problem="${k}"]`)).toHaveAttribute('data-n', String(n));
    // the members: name (a link to the device), role, version; an admin's actions
    const ms = el.getByTestId('sp-member');
    await expect(ms).toHaveCount(3);
    for (const [i, m] of c.members.entries()) {
      await expect(ms.nth(i).getByRole('link')).toHaveAttribute('href', `/devices/${m.device_id}`);
      await expect(ms.nth(i)).toContainText(m.name);
      await expect(ms.nth(i)).toContainText(m.server_role);
      await expect(ms.nth(i)).toHaveAttribute('data-removed', 'false');
    }
    await expect(el.getByTestId('sp-members-open')).toBeVisible();
    await expect(el.getByTestId('sp-manual')).toHaveCount(0); // the identity is known
    // the web applications: status, ms, the member failing
    const wa = (id: string) => el.locator(`[data-testid="sp-webapp"][data-id="${id}"]`);
    for (const w of c.web_apps) {
      await expect(wa(w.id)).toHaveAttribute('data-status', w.status);
      await expect(wa(w.id)).toContainText(w.host);
      await expect(wa(w.id).getByTestId('sp-webapp-ms')).toHaveText(tr('infra.s7.card.ms', { ms: w.ms.toLocaleString(lang === 'he' ? 'he' : 'en') }, lang));
    }
    await expect(wa('intranet').getByTestId('sp-webapp-failing')).toContainText('QA-SPSE-02');
    await expect(wa('my').getByTestId('sp-webapp-failing')).toHaveCount(0);
    await expect(el.getByTestId('sp-webapps-limits').locator('[data-setting]')).toHaveCount(4);
    // the certificates: soonest first, status from the settings (60 / 14 days)
    const certs = el.getByTestId('sp-cert');
    await expect(certs).toHaveCount(2);
    await expect(certs.nth(0)).toContainText('my.example.test');
    await expect(certs.nth(0)).toHaveAttribute('data-status', 'down');
    await expect(certs.nth(1)).toContainText('intranet.example.test');
    await expect(certs.nth(1)).toHaveAttribute('data-status', 'up');
    // the SQL instance; the content databases
    await expect(el.getByTestId('sp-sql-row')).toHaveAttribute('data-missing', 'false');
    await expect(el.getByTestId('sp-sql-row')).toContainText(c.sql_instances[0].label);
    await expect(el.getByTestId('sp-cdb-count')).toContainText(tr('infra.s7.card.cdbCount', { count: c.content_dbs.count, n: String(c.content_dbs.count) }, lang));
    await expect(el.getByTestId('sp-cdb-hidden')).toHaveCount(0);
    await expect(el.getByTestId('sp-cdb-largest')).toContainText(SE.bigDb);
    await expect(el.getByTestId('sp-cdb-over')).toHaveAttribute('data-n', '1');
    await expect(el.getByTestId('sp-cdb-nored')).toBeVisible(); // content_db_down_gb 0 = no red bound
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
      await expect(page.getByTestId('sp-card')).toBeVisible({ timeout: 30_000 });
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
