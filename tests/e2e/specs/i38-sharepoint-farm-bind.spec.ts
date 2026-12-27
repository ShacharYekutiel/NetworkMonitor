// [infra-S7] i38 — binding a SharePoint farm (plan S7-Q4, S7-F1; api.md § [infra-S7] bind body `sharepoint: {seed_device_id,
// add_by_name?}`, `BindingPreview.sharepoint`, `POST /api/infra/sharepoint/{binding_id}/members`, the lead's decisions
// 1-5; architecture § IT.12.3 / IT.12.7). Real backend + the SE farm's sims (lib/sharepointSim.ts: the HTTP mock, a
// WS-Man sim per server on its address, QA-SPSE-11 of another farm, the TDS stub with the farm's SQL instance), he / en
// at 1280 / 390:
// - the `web_apps` editor: the header says no credential is sent and what the vhost is; pasting a URL fills host /
//   scheme / port / path (a URL with a user name or an IP address is refused, said why); "0 = the setting" on the
//   per-URL bounds; the certificate note on an http row;
// - the `sql_instances` binding-list picker (`GET /api/bindings?template=mssql_instance`) and the content-database
//   pattern's live count over the picked instance's stored databases;
// - the seed picker (servers whose `sharepoint_server` binding stores the farm identity) and servers added by name;
//   the dry run's `sharepoint` block: seed, farm identity, version and support, the servers (same farm identity →
//   link; the typed name → by name; the other farm's server is not offered by identity), the web applications with
//   their requests per pass against `infra_each_member_requests_max`, the SQL instance with its content databases;
//   no web-application request and nothing stored before apply;
// - apply with the choices made on screen: the binding, then the member confirm with exactly those rows and the typed
//   names; the members as chosen (the confirm's answer, the farm link's stored params and the stored rows of
//   `members/preview`: [1.11 stage D] H1 removed the farm read GET /api/infra/sharepoint/{id}); a second device of the
//   same farm is refused (409 sharepoint_farm_bound) naming the device that has it;
// - a seed with no SharePoint (a plain Windows server): 422 seed_not_sharepoint_server, said at the seed picker;
// - the read-only proofs: no Authorization / Cookie / non-GET at the mock, only read-only WS-Man operations and never
//   the `dsn` value, no password in any API answer.
// No global-empty assertion. Restores every toggle / preference it changes and deletes what it creates.
import { expect, test, type Browser, type Page } from '@playwright/test';
import { ADMIN, Api, BASE_URL, apiAs, defaultGroupId, loginViaApi, uid, openServiceBind, isLinkPost } from '../lib/helpers';
import { restoreAccount, saveAccount, setLook, tr, type AccountState } from '../lib/dash';
import { bindSql, dbCredentials, type TdsStub } from '../lib/tdsSim';
import { bindServer, serverDevice, startWinrmSim, type WinrmSim } from '../lib/winrmSim';
import {
  SE,
  bindSpServer,
  deleteSpDevice,
  expectHttpReadOnly,
  expectServerReadOnly,
  farmDevice,
  spClearLog,
  spRequests,
  spServerDevice,
  startSpLab,
  startSpTds,
  type SpLab,
} from '../lib/sharepointSim';

test.describe.configure({ mode: 'serial' });

type Lang = 'en' | 'he';
let admin: Api;
let state: AccountState | null = null;
let root = 0;
let lab: SpLab | null = null;
let tds: TdsStub | null = null;
let plain: WinrmSim | null = null;
const ids: Record<string, number> = {};
let sqlDev = 0;
let sqlBinding = 0;
const devices = new Set<number>();

