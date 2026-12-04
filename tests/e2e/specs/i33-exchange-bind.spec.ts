// [infra-S6] i33 — binding an Exchange organisation and an Exchange server (plan S6-Q2; api.md § [infra-S6]
// `BindingPreview.exchange`, `POST …/members`, the `exchange_endpoints` companion; architecture § IT.11.10). Real
// backend + the fake AD with the synthetic organisation (tests/sim/ldap/exchange.yaml) and the WS-Man sim as an
// Exchange server (lib/exchangeSim.ts), he / en at 1280 / 390:
// - the bind dialog of an organisation (service) device with an `ldap` credential offers `exchange_org`; the dry run
//   shows the `exchange` block: the organisation, each version with its server count and support badge, the DAGs and the number of databases, and every server with its DNS name, version and DAG and what
//   happens to it — link (found by DNS name), create, skip; an ambiguous match is skipped and lists its candidates;
//   nothing is stored before apply;
// - apply with the choices made on screen (a candidate picked to link, a server skipped, binds unticked): the binding,
//   then the member confirm with exactly those rows; the members, their `exchange_server` / `exchange_endpoints`
//   bindings as chosen; applying it on a second device of the same organisation is refused, naming the device that
//   already has it;
// - an Exchange server's bind dialog offers the `exchange_endpoints` companion (its own params and preview); apply
//   binds both;
// - the read-only proof: searches only on the directory (no write-type request), only read-only WS-Man operations;
//   no password in any API answer.
// No global-empty assertion. Restores every toggle / preference it changes and deletes what it creates.
import { expect, test, type Browser, type Page } from '@playwright/test';
import { ADMIN, Api, BASE_URL, apiAs, defaultGroupId, loginViaApi, uid } from '../lib/helpers';
import { publicFeatures, restoreAccount, saveAccount, setFeatures, setLook, tr, type AccountState } from '../lib/dash';
import { expectReadOnly as expectWinrmReadOnly, startWinrmSim, winrmCredentials, type WinrmSim } from '../lib/winrmSim';
import {
  ORG,
  collectNow,
  deleteExchangeDevice,
  expectLdapReadOnly,
  ldapCredentials,
  startExchangeAd,
  type ExchangeAd,
} from '../lib/exchangeSim';

test.describe.configure({ mode: 'serial' });

type Lang = 'en' | 'he';
const FEATURES = ['infra_applications', 'infra_servers'] as const;
let admin: Api;
let was: Record<string, boolean> = {};
let state: AccountState | null = null;
let root = 0;
let ad: ExchangeAd | null = null;
let winrm: WinrmSim | null = null;
const devices = new Set<number>();

test.beforeAll(async () => {
  admin = await apiAs();
  const f = await publicFeatures(admin);
  test.skip(!('infra_applications' in f), 'the backend does not register infra_applications');
  was = Object.fromEntries(FEATURES.map((n) => [n, !!f[n]]));
  await setFeatures(admin, { infra_applications: true, infra_servers: true });
  root = await defaultGroupId(admin);
  ad = await startExchangeAd();
});

