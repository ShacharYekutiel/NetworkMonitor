// [infra-S3] i23 — Windows credential, connection test, bind dialog and the privilege block (plan S3-Q2; api.md
// § [infra-S3] Endpoints: connection test kind `winrm`, bind dry run `winrm: WinrmPreview`, apply body
// `winrm.accept_risk_digest`; architecture § IT.8.6 / IT.8.7). Real backend + the WS-Man simulator
// (tests/sim/winrm, Server 2022 fixture, Basic over HTTPS with the test CA), he / en at 1280 / 390:
// - the device editor's WinRM section saves the credential (write-only password) and its connection test shows the
//   steps resolve … privileges ok, the OS caption / version and the read-only privilege report;
// - the same test with the `no_rmu` account fails with the "not in Remote Management Users" reason (he / en text);
// - bind dialog with the `nonadmin` account: the winrm block (about, support badge, privileges read-only, set
//   counts), apply → bound, collecting;
// - bind dialog with the `domain_admin` account: excess (registry write), the explicit accept step; applied without
//   it → bound **blocked** (only the privilege calls reach the server); accepted on the device card → collects;
//   withdrawn → blocked again;
// - the request log of the simulator holds only read-only operations, and never the run's password.
// Steps whose backend has not landed skip with the plan task named (S3-04 connection test / privileges, S3-08
// servers API, S3-09 bind block); every step is written against the contract.
import { expect, test, type Browser, type Page } from '@playwright/test';
import { ADMIN, Api, BASE_URL, apiAs, defaultGroupId, loginViaApi, openServiceBind } from '../lib/helpers';
import { restoreAccount, saveAccount, setLook, tr, useInfra, type AccountState } from '../lib/dash';
import {
  clearSimLog,
  expectReadOnly,
  serverDevice,
  simLog,
  startWinrmSim,
  windowsBackendMissing,
  winrmCredentials,
  type WinrmSim,
} from '../lib/winrmSim';

test.describe.configure({ mode: 'serial' });

type Lang = 'en' | 'he';
let admin: Api;
let sim: WinrmSim | null = null;
let root = 0;
let state: AccountState | null = null;
const cleanup: (() => Promise<unknown>)[] = [];

test.beforeAll(async () => {
  test.setTimeout(120_000);
  admin = await apiAs();
  // [1.11 stage D] no area toggle any more (api.md § [1.11 stage D] "What is removed"): nothing to turn on
  const missing = await windowsBackendMissing(admin, ['credential']);
  test.skip(!!missing, `S3 backend not complete: ${missing}`);
  // the device editor's WinRM credential section is shown once infrastructure is in use (1.10: with infra_servers
  // ON); the first test edits the credential before this spec links anything, so a scratch link makes the install
  // "in use" the stage D way (removed in afterAll). Until 3a2b345e this spec got that from i17's vCenter link, which
  // i17 left behind and the network-only specs of the shard tripped over.
  const inUse = await useInfra(admin, 'qa-i23-inuse');
  cleanup.push(() => inUse.cleanup());
  sim = await startWinrmSim({ version: '2022' });
  root = await defaultGroupId(admin);
});