test.beforeAll(async () => {
  test.setTimeout(420_000);
  admin = await apiAs();
  // [1.11 stage D] no area toggle any more (api.md § [1.11 stage D] "What is removed"): nothing to turn on
  root = await defaultGroupId(admin);
  lab = await startSpLab({ other: true });
  tds = await startSpTds('se');
  // the servers, each with its sharepoint_server binding and its stored setup row (the farm identity)
  for (const s of [...SE.servers, SE.other]) {
    ids[s] = await spServerDevice(admin, lab, s, root);
    devices.add(ids[s]);
  }
  for (const s of [...SE.servers, SE.other]) await bindSpServer(admin, ids[s]);
  // the farm's SQL instance (S5 mssql_instance, its stored databases)
  sqlDev = (await admin.post('/api/devices', { group_id: root, name: uid('qa-i38-sql'), host: 'localhost', auto_sensors: [], infra_kind: 'server' })).id;
  devices.add(sqlDev);
  await admin.put(`/api/devices/${sqlDev}/node-credentials/db`, { credentials: dbCredentials(tds) });
  sqlBinding = await bindSql(admin, sqlDev);
  await expect
    .poll(async () => (await admin.get(`/api/bindings/${sqlBinding}/views/databases?limit=100`)).total, { timeout: 120_000, message: 'the stored databases' })
    .toBeGreaterThan(SE.contentDbs.length);
});

test.afterAll(async ({ browser }) => {
  for (const d of devices) await deleteSpDevice(admin, d).catch(() => undefined);
  lab?.stop();
  tds?.stop();
  plain?.stop();
  if (state) {
    const ctx = await browser.newContext({ baseURL: BASE_URL });
    const p = await ctx.newPage();
    await loginViaApi(p, ADMIN, '/', { keepPrefs: true });
    await restoreAccount(p, state);
    await ctx.close();
  }
});

async function open(browser: Browser, lang: Lang, width: number): Promise<{ page: Page; errors: string[]; answers: string[] }> {
  const ctx = await browser.newContext({ baseURL: BASE_URL, viewport: { width, height: width > 640 ? 1000 : 844 } });
  const page = await ctx.newPage();
  const errors: string[] = [];
  const answers: string[] = [];
  page.on('pageerror', (e) => errors.push(e.message));
  page.on('response', async (r) => {
    if (new URL(r.url()).pathname.startsWith('/api/')) answers.push(await r.text().catch(() => ''));
  });
  await loginViaApi(page, ADMIN, '/', { keepPrefs: true });
  if (!state) state = await saveAccount(page);
  await setLook(page, lang, 'light');
  return { page, errors, answers };
}

const bindings = async (dev: number): Promise<any[]> => (await admin.get(`/api/devices/${dev}/bindings`)).items ?? [];

async function bindDialog(page: Page, dev: number) {
  await page.goto(`/devices/${dev}?tab=bindings`);
  await openServiceBind(page, 'sharepoint_farm'); // [1.11 stage B] the one Templates entry point
  const dlg = page.getByRole('dialog');
  await dlg.getByTestId('bind-template').selectOption('sharepoint_farm');
  return dlg;
}

/** Pastes `url` into web application row `i` (the editor's own paste field) and presses Enter. */
async function pasteUrl(row: ReturnType<Page['locator']>, url: string): Promise<void> {
  const input = row.getByTestId('sp-web-paste-input');
  await input.fill(url);
  await input.press('Enter');
}