test.afterAll(async ({ browser }) => {
  for (const d of devices) await deleteExchangeDevice(admin, d).catch(() => undefined);
  ad?.stop();
  winrm?.stop();
  if (Object.keys(was).length) await setFeatures(admin, was);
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

async function device(name: string, host: string, kind: 'server' | 'service'): Promise<number> {
  const d = await admin.post('/api/devices', { group_id: root, name, host, auto_sensors: [], infra_kind: kind });
  devices.add(d.id);
  return d.id;
}
async function orgDevice(): Promise<number> {
  const id = await device(uid('qa-i33-org'), 'qa-exorg.example.test', 'service');
  await admin.put(`/api/devices/${id}/node-credentials/ldap`, { credentials: ldapCredentials(ad!) });
  return id;
}
const bindings = async (dev: number): Promise<any[]> => (await admin.get(`/api/devices/${dev}/bindings`)).items ?? [];
/** Devices named exactly `name` (the names the member confirm gives created devices). */
const named = async (name: string): Promise<any[]> =>
  ((await admin.get(`/api/devices?q=${encodeURIComponent(name)}&page_size=200`)).items ?? []).filter((d: any) => d.name === name);

/** The bind dialog of `dev` with `tpl` chosen (and, optionally, the dry run done). */
async function bindDialog(page: Page, dev: number, tpl: string) {
  await page.goto(`/devices/${dev}?tab=bindings`);
  await page.getByTestId('bind-open').click();
  const dlg = page.getByRole('dialog');
  await dlg.getByTestId('bind-template').selectOption(tpl);
  return dlg;
}

// ------------------------------------------------------------------------------------------------ the organisation
for (const [lang, width] of [['en', 1280], ['he', 390]] as const) {
  test(`exchange_org: the preview (organisation, versions, DAGs, servers), link / create / skip, apply → members — ${lang}, ${width} px`, async ({ browser }) => {
    test.setTimeout(300_000);
    const org = await orgDevice();
    // QA-EXSE-01 is found by its DNS name; QA-EX19-02 matches two devices by its short name (ambiguous)
    const ex1 = await device(uid('qa-i33-exse01'), 'qa-exse-01.example.test', 'server');
    const amb = [await device('QA-EX19-02', '192.0.2.93', 'server'), await device('QA-EX19-02', '192.0.2.94', 'server')];
    const api = await admin.post(`/api/devices/${org}/bindings`, { template_id: 'exchange_org', dry_run: true });
    const ex = api.exchange;
    expect(ex.org?.name).toBe(ORG);
    expect(Object.fromEntries(ex.servers.map((s: any) => [s.name, s.action]))).toEqual({
      'QA-EX16-01': 'create',
      'QA-EX19-01': 'create',
      'QA-EX19-02': 'skip',
      'QA-EXSE-01': 'link',
      'QA-EXSE-02': 'create',
    });
    expect(ex.servers.find((s: any) => s.name === 'QA-EX19-02').candidates.map((c: any) => c.device_id).sort()).toEqual([...amb].sort());

    const { page, errors, answers } = await open(browser, lang, width);
    const dlg = await bindDialog(page, org, 'exchange_org');
    await dlg.getByTestId('bind-preview-run').click();
    const block = dlg.getByTestId('exchange-bind');
    await expect(block).toBeVisible({ timeout: 60_000 });
    await expect(block.getByTestId('exchange-bind-org')).toHaveText(`${tr('infra.s6.ldap.org', {}, lang)} ${ORG}`);
    // versions with their support: SE supported, 2019 / 2016 best effort
    const versions = block.getByTestId('exchange-version');
    await expect(versions).toHaveCount(ex.versions.length);
    for (const v of ex.versions) {
      const row = versions.filter({ hasText: v.version });
      await expect(row.getByTestId('version-badge')).toHaveAttribute('data-status', v.version_status);
      await expect(row).toContainText(tr('infra.s6.bind.servers', { count: v.servers, n: String(v.servers) }, lang));
    }
    // (each version's support: i34's known-defect check DEFECT_VERSIONS; here the badge follows the API)
    expect(ex.versions.map((v: any) => v.version).sort()).toEqual(['15.1.2507.6', '15.2.1748.10', '15.2.2562.17']);
    await expect(block.getByTestId('exchange-summary')).toContainText(tr('infra.s6.bind.dags', { count: 2, n: '2' }, lang));
    await expect(block.getByTestId('exchange-summary')).toContainText('QA-DAG-19');
    await expect(block.getByTestId('exchange-summary')).toContainText('QA-DAG-SE');
    await expect(block.getByTestId('exchange-summary')).toContainText(tr('infra.s6.bind.databases', { count: ex.databases, n: String(ex.databases) }, lang));
    // the servers: DNS name, version, DAG, and what happens to each
    const row = (n: string) => block.locator(`[data-testid="exchange-server"][data-server="${n}"]`);
    await expect(block.getByTestId('exchange-server')).toHaveCount(5);
    for (const s of ex.servers) {
      await expect(row(s.name)).toHaveAttribute('data-action', s.action);
      await expect(row(s.name)).toContainText(s.dns_name);
      if (s.version) await expect(row(s.name)).toContainText(s.version);
      if (s.dag) await expect(row(s.name)).toContainText(s.dag);
    }
    await expect(row('QA-EX19-02').getByTestId('exchange-ambiguous')).toHaveText(tr('infra.s6.bind.ambiguous', {}, lang));
    await expect(block.getByTestId('exchange-counts')).toHaveText(tr('infra.s6.bind.counts', { link: '1', create: '3', skip: '1' }, lang));
    // nothing is stored by the preview
    expect(await bindings(org)).toEqual([]);
    for (const n of ['QA-EXSE-02', 'QA-EX19-01', 'QA-EX16-01']) expect(await named(n), n).toEqual([]);

    // the choices: QA-EX19-02 linked to the first candidate, QA-EX16-01 skipped, QA-EXSE-02 without its endpoints,
    // QA-EX19-01 created but not monitored
    await row('QA-EX19-02').getByTestId('exchange-action').selectOption('link');
    await expect(dlg.getByTestId('bind-apply')).toBeDisabled(); // a link needs a device
    await row('QA-EX19-02').getByTestId('exchange-candidate').selectOption(String(amb[0]));
    await row('QA-EX16-01').getByTestId('exchange-action').selectOption('skip');
    await row('QA-EXSE-02').getByRole('checkbox', { name: tr('infra.s6.bind.bindEndpoints', {}, lang) }).uncheck();
    await row('QA-EX19-01').getByRole('checkbox', { name: tr('infra.s6.bind.bindServer', {}, lang) }).uncheck();
    await expect(row('QA-EX19-01').getByRole('checkbox', { name: tr('infra.s6.bind.bindEndpoints', {}, lang) })).toBeDisabled();
    await expect(block.getByTestId('exchange-counts')).toHaveText(tr('infra.s6.bind.counts', { link: '2', create: '2', skip: '1' }, lang));
    const sent = page.waitForRequest((r) => r.method() === 'POST' && /\/api\/infra\/exchange\/\d+\/members$/.test(new URL(r.url()).pathname));
    await dlg.getByTestId('bind-apply').click();
    const members = (await sent).postDataJSON();
    await expect(dlg).toHaveCount(0, { timeout: 60_000 });
    const by = Object.fromEntries(members.items.map((i: any) => [i.server, i]));
    expect(by['QA-EXSE-01']).toMatchObject({ action: 'link', device_id: ex1, bind: ['exchange_server', 'exchange_endpoints'] });
    expect(by['QA-EX19-02']).toMatchObject({ action: 'link', device_id: amb[0], bind: ['exchange_server', 'exchange_endpoints'] });
    expect(by['QA-EXSE-02']).toMatchObject({ action: 'create', group_id: root, bind: ['exchange_server'] });
    expect(by['QA-EX19-01']).toMatchObject({ action: 'create', group_id: root, bind: [] });
    expect(by['QA-EX16-01']).toMatchObject({ action: 'skip', bind: [] });

    const bs = await bindings(org);
    expect(bs.map((b) => b.template_id)).toEqual(['exchange_org']);
    // DEFECT_BIND_MEMBERS (reported): the confirm right after the apply is checked against the stored `servers` set,
    // which the first collection writes, so it is refused (422 unknown_server; the dialog's toast says the servers
    // were not linked). Until fixed, the same choices are confirmed again from the card ("Review servers…") after the
    // first collection; the defect itself is the known-defect test at the end of this file.
    if ((await admin.get(`/api/infra/exchange/${bs[0].id}`)).members.length === 0) {
      await expect(page.getByText(tr('infra.s6.bind.membersFailed', { reason: '' }, lang).split(':')[0])).toBeVisible();
      await collectNow(admin, org, 'ldap');
      await page.goto(`/devices/${org}`);
      await page.locator(`[data-testid="ex-card"][data-binding="${bs[0].id}"]`).getByTestId('ex-members-open').click();
      const md = page.getByTestId('ex-members-dialog');
      const mrow = (n: string) => md.locator(`[data-testid="exchange-server"][data-server="${n}"]`);
      await expect(md.getByTestId('exchange-server')).toHaveCount(5);
      await mrow('QA-EX19-02').getByTestId('exchange-action').selectOption('link');
      await mrow('QA-EX19-02').getByTestId('exchange-candidate').selectOption(String(amb[0]));
      await mrow('QA-EX16-01').getByTestId('exchange-action').selectOption('skip');
      await mrow('QA-EXSE-02').getByRole('checkbox', { name: tr('infra.s6.bind.bindEndpoints', {}, lang) }).uncheck();
      await mrow('QA-EX19-01').getByRole('checkbox', { name: tr('infra.s6.bind.bindServer', {}, lang) }).uncheck();
      const again = page.waitForRequest((r) => r.method() === 'POST' && /\/api\/infra\/exchange\/\d+\/members$/.test(new URL(r.url()).pathname));
      await md.getByTestId('ex-members-do').click();
      const body = (await again).postDataJSON();
      expect(body.items.map((i: any) => [i.server, i.action, i.bind])).toEqual(members.items.map((i: any) => [i.server, i.action, i.bind]));
      await expect(md).toHaveCount(0);
    }
    const o = await admin.get(`/api/infra/exchange/${bs[0].id}`);
    for (const m of o.members) devices.add(m.device_id);
    const ids = Object.fromEntries(o.members.map((m: any) => [m.device_id, m.name]));
    expect(Object.keys(ids).map(Number)).toEqual(expect.arrayContaining([ex1, amb[0]]));
    expect(Object.keys(ids).map(Number)).not.toContain(amb[1]);
    expect(o.members).toHaveLength(4);
    const created = o.members.filter((m: any) => m.device_id !== ex1 && m.device_id !== amb[0]);
    expect(created.map((m: any) => m.name).sort()).toEqual(['QA-EX19-01', 'QA-EXSE-02']);
    const tpls = async (dev: number) => (await bindings(dev)).map((b) => b.template_id).sort();
    expect(await tpls(ex1)).toEqual(['exchange_endpoints', 'exchange_server']);
    expect(await tpls(amb[0])).toEqual(['exchange_endpoints', 'exchange_server']);
    expect(await tpls(amb[1])).toEqual([]);
    expect(await tpls(created.find((m: any) => m.name === 'QA-EXSE-02').device_id)).toEqual(['exchange_server']);
    expect(await tpls(created.find((m: any) => m.name === 'QA-EX19-01').device_id)).toEqual([]);
    expect(await named('QA-EX16-01')).toEqual([]);

    // a second device of the same organisation: told which device already monitors it
    const org2 = await orgDevice();
    const dlg2 = await bindDialog(page, org2, 'exchange_org');
    await dlg2.getByTestId('bind-preview-run').click();
    await expect(dlg2.getByTestId('exchange-bind')).toBeVisible({ timeout: 60_000 }); // the preview reads it again
    await dlg2.getByTestId('bind-apply').click(); // the apply refuses a second binding of the organisation (409)
    const bound = dlg2.getByTestId('exchange-org-bound');
    await expect(bound).toBeVisible({ timeout: 60_000 });
    await expect(bound).toContainText(tr('infra.s6.bind.orgBound', {}, lang));
    await expect(bound.getByRole('link')).toHaveAttribute('href', `/devices/${org}`);
    await page.keyboard.press('Escape');
    expect(await bindings(org2)).toEqual([]);

    const searches = await expectLdapReadOnly(ad!);
    expect(searches).toBeGreaterThan(0);
    for (const a of answers) expect(a).not.toContain(ad!.password);
    expect(errors).toEqual([]);
    await page.context().close();
    // the next combination starts afresh (its servers would otherwise be found and linked)
    for (const d of [org, org2, ...Object.keys(ids).map(Number), ...amb]) {
      await deleteExchangeDevice(admin, d);
      devices.delete(d);
    }
  });
}

// ------------------------------------------------------------------------------------------------ the server + companion
for (const [lang, width] of [['he', 1280], ['en', 390]] as const) {
  test(`exchange_server: the endpoints companion offered with its params and preview; apply binds both — ${lang}, ${width} px`, async ({ browser }) => {
    test.setTimeout(240_000);
    winrm ??= await startWinrmSim({ version: '2025', exchange: 'QA-EXSE-01' });
    const dev = await device(uid('qa-i33-exsrv'), 'localhost', 'server');
    await admin.put(`/api/devices/${dev}/node-credentials/winrm`, { credentials: winrmCredentials(winrm) });
    const { page, errors, answers } = await open(browser, lang, width);
    const dlg = await bindDialog(page, dev, 'exchange_server');
    const comp = dlg.getByTestId('bind-companion');
    await expect(comp).toBeVisible();
    await expect(comp).toContainText(tr('infra.s6.companion.offer', {}, lang));
    await expect(comp).toContainText(tr('infra.s6.companion.hint', {}, lang));
    await comp.getByRole('checkbox').check();
    // the companion's own params (item 25: 0 = follow the setting)
    for (const p of ['cert_warning_days', 'cert_down_days']) await expect(comp.locator(`[data-param="${p}"], [name="${p}"], #param-${p}`).first()).toBeVisible();
    await dlg.getByTestId('bind-preview-run').click();
    await expect(dlg.locator('[data-testid="bind-companion-preview"][data-template="exchange_endpoints"]')).toBeVisible({ timeout: 90_000 });
    expect(await bindings(dev)).toEqual([]);
    await dlg.getByTestId('bind-apply').click();
    await expect(dlg).toHaveCount(0, { timeout: 60_000 });
    expect((await bindings(dev)).map((b) => b.template_id).sort()).toEqual(['exchange_endpoints', 'exchange_server']);
    await expectWinrmReadOnly(winrm);
    for (const a of answers) expect(a).not.toContain(winrm.password);
    expect(errors).toEqual([]);
    await page.context().close();
    await deleteExchangeDevice(admin, dev);
    devices.delete(dev);
  });
}


// ------------------------------------------------------------------------------------------------ known defect
// DEFECT_BIND_MEMBERS (reported, S6-Q2): `POST …/members` right after the `exchange_org` binding is created (what the
// bind dialog's apply does) answers 422 unknown_server: the "current preview" is the stored `servers` set, empty until
// the first collection. Expected to fail until fixed (then remove `test.fail` and the card path above).
test('known defect: the members confirm right after the apply links the servers', async () => {
  test.fail(true, 'DEFECT_BIND_MEMBERS: members confirm checked against a set the first collection writes');
  const org = await orgDevice();
  try {
    const b = await admin.post(`/api/devices/${org}/bindings`, { template_id: 'exchange_org', dry_run: false });
    const r = await admin.ctx.fetch(`/api/infra/exchange/${b.id}/members`, {
      method: 'POST',
      data: { items: ['QA-EX16-01', 'QA-EX19-01', 'QA-EX19-02', 'QA-EXSE-01', 'QA-EXSE-02'].map((n) => ({ server: n, action: 'skip', bind: [] })) },
    });
    expect(r.status(), await r.text()).toBe(200);
  } finally {
    await deleteExchangeDevice(admin, org);
    devices.delete(org);
  }
});