test.afterAll(async ({ browser }) => {
  for (const c of cleanup.reverse()) await c().catch(() => undefined);
  if (state) {
    const ctx = await browser.newContext({ baseURL: BASE_URL });
    const p = await ctx.newPage();
    await loginViaApi(p, ADMIN, '/', { keepPrefs: true });
    await restoreAccount(p, state);
    await ctx.close();
  }
  if (sim) {
    await expectReadOnly(sim).catch((e) => test.info().annotations.push({ type: 'read-only proof', description: String(e) }));
    sim.stop();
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

async function device(profile: string): Promise<number> {
  const d = await serverDevice(admin, sim!, root, profile, `qa-i23-${profile.replace('_', '')}`);
  cleanup.push(async () => {
    const bs = await admin.get(`/api/devices/${d.id}/bindings`);
    for (const b of bs.items ?? bs) await admin.call('DELETE', `/api/bindings/${b.id}?sensors=delete&devices=delete`, undefined, [204, 404]);
    await admin.call('DELETE', `/api/devices/${d.id}`, undefined, [204, 404]);
  });
  return d.id;
}

const winrmState = async (dev: number): Promise<string | null> =>
  ((await admin.get(`/api/devices/${dev}/infra/collection`)).items ?? []).find((x: any) => x.source === 'winrm')?.state ?? null;

/** The bind dialog of `deviceId` with windows_server previewed (the winrm block shown). */
async function preview(page: Page, deviceId: number) {
  await page.goto(`/devices/${deviceId}?tab=bindings`);
  await openServiceBind(page, 'windows_server'); // [1.11 stage B] the one Templates entry point
  const dlg = page.getByRole('dialog');
  await dlg.getByTestId('bind-template').selectOption('windows_server');
  await dlg.getByTestId('bind-preview-run').click();
  await expect(dlg.getByTestId('winrm-bind')).toBeVisible({ timeout: 60_000 });
  return dlg;
}

/** Skips the test when the dry run has no `winrm` block yet (S3-09). */
async function needBindBlock(dev: number): Promise<any> {
  const p = await admin.post(`/api/devices/${dev}/bindings`, { template_id: 'windows_server', dry_run: true });
  test.skip(!('winrm' in p), 'pending S3-09: the bind preview has no `winrm` block yet');
  return p;
}

// ------------------------------------------------------------------------------------------------ credential + test
for (const [lang, width] of [['en', 1280], ['he', 390]] as const) {
  test(`device editor: WinRM credential saved write-only, connection test steps / about / privileges — ${lang}, ${width} px`, async ({ browser }) => {
    const missing = await windowsBackendMissing(admin, ['conntest']);
    test.skip(!!missing, `pending ${missing}`);
    const dev = await device('nonadmin');
    const nc = await admin.get(`/api/devices/${dev}/node-credentials`);
    const w = nc.items.find((i: any) => i.kind === 'winrm');
    expect(w.credentials.password_set).toBe(true);
    expect(JSON.stringify(nc)).not.toContain(sim!.password);
    const { page, errors } = await open(browser, lang, width);
    await page.goto(`/devices/${dev}`);
    await page.locator('main').getByRole('button', { name: tr('common.edit', {}, lang), exact: true }).first().click();
    const dlg = page.getByRole('dialog');
    const sec = dlg.getByTestId('winrm-section');
    await expect(sec).toBeVisible();
    await sec.getByTestId('winrm-test').click();
    // every answer of the connection test (status + body), so the "password never in an answer" check has data;
    // only the answers are kept (the request carries the typed password), nothing is logged
    const answers: string[] = [];
    const reading: Promise<void>[] = [];
    page.on('response', (r) => {
      if (!r.url().endsWith('/api/connection-profiles/test')) return;
      reading.push(r.text().then((t) => { answers.push(`${r.status()} ${t}`); }, () => undefined));
    });
    const td = page.getByRole('dialog').last();
    // the dialog tests the form's (manual) credential inline, so the stored password is not sent: it asks for it
    // once for this test and resends with it (fixed: FE 1ece58f, backend b659838)
    await td.getByTestId('winrm-test-run').click();
    const res = td.getByTestId('winrm-test-result');
    const pw = td.getByRole('textbox', { name: /password|סיסמה/i }).or(td.locator('input[type="password"]')).first();
    await expect(res.or(pw)).toBeVisible({ timeout: 60_000 });
    if (await pw.isVisible()) {
      await pw.fill(sim!.password);
      await td.getByTestId('winrm-test-run').click();
    }
    await expect(res).toBeVisible({ timeout: 60_000 });
    await expect(res).toContainText('Microsoft Windows Server 2022 Standard');
    await expect(res).toContainText('10.0.20348');
    await expect(td.getByTestId('winrm-test-reason')).toHaveCount(0);
    // the steps resolve … privileges, every one passed
    const steps = res.getByTestId('winrm-test-steps').locator('li');
    await expect(steps).toHaveCount(7);
    await expect(res.getByTestId('winrm-test-steps').locator('li[data-ok="false"]')).toHaveCount(0);
    await Promise.all(reading);
    expect(answers.length, 'the connection test answered').toBeGreaterThan(0);
    expect(answers.join(' '), 'the password typed for the test is never in an answer').not.toContain(sim!.password);
    expect(errors).toEqual([]);
    await page.context().close();
  });
}

test('API: connection test — read-only account ok; not in Remote Management Users → access_denied; nothing stored', async () => {
  const missing = await windowsBackendMissing(admin, ['conntest']);
  test.skip(!!missing, `pending ${missing}`);
  const dev = await device('nonadmin');
  const ok = await admin.post('/api/connection-profiles/test', { kind: 'winrm', device_id: dev });
  expect(ok.steps.map((s: any) => [s.step, s.ok])).toEqual([
    ['resolve', true], ['connect', true], ['tls', true], ['auth', true], ['identify', true], ['query', true], ['privileges', true],
  ]);
  expect(ok.privileges.state).toBe('read_only');
  expect(ok.certificate_sha256).toBe(sim!.ready.cert_sha256);
  const bad = await admin.ctx.post('/api/connection-profiles/test', { data: { kind: 'winrm', device_id: dev, credentials: winrmCredentials(sim!, 'no_rmu') } });
  expect(bad.status()).toBe(502);
  const e = (await bad.json()).error;
  expect(e.code).toBe('winrm_error');
  expect(e.details[0].reason).toBe('access_denied');
  expect(e.details[0].message_l10n.he).toBeTruthy();
  expect(JSON.stringify(e)).not.toContain(sim!.password);
  expect((await admin.get(`/api/devices/${dev}/bindings`)).items ?? []).toEqual([]);
});

// ------------------------------------------------------------------------------------------------ bind: read-only
for (const [lang, width] of [['en', 1280], ['he', 390], ['he', 1280], ['en', 390]] as const) {
  test(`bind dialog, read-only account: about, support, privileges, set counts, apply — ${lang}, ${width} px`, async ({ browser }) => {
    test.setTimeout(180_000);
    const dev = await device('nonadmin');
    const api = await needBindBlock(dev);
    expect(api.winrm.about).toMatchObject({ caption: 'Microsoft Windows Server 2022 Standard', version: '10.0.20348', product_type: 3 });
    expect(api.winrm.privileges.state).toBe('read_only');
    const { page, errors } = await open(browser, lang, width);
    const dlg = await preview(page, dev);
    await expect(dlg.getByTestId('winrm-bind-about')).toContainText('10.0.20348');
    await expect(dlg.getByTestId('winrm-bind-accept')).toHaveCount(0);
    for (const [set, c] of Object.entries(api.winrm.counts as Record<string, { rows: number }>)) {
      const row = dlg.locator(`[data-testid="winrm-bind-set"][data-set="${set}"]`);
      await expect(row, set).toBeVisible();
      if (c.rows > 2) await expect(row, set).toContainText(c.rows.toLocaleString(lang === 'he' ? 'he-IL' : 'en-US'));
    }
    await clearSimLog(sim!);
    await dlg.getByTestId('bind-apply').click();
    await expect(dlg).toHaveCount(0, { timeout: 30_000 });
    await expect.poll(() => winrmState(dev), { timeout: 120_000, intervals: [2000] }).toBe('ok');
    await expectReadOnly(sim!);
    expect(JSON.stringify(await simLog(sim!))).not.toContain(sim!.password);
    expect(errors).toEqual([]);
    await page.context().close();
  });
}

// ------------------------------------------------------------------------------------------------ bind: excess
for (const [lang, width] of [['en', 1280], ['he', 390]] as const) {
  test(`bind dialog, domain admin: accept step; applied without it → blocked; accept / withdraw on the card — ${lang}, ${width} px`, async ({ browser }) => {
    test.setTimeout(300_000);
    const missing = await windowsBackendMissing(admin, ['servers_api']);
    test.skip(!!missing, `pending ${missing}`);
    const dev = await device('domain_admin');
    const api = await needBindBlock(dev);
    expect(api.winrm.privileges.state).toBe('excess');
    expect(JSON.stringify(api.winrm.privileges.excess)).toContain('registry write');
    const { page, errors } = await open(browser, lang, width);
    const dlg = await preview(page, dev);
    await expect(dlg.getByTestId('winrm-bind-accept')).toBeVisible();
    await expect(dlg.getByTestId('winrm-bind-blocked-note')).toBeVisible();
    await dlg.getByTestId('bind-apply').click();
    await expect(dlg).toHaveCount(0, { timeout: 30_000 });
    await expect.poll(() => winrmState(dev), { timeout: 120_000, intervals: [2000] }).toBe('blocked');
    // blocked: only the privilege calls reach the server (CheckAccess, the local groups)
    await clearSimLog(sim!);
    await admin.post(`/api/infra/servers/${dev}/privileges/check`);
    const sent = (await simLog(sim!)).filter((e) => e.op === 'enumerate' || e.op === 'invoke');
    // the privilege plan (infra/winrm/privileges.py): CheckAccess, the local groups, the OS line of the report, and
    // (S4-02, § IT.9.5) the cluster's security descriptor — on a server that is not a cluster node one read of
    // root/MSCluster MSCluster_Cluster that answers "not a cluster"; and (owner 2026-12-07) the service-list probe,
    // Win32_Service Name and StartMode only — never the collection's service query (DisplayName, State, …)
    const PRIVILEGE_CLASSES = ['Win32_Group', 'Win32_GroupUser', 'Win32_OperatingSystem', 'MSCluster_Cluster'];
    const probe = (e: any) => e.class === 'Win32_Service' && /^SELECT Name,\s*StartMode FROM Win32_Service$/i.test((e.wql ?? '').trim());
    const other = sent.filter((e) => !(e.op === 'invoke' && e.wmi_method === 'CheckAccess') && !PRIVILEGE_CLASSES.includes(e.class) && !probe(e));
    expect(sent.filter(probe).length, 'one service-list probe').toBe(1);
    expect(other.map((e) => `${e.op} ${e.class ?? e.wmi_method}`), 'only the privilege calls (no collection query)').toEqual([]);
    const sd = sent.filter((e) => e.class === 'MSCluster_Cluster');
    expect(sd.every((e) => /Security_?Descriptor/.test(e.wql ?? '')), 'the cluster read is the descriptor read only').toBe(true);
    // the device card: accept (confirm) → collecting; withdraw → blocked
    await page.goto(`/devices/${dev}`);
    const card = page.getByTestId('win-card');
    await expect(card.getByTestId('win-blocked')).toBeVisible();
    await card.getByTestId('win-accept').click();
    await page.getByRole('dialog').getByRole('checkbox').check();
    await page.getByTestId('win-accept-do').click();
    await expect.poll(() => winrmState(dev), { timeout: 120_000, intervals: [2000] }).toBe('ok');
    await expect(card.getByTestId('win-blocked')).toHaveCount(0, { timeout: 30_000 });
    await expect(card.getByTestId('win-accepted')).toBeVisible();
    await card.getByTestId('win-withdraw').click();
    await page.getByTestId('win-withdraw-do').click();
    await expect.poll(() => winrmState(dev), { timeout: 120_000, intervals: [2000] }).toBe('blocked');
    await expectReadOnly(sim!);
    expect(errors).toEqual([]);
    await page.context().close();
  });
}