// ------------------------------------------------------------------------------------------------ the farm bind
for (const [lang, width] of [['en', 1280], ['he', 390]] as const) {
  test(`sharepoint_farm: web_apps editor, SQL picker, seed + by name, preview, link / skip, apply → members; a second binding refused — ${lang}, ${width} px`, async ({ browser }) => {
    test.setTimeout(360_000);
    const h = lab!.http;
    const farm = await farmDevice(admin, h, root, 'qa-i38-farm');
    devices.add(farm);
    const { page, errors, answers } = await open(browser, lang, width);
    const dlg = await bindDialog(page, farm);

    // ---- web_apps: the header, paste (refusals, then a good URL), "0 = the setting", http → no certificate
    const web = dlg.locator('[data-testid="olist"][data-param="web_apps"]');
    await expect(web.getByTestId('sp-web-nocred')).toHaveText(tr('infra.s7.web.noCredential', {}, lang));
    await expect(web.getByTestId('sp-web-vhost')).toHaveText(tr('infra.s7.web.vhostHint', {}, lang));
    await web.getByTestId('olist-add').click();
    const row0 = web.locator('[data-testid="olist-item"][data-index="0"]');
    await pasteUrl(row0, `https://qa-user:not-sent@intranet.example.test:${h.port}/`);
    await expect(row0.getByTestId('sp-web-paste-error')).toHaveAttribute('data-error', 'userinfo');
    await expect(row0.getByTestId('sp-web-paste-error')).toHaveText(tr('infra.s7.web.pasteErr.userinfo', {}, lang));
    await pasteUrl(row0, `https://192.0.2.10:${h.port}/`);
    await expect(row0.getByTestId('sp-web-paste-error')).toHaveAttribute('data-error', 'ip');
    await pasteUrl(row0, `https://intranet.example.test:${h.port}/`);
    await expect(row0.getByTestId('sp-web-paste-error')).toHaveCount(0);
    await expect(row0.getByTestId('olist-field-host')).toHaveValue('intranet.example.test');
    await expect(row0.getByTestId('olist-field-scheme')).toHaveValue('https');
    await expect(row0.getByTestId('olist-field-port')).toHaveValue(String(h.port));
    await expect(row0.getByTestId('olist-field-path')).toHaveValue('/');
    await expect(row0.getByTestId('sp-web-host-hint')).toHaveText(tr('infra.s7.web.vhostHint', {}, lang));
    for (const f of ['warning_ms', 'down_ms']) await expect(row0.locator(`[data-testid="sp-web-bound"][data-field="${f}"]`)).toHaveAttribute('data-follows', 'true');
    await web.getByTestId('olist-add').click();
    const row1 = web.locator('[data-testid="olist-item"][data-index="1"]');
    await pasteUrl(row1, `http://teams.example.test:${h.httpPort}/`);
    await expect(row1.getByTestId('olist-field-scheme')).toHaveValue('http');
    await expect(row1.getByTestId('sp-web-cert-http')).toHaveText(tr('infra.s7.web.certHttp', {}, lang));

    // ---- sql_instances: the binding-list picker, the content-database pattern's live count
    const blist = dlg.locator('[data-testid="blist"][data-param="sql_instances"]');
    await expect(blist.getByTestId('blist-empty')).toBeVisible();
    await expect(dlg.getByTestId('sp-cdb-live')).toHaveAttribute('data-state', 'noinstances');
    await blist.getByTestId('blist-picker').selectOption(String(sqlBinding));
    await expect(blist.locator(`[data-testid="blist-item"][data-id="${sqlBinding}"]`)).toBeVisible();
    await expect(dlg.getByTestId('sp-cdb-live')).toHaveAttribute('data-state', 'ok', { timeout: 30_000 });
    await expect(dlg.getByTestId('sp-cdb-live')).toHaveAttribute('data-count', String(SE.contentDbs.length));

    // ---- the seed (SharePoint servers with a stored identity) and a server added by name
    const seed = dlg.getByTestId('sp-seed');
    await expect(seed.getByTestId('sp-seed-nocred')).toHaveText(tr('infra.s7.seed.noCredential', {}, lang));
    await expect(dlg.getByTestId('bind-preview-run')).toBeDisabled(); // no seed yet
    const options = await seed.getByTestId('sp-seed-select').locator('option').evaluateAll((os) => os.map((o) => (o as HTMLOptionElement).value));
    for (const s of [...SE.servers, SE.other]) expect(options, s).toContain(String(ids[s]));
    await seed.getByTestId('sp-seed-select').selectOption(String(ids['QA-SPSE-01']));
    await seed.getByTestId('sp-name-input').fill('192.0.2.7');
    await seed.getByTestId('sp-name-add').click();
    await expect(seed.getByTestId('sp-name-bad')).toContainText('192.0.2.7');
    await seed.getByTestId('sp-name-input').fill(SE.other);
    await seed.getByTestId('sp-name-add').click();
    await expect(seed.getByTestId('sp-name')).toHaveText([new RegExp(SE.other.toLowerCase())]);

    // ---- the dry run: what is sent, the block, nothing requested from a web application, nothing stored
    await spClearLog(h);
    // [1.11 stage B] the dialog links through POST /api/devices/{id}/template-links: `bind` is the 1.10 body
    // without `template_id`, the response's `result` the 1.10 preview
    const dryReq = page.waitForRequest(isLinkPost(farm));
    const dryRes = page.waitForResponse((r) => isLinkPost(farm)(r.request()));
    await dlg.getByTestId('bind-preview-run').click();
    const linkBody = (await dryReq).postDataJSON();
    expect(linkBody.template_id).toBe('sharepoint_farm');
    const body = linkBody.bind;
    expect(body.dry_run).toBe(true);
    expect(body.sharepoint).toEqual({ seed_device_id: ids['QA-SPSE-01'], add_by_name: [SE.other.toLowerCase()] });
    expect(body.params.sql_instances).toEqual([sqlBinding]);
    expect(body.params.web_apps.map((w: any) => [w.host, w.scheme, Number(w.port), w.path])).toEqual([
      ['intranet.example.test', 'https', h.port, '/'],
      ['teams.example.test', 'http', h.httpPort, '/'],
    ]);
    for (const w of body.params.web_apps) expect(JSON.stringify(w)).not.toMatch(/not-sent|qa-user/);
    const pv = (await (await dryRes).json()).result.sharepoint;
    const block = dlg.getByTestId('sp-bind');
    await expect(block).toBeVisible({ timeout: 90_000 });
    await expect(block.getByTestId('sp-bind-seed')).toContainText('QA-SPSE-01');
    await expect(block.getByTestId('sp-bind-farm-id')).toContainText(SE.farmId);
    await expect(block.getByTestId('sp-bind-version')).toContainText(SE.build);
    await expect(block.getByTestId('sp-bind-version').getByTestId('version-badge')).toHaveAttribute('data-status', 'supported');
    expect(pv.version).toMatchObject({ build: SE.build, product: 'se', version_status: 'supported' });
    // the servers: the farm's three by identity (the seed among them), the typed name; never the other farm by identity
    const srv = (n: string) => block.locator(`[data-testid="sp-server"][data-server="${n}"]`);
    await expect(block.getByTestId('sp-server')).toHaveCount(4);
    for (const s of SE.servers) {
      await expect(srv(s)).toHaveAttribute('data-action', 'link');
      await expect(srv(s).getByTestId('sp-source')).toHaveAttribute('data-source', 'farm_id');
      await expect(srv(s)).toContainText(SE.build);
    }
    await expect(srv('QA-SPSE-03')).toContainText('ApplicationWithSearch');
    const typed = srv(SE.other.toLowerCase());
    await expect(typed.getByTestId('sp-source')).toHaveAttribute('data-source', 'by_name');
    await expect(typed.getByTestId('sp-source')).toContainText(tr('infra.s7.bind.source.by_name', {}, lang));
    expect(pv.servers.filter((s: any) => s.source === 'farm_id').map((s: any) => s.name).sort()).toEqual([...SE.servers]);
    // the web applications and their requests per pass (decision 1: farm + one per member + the certificate)
    const members = pv.servers.length;
    expect(pv.web_apps).toEqual([
      { id: expect.any(String), host: 'intranet.example.test', checks: 1 + members + 1, member_checks: members },
      { id: expect.any(String), host: 'teams.example.test', checks: 1 + members, member_checks: members },
    ]);
    const wa = block.getByTestId('sp-bind-webapp');
    await expect(wa).toHaveCount(2);
    for (const [i, w] of pv.web_apps.entries()) {
      await expect(wa.nth(i)).toContainText(w.host);
      await expect(wa.nth(i)).toContainText(tr('infra.s7.bind.checks', { count: w.checks, n: String(w.checks) }, lang));
    }
    const cap = block.getByTestId('sp-bind-member-cap');
    await expect(cap).toHaveAttribute('data-member', String(2 * members));
    await expect(cap).toHaveAttribute('data-over', 'false');
    await expect(cap.getByTestId('sp-bind-member-cap-setting')).toHaveAttribute('data-setting', 'infra_each_member_requests_max');
    // the SQL instance and its content databases (the server's count, decision 4)
    expect(pv.sql_instances).toEqual([{ binding_id: sqlBinding, label: expect.any(String), content_dbs: SE.contentDbs.length }]);
    await expect(block.getByTestId('sp-bind-sql-row')).toContainText(
      tr('infra.s7.bind.contentDbs', { count: SE.contentDbs.length, n: String(SE.contentDbs.length) }, lang),
    );
    expect(await spRequests(h), 'a dry run without "probe" sends no web-application request').toEqual([]);
    expect(await bindings(farm)).toEqual([]);

    // ---- the choices: QA-SPSE-01 / -02 linked without new bindings, QA-SPSE-03 and the typed name skipped
    for (const s of ['QA-SPSE-01', 'QA-SPSE-02']) {
      await srv(s).getByRole('checkbox', { name: tr('infra.s7.bind.bindWindows', {}, lang) }).uncheck();
      await srv(s).getByRole('checkbox', { name: tr('infra.s7.bind.bindSharePoint', {}, lang) }).uncheck();
    }
    await srv('QA-SPSE-03').getByTestId('sp-action').selectOption('skip');
    await typed.getByTestId('sp-action').selectOption('skip');
    await expect(block.getByTestId('sp-counts')).toHaveText(tr('infra.s6.bind.counts', { link: '2', create: '0', skip: '2' }, lang));
    const sent = page.waitForRequest((r) => r.method() === 'POST' && /\/api\/infra\/sharepoint\/\d+\/members$/.test(new URL(r.url()).pathname));
    await dlg.getByTestId('bind-apply').click();
    const req = await sent;
    const confirm = req.postDataJSON();
    const answered = await req.response();
    expect(answered?.status()).toBe(200);
    expect(await answered!.json()).toMatchObject({ linked: 2, created: 0, bound: 0, skipped: 2 });
    await expect(dlg).toHaveCount(0, { timeout: 60_000 });
    const by = Object.fromEntries(confirm.items.map((i: any) => [i.server, i]));
    expect(by['QA-SPSE-01']).toEqual({ server: 'QA-SPSE-01', action: 'link', device_id: ids['QA-SPSE-01'], bind: [] });
    expect(by['QA-SPSE-02']).toEqual({ server: 'QA-SPSE-02', action: 'link', device_id: ids['QA-SPSE-02'], bind: [] });
    expect(by['QA-SPSE-03']).toMatchObject({ action: 'skip', bind: [] });
    expect(by[SE.other.toLowerCase()]).toMatchObject({ action: 'skip', bind: [] });
    expect(confirm.add_by_name).toEqual([SE.other.toLowerCase()]);
    const bs = await bindings(farm);
    expect(bs.map((b) => b.template_id)).toEqual(['sharepoint_farm']);
    // [1.11 stage D] H1: the farm read is removed (404); the stored rows and the link's params say the same
    expect((await admin.ctx.get(`/api/infra/sharepoint/${bs[0].id}`)).status()).toBe(404);
    // the stored rows offer the farm's servers that are not members yet (backend farm.members_preview): the skipped
    // QA-SPSE-03 only, never the two linked, never the other farm's server
    const rows = (await admin.get(`/api/infra/sharepoint/${bs[0].id}/members/preview`)).items as any[];
    const offered = rows.filter((r) => r.source === 'farm_id');
    for (const r of offered) expect(r.farm_id, r.name).toBe(SE.farmId);
    expect(offered.map((r) => [r.name, r.device_id])).toEqual([['QA-SPSE-03', ids['QA-SPSE-03']]]);
    // the farm's `servers` view reads its members' setup rows
    const servers = JSON.stringify((await admin.get(`/api/bindings/${bs[0].id}/views/servers?limit=100`)).rows);
    for (const s of ['QA-SPSE-01', 'QA-SPSE-02']) expect(servers).toContain(s);
    expect(servers).not.toContain(SE.other);
    expect(bs[0].params.sql_instances).toEqual([sqlBinding]);
    // the linked servers kept exactly their own binding (nothing new bound)
    for (const s of ['QA-SPSE-01', 'QA-SPSE-02']) expect((await bindings(ids[s])).map((b) => b.template_id)).toEqual(['sharepoint_server']);

    // ---- a second device of the same farm: told which device already monitors it
    const farm2 = await farmDevice(admin, h, root, 'qa-i38-farm2');
    devices.add(farm2);
    const dlg2 = await bindDialog(page, farm2);
    await dlg2.getByTestId('sp-seed').getByTestId('sp-seed-select').selectOption(String(ids['QA-SPSE-02']));
    await dlg2.getByTestId('bind-preview-run').click();
    await expect(dlg2.getByTestId('sp-bind')).toBeVisible({ timeout: 60_000 });
    await dlg2.getByTestId('bind-apply').click(); // 409 sharepoint_farm_bound
    const bound = dlg2.getByTestId('sp-farm-bound');
    await expect(bound).toBeVisible({ timeout: 60_000 });
    await expect(bound).toContainText(tr('infra.s7.bind.farmBound', {}, lang));
    await expect(bound.getByRole('link')).toHaveAttribute('href', `/devices/${farm}`);
    await page.keyboard.press('Escape');
    expect(await bindings(farm2)).toEqual([]);

    // ---- read-only proofs
    await expectHttpReadOnly(h);
    for (const s of SE.servers) await expectServerReadOnly(lab!.servers[s]);
    for (const a of answers) {
      for (const s of Object.values(lab!.servers)) expect(a).not.toContain(s.password);
      expect(a).not.toContain(tds!.password);
    }
    expect(errors).toEqual([]);
    await page.context().close();
    for (const d of [farm, farm2]) {
      await deleteSpDevice(admin, d);
      devices.delete(d);
    }
  });
}

