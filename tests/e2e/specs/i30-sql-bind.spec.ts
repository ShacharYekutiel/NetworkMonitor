// [infra-S5] i30 — binding a SQL Server instance (plan S5-Q2; api.md § [infra-S5] `BindingPreview.sql`, the apply body
// `sql: {accept_risk_digest}`; architecture § IT.10). Real backend + the TDS stub (tests/sim/tds: synthetic fixtures,
// the shipped statements only, a SQL login over TLS pinned to the stub's certificate), he / en at 1280 / 390:
// - the bind dialog of a server device offers `mssql_instance`; the dry run shows the `sql` block: version and
//   edition, the topology, the login's rights, the sets with their counts; nothing is stored before apply;
// - apply → the first collection runs; the binding collects;
// - a login that can change the server (sysadmin): the risk box, "created blocked" without the tick → the binding
//   waits (collection state `blocked`, only the privilege reads reach the server); with the tick → it collects;
// - Express: "no SQL Server Agent"; an Always On replica: the availability group and its listener;
// - at every step: only shipped catalog statements reached the stub, LOGIN7 only inside TLS, and the run's password
//   is in no answer.
// [1.11 stage D] no area toggle any more. Restores every preference it changes and deletes what it creates.
import { expect, test, type Browser, type Page } from '@playwright/test';
import { ADMIN, Api, BASE_URL, apiAs, defaultGroupId, loginViaApi, openServiceBind } from '../lib/helpers';
import { restoreAccount, saveAccount, setLook, tr, type AccountState } from '../lib/dash';
import { deleteSqlDevice, expectSqlReadOnly, sqlDevice, startTdsStub, stubLog, type StubOptions, type TdsStub } from '../lib/tdsSim';

test.describe.configure({ mode: 'serial' });

type Lang = 'en' | 'he';
const PRIVILEGE_READS = new Set(['server_roles', 'server_permissions', 'privilege_databases', 'db_roles', 'db_permissions', 'agent_roles', 'about', 'about#conntest', 'host#conntest']);
let admin: Api;
let root = 0;
let state: AccountState | null = null;
const stubs: TdsStub[] = [];
const devices: number[] = [];

test.beforeAll(async () => {
  admin = await apiAs();
  // [1.11 stage D] no area toggle any more (api.md § [1.11 stage D] "What is removed"): nothing to turn on
  root = await defaultGroupId(admin);
});

test.afterAll(async ({ browser }) => {
  for (const d of devices) await deleteSqlDevice(admin, d).catch(() => undefined);
  for (const s of stubs) s.stop();
  if (state) {
    const ctx = await browser.newContext({ baseURL: BASE_URL });
    const p = await ctx.newPage();
    await loginViaApi(p, ADMIN, '/', { keepPrefs: true });
    await restoreAccount(p, state);
    await ctx.close();
  }
});

async function stubAndDevice(opts: StubOptions = {}): Promise<{ s: TdsStub; dev: number }> {
  const s = await startTdsStub(opts);
  stubs.push(s);
  const d = await sqlDevice(admin, s, root, 'qa-i30');
  devices.push(d.id);
  return { s, dev: d.id };
}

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

/** The bind dialog of `dev` with `mssql_instance` previewed. */
async function preview(page: Page, dev: number) {
  await page.goto(`/devices/${dev}?tab=bindings`);
  await openServiceBind(page, 'mssql_instance'); // [1.11 stage B] the one Templates entry point
  const dlg = page.getByRole('dialog');
  await dlg.getByTestId('bind-template').selectOption('mssql_instance');
  await dlg.getByTestId('bind-preview-run').click();
  await expect(dlg.getByTestId('sql-bind')).toBeVisible({ timeout: 60_000 });
  return dlg;
}

const bindings = async (dev: number): Promise<any[]> => (await admin.get(`/api/devices/${dev}/bindings`)).items ?? [];
const dbState = async (dev: number): Promise<string | null> =>
  ((await admin.get(`/api/devices/${dev}/infra/collection`)).items ?? []).find((x: any) => x.source === 'db')?.state ?? null;

// ------------------------------------------------------------------------------------------------ a read-only login
for (const [lang, width] of [['en', 1280], ['he', 390]] as const) {
  test(`read-only login: about, topology, rights, sets; nothing stored before apply; apply → collects — ${lang}, ${width} px`, async ({ browser }) => {
    test.setTimeout(300_000);
    const { s, dev } = await stubAndDevice();
    const api = await admin.post(`/api/devices/${dev}/bindings`, { template_id: 'mssql_instance', dry_run: true });
    expect(api.sql.about).toMatchObject({ product_version: '16.0.4185.3', engine_edition: 3, encryption: 'mandatory' });
    expect(api.sql.topology).toBe('standalone');
    expect(api.sql.privileges.state).toBe('read_only');
    // owner item 58 (decided b): the login's SQLAgentReaderRole → the information note, never a block
    expect(api.sql.privileges.notes).toContain('agent_own_jobs');
    expect(api.sql.privileges.blocking).toBe(false);
    const { page, errors, answers } = await open(browser, lang, width);
    const dlg = await preview(page, dev);
    const block = dlg.getByTestId('sql-bind');
    await expect(block.getByTestId('sql-bind-about')).toContainText('16.0.4185.3');
    await expect(block.getByTestId('sql-bind-topology')).toHaveAttribute('data-topology', 'standalone');
    await expect(block.getByTestId('sql-bind-topology')).toContainText(tr('infra.s5.topo.standalone', {}, lang));
    await expect(block.getByTestId('sql-bind-accept')).toHaveCount(0);
    await expect(block.getByTestId('sql-bind-express')).toHaveCount(0);
    const agentNote = block.locator('[data-testid="priv-note"][data-note="agent_own_jobs"]');
    await expect(agentNote).toHaveAttribute('data-tone', 'info');
    await expect(agentNote).toContainText(tr('infra.s2.priv.note.agent_own_jobs.title', {}, lang));
    for (const set of Object.keys(api.sql.counts).filter((k) => ['databases', 'jobs', 'ag_replicas', 'ag_databases'].includes(k))) {
      await expect(block.locator(`[data-testid="sql-bind-set"][data-set="${set}"]`), set).toBeVisible();
    }
    await expect(block.locator('[data-testid="sql-bind-set"][data-set="databases"]')).toHaveAttribute('data-capped', 'false');
    expect(await bindings(dev)).toEqual([]);
    await dlg.getByTestId('bind-apply').click();
    await expect(dlg).toHaveCount(0, { timeout: 60_000 });
    expect((await bindings(dev)).map((b) => b.template_id)).toEqual(['mssql_instance']);
    await expect.poll(() => dbState(dev), { timeout: 120_000, intervals: [2000], message: 'the first collection' }).toBe('ok');
    const log = await stubLog(s);
    expect(log.catalog_query_ids).toEqual(expect.arrayContaining(['databases', 'jobs', 'perf']));
    await expectSqlReadOnly(s);
    for (const a of answers) expect(a).not.toContain(s.password);
    expect(errors).toEqual([]);
    await page.context().close();
  });
}

// ------------------------------------------------------------------------------------------------ excess rights
for (const [lang, width, tick] of [['en', 1280, true], ['he', 390, false]] as const) {
  test(`a sysadmin login: the risk box; ${tick ? 'ticked → collects' : 'not ticked → created blocked, only privilege reads'} — ${lang}, ${width} px`, async ({ browser }) => {
    test.setTimeout(300_000);
    const { s, dev } = await stubAndDevice({ profile: 'sysadmin' });
    const { page, errors } = await open(browser, lang, width);
    const dlg = await preview(page, dev);
    const box = dlg.getByTestId('sql-bind-accept');
    await expect(box).toBeVisible();
    await expect(box).toContainText(tr('infra.s5.bind.accept.title', {}, lang));
    await expect(box.getByTestId('sql-bind-blocked-note')).toHaveAttribute('data-blocking', 'true');
    if (tick) {
      await box.getByRole('checkbox').check();
      await expect(box.getByTestId('sql-bind-blocked-note')).toHaveCount(0);
    }
    const before = (await stubLog(s)).catalog_query_ids.length;
    await dlg.getByTestId('bind-apply').click();
    await expect(dlg).toHaveCount(0, { timeout: 60_000 });
    const bid = (await bindings(dev))[0].id;
    await expect.poll(() => dbState(dev), { timeout: 120_000, intervals: [2000] }).toBe(tick ? 'ok' : 'blocked');
    // [1.11 stage D] H1: no read of the instance any more (GET /api/infra/sql/{id} → 404); the kept "Check now"
    // answers the instance as the server reads it (a privilege read only, on the binding's own credential)
    expect((await admin.ctx.get(`/api/infra/sql/${bid}`)).status(), 'H1: the card read is removed').toBe(404);
    const src = await admin.post(`/api/infra/sql/${bid}/privileges/check`);
    expect(src.privileges.state).toBe('excess');
    expect(src.risk.accepted).toBe(tick);
    const after = (await stubLog(s)).catalog_query_ids.slice(before);
    if (tick) expect(after).toEqual(expect.arrayContaining(['databases', 'jobs']));
    else for (const q of after) expect(PRIVILEGE_READS.has(q), `blocked: ${q} reached the server`).toBe(true);
    await expectSqlReadOnly(s);
    expect(errors).toEqual([]);
    await page.context().close();
  });
}

// ------------------------------------------------------------------------------------------------ Express, Always On
test('Express: "no SQL Server Agent" — en, 390 px', async ({ browser }) => {
  test.setTimeout(180_000);
  const { s, dev } = await stubAndDevice({ version: 'express' });
  const { page, errors } = await open(browser, 'en', 390);
  const dlg = await preview(page, dev);
  await expect(dlg.getByTestId('sql-bind-express')).toContainText(tr('infra.s5.bind.express', {}, 'en'));
  await page.keyboard.press('Escape');
  expect(await bindings(dev)).toEqual([]);
  await expectSqlReadOnly(s);
  expect(errors).toEqual([]);
  await page.context().close();
});

test('an Always On replica: the availability group and its listener, no device yet — he, 1280 px', async ({ browser }) => {
  test.setTimeout(180_000);
  const { s, dev } = await stubAndDevice({ topology: 'ag_replica' });
  const { page, errors } = await open(browser, 'he', 1280);
  const dlg = await preview(page, dev);
  const topo = dlg.getByTestId('sql-bind-topology');
  await expect(topo).toHaveAttribute('data-topology', 'ag_replica');
  const ag = topo.locator('[data-testid="sql-bind-ag-item"][data-ag="QA-AG1"]');
  await expect(ag).toBeVisible();
  await expect(ag).toContainText('qa-ag1-listener.example.test');
  await expect(ag).toContainText(tr('infra.s5.topo.noDevice', {}, 'he'));
  await page.keyboard.press('Escape');
  // the listener is never connected to: the stub saw one address only
  const log = await stubLog(s);
  expect(new Set(log.entries.filter((e) => e.stage === 'connect').map((e) => e.addr))).toEqual(new Set(s.ready.addresses));
  await expectSqlReadOnly(s);
  expect(errors).toEqual([]);
  await page.context().close();
});