// ------------------------------------------------------------------------------------------------ seed errors
for (const [lang, width] of [['he', 1280], ['en', 390]] as const) {
  test(`a seed without SharePoint (a plain Windows server): 422 seed_not_sharepoint_server at the seed picker; nothing stored — ${lang}, ${width} px`, async ({ browser }) => {
    test.setTimeout(240_000);
    if (!plain) {
      plain = await startWinrmSim({ version: '2022' });
      const d = await serverDevice(admin, plain, root, 'nonadmin', 'qa-i38-win');
      devices.add(d.id);
      await bindServer(admin, d.id);
    }
    const winDev = (await admin.get('/api/infra/servers?limit=200')).items.find((x: any) => x.device_name.startsWith('qa-i38-win'));
    expect(winDev, 'the plain Windows server is listed').toBeTruthy();
    const farm = await farmDevice(admin, lab!.http, root, 'qa-i38-farm3');
    devices.add(farm);
    // the API: the farm device itself as its seed → 422 at the seed field; a plain server → seed_not_sharepoint_server
    const self = await admin.ctx.fetch(`/api/devices/${farm}/bindings`, { method: 'POST', data: { template_id: 'sharepoint_farm', dry_run: true, sharepoint: { seed_device_id: farm } } });
    expect(self.status()).toBe(422);
    expect((await self.json()).error.details[0].loc).toEqual(['body', 'sharepoint', 'seed_device_id']);
    const { page, errors } = await open(browser, lang, width);
    const dlg = await bindDialog(page, farm);
    const seed = dlg.getByTestId('sp-seed');
    await seed.getByTestId('sp-seed-select').selectOption(String(winDev.device_id));
    await dlg.getByTestId('bind-preview-run').click();
    await expect(seed.getByTestId('sp-seed-error')).toHaveText(tr('infra.s7.seed.notSharePoint', {}, lang), { timeout: 60_000 });
    await expect(dlg.getByTestId('sp-bind')).toHaveCount(0);
    await page.keyboard.press('Escape');
    expect(await bindings(farm)).toEqual([]);
    expect(errors).toEqual([]);
    await page.context().close();
    await deleteSpDevice(admin, farm);
    devices.delete(farm);
  });
}
